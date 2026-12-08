"""Durable, acknowledgement-only record of operation results awaiting presentation.

This is presentation state, never authority: it cannot execute, resume, finalize,
release a hold or report success to anything but the dialog that shows it. Acknowledging
an entry deletes only that entry; transaction journals and activation holds are owned
elsewhere and are never touched here.

The file holds a short ordered list so one unacknowledged result is never overwritten by
a later operation. Entry states:

* ``continuation`` - written BEFORE a post-restart continuation runs, while its
  transaction still exists. An entry that outlives its transaction means the outcome was
  lost before it was recorded; it is presented as ``unconfirmed`` (uncertain), never as a
  success.
* ``pending`` - a confirmed terminal outcome (immediate or after continuation) that
  survives shutdown until an explicit OK. Kodi's ``Dialog().ok`` returns True only when
  OK is pressed and False for Back, dismissal and shutdown, so only a literal True
  acknowledges.
"""
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

FILENAME = "completion_presentation.json"
SCHEMA = 1
STATE_CONTINUATION = "continuation"
STATE_PENDING = "pending"
MAX_ENTRIES = 16
# (heading id, body id)
OUTCOME_TEXT = {
    "complete": (33030, 33036),
    "no_changes": (33031, 33037),
    "partial": (33032, 33038),
    "failed": (33033, 33039),
    "needs_attention": (33034, 33040),
    "unconfirmed": (33035, 33041),
}
_ID = re.compile(r"^[0-9a-f]{32}$")
_MAX_AGE_SECONDS = 30 * 24 * 3600
_PRESENTING_PROPERTY = "script.build.manager.completion_presenting"
_ENTRY_KEYS = {"id", "state", "outcome", "created"}


class PresentationFull(Exception):
    """Too many unacknowledged results; nothing is overwritten to make room."""


@dataclass(frozen=True)
class PendingResult:
    record_id: str
    state: str
    outcome: str


def outcome_for_result(result) -> Optional[str]:
    """Map a frozen result to a presentable terminal outcome, else None.

    ``awaiting_restart`` and every other non-terminal outcome return None: an
    intermediate state is never presented as a result and never as success.
    """
    value = getattr(result, "outcome", None)
    if value in ("complete", "superseded"):
        return "complete"
    if value in ("failed", "needs_attention"):
        return value
    return None


class PresentationStore:
    def __init__(self, root=None, *, clock: Callable[[], float] = time.time):
        if root is None:
            from resources.lib.frozen_install import default_frozen_install_root
            root = default_frozen_install_root()
        self.root = Path(root)
        self._clock = clock

    @property
    def path(self) -> Path:
        return self.root / FILENAME

    # -- persistence ---------------------------------------------------------
    def _write(self, entries: List[dict]) -> None:
        if not entries:
            self.discard()
            return
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.root / ("." + FILENAME + "." + secrets.token_hex(4) + ".tmp")
        data = (json.dumps({"schema": SCHEMA, "entries": entries}, sort_keys=True) + "\n").encode("ascii")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(str(tmp), str(self.path))
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        try:
            dir_fd = os.open(str(self.root), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    def _load(self):
        """(entries, malformed). Anything unreadable or implausible is malformed."""
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return [], False
        except OSError:
            return [], True
        try:
            data = json.loads(raw.decode("ascii"))
            if set(data) != {"schema", "entries"} or data["schema"] != SCHEMA:
                raise ValueError
            entries = data["entries"]
            if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
                raise ValueError
            seen = set()
            for entry in entries:
                if (not isinstance(entry, dict) or set(entry) != _ENTRY_KEYS
                        or not isinstance(entry["id"], str) or not _ID.fullmatch(entry["id"])
                        or entry["id"] in seen or entry["state"] not in (STATE_CONTINUATION, STATE_PENDING)
                        or entry["outcome"] not in OUTCOME_TEXT or type(entry["created"]) is not int):
                    raise ValueError
                seen.add(entry["id"])
            if sum(1 for e in entries if e["state"] == STATE_CONTINUATION) > 1:
                raise ValueError
            return entries, False
        except Exception:
            return [], True

    def read(self) -> List[PendingResult]:
        """Ordered entries. A malformed file is one ``unconfirmed`` pending entry (never success)."""
        entries, malformed = self._load()
        if malformed:
            return [PendingResult("", STATE_PENDING, "unconfirmed")]
        out = []
        for e in entries:
            outcome = e["outcome"]
            if e["state"] == STATE_PENDING and not 0 <= self._clock() - e["created"] <= _MAX_AGE_SECONDS:
                outcome = "unconfirmed"       # stale or clock-skewed: unacknowledged, never claimed as success
            out.append(PendingResult(e["id"], e["state"], outcome))
        return out

    def pending(self) -> List[PendingResult]:
        return [e for e in self.read() if e.state == STATE_PENDING]

    def _entry(self, state: str, outcome: str) -> dict:
        return {"id": secrets.token_hex(16), "state": state, "outcome": outcome, "created": int(self._clock())}

    def _mutable(self):
        entries, malformed = self._load()
        if malformed:
            raise PresentationFull("existing presentation state is unreadable; present it first")
        return entries

    # -- operations ----------------------------------------------------------
    def add_result(self, outcome: str) -> str:
        """Append a confirmed terminal outcome (immediate result). Returns its id."""
        if outcome not in OUTCOME_TEXT or outcome == "unconfirmed":
            raise ValueError("outcome")
        entries = self._mutable()
        if len(entries) >= MAX_ENTRIES:
            raise PresentationFull("too many unacknowledged results")
        entry = self._entry(STATE_PENDING, outcome)
        self._write(entries + [entry])
        return entry["id"]

    def begin_continuation(self) -> None:
        """Mark that a continuation is about to run (idempotent; never disturbs other entries)."""
        entries = self._mutable()
        if any(e["state"] == STATE_CONTINUATION for e in entries):
            return
        if len(entries) >= MAX_ENTRIES:
            raise PresentationFull("too many unacknowledged results")
        self._write(entries + [self._entry(STATE_CONTINUATION, "unconfirmed")])

    def settle(self, outcome: Optional[str]) -> None:
        """Turn the continuation marker into the terminal outcome, or drop it for a non-terminal one."""
        if outcome is not None and (outcome not in OUTCOME_TEXT or outcome == "unconfirmed"):
            raise ValueError("outcome")
        entries = self._mutable()
        index = next((i for i, e in enumerate(entries) if e["state"] == STATE_CONTINUATION), None)
        if outcome is None:
            if index is not None:
                del entries[index]
                self._write(entries)
            return
        if index is None:
            if len(entries) >= MAX_ENTRIES:
                raise PresentationFull("too many unacknowledged results")
            entries.append(self._entry(STATE_PENDING, outcome))
        else:
            entries[index] = dict(entries[index], state=STATE_PENDING, outcome=outcome,
                                  created=int(self._clock()))
        self._write(entries)

    def resolve_crashed_continuation(self, transaction_present: bool) -> None:
        """A continuation marker with no transaction means the result was lost: uncertain, not success."""
        entries = self._mutable()
        for i, e in enumerate(entries):
            if e["state"] == STATE_CONTINUATION and not transaction_present:
                entries[i] = dict(e, state=STATE_PENDING, outcome="unconfirmed", created=int(self._clock()))
                self._write(entries)
                return

    def discard(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def acknowledge(self, record_id: str) -> bool:
        """Consume one presentation only; an id that is not a pending entry changes nothing."""
        entries, malformed = self._load()
        if malformed:
            if record_id == "":
                self.discard()      # the unreadable file itself was what was presented
                return True
            return False
        for i, e in enumerate(entries):
            if e["id"] == record_id and e["state"] == STATE_PENDING:
                del entries[i]
                self._write(entries)
                return True
        return False


def present_pending_result(store: PresentationStore, *, text: Callable[[int], str],
                           ok_dialog: Callable[[str, str], object],
                           abort_requested: Callable[[], bool] = lambda: False,
                           get_flag: Callable[[], str] = lambda: "",
                           set_flag: Callable[[str], None] = lambda value: None,
                           attempts: int = 5, only: Optional[frozenset] = None) -> str:
    """Show each pending result, oldest first, in a blocking OK dialog; no locks are held.

    ``only`` restricts the run to entries that already existed when the caller started
    waiting, so a result a foreground workflow records and presents itself is never also
    presented here.

    Returns one of: none, busy, deferred, failed, unacknowledged, acknowledged.
    Only an explicit OK (a literal ``True``) acknowledges its own entry.
    """
    def mine():
        return [e for e in store.pending() if only is None or e.record_id in only]
    if not mine():
        return "none"
    if get_flag() == "1":
        return "busy"
    set_flag("1")
    status = "none"
    try:
        for current in mine():
            heading_id, body_id = OUTCOME_TEXT[current.outcome]
            for _ in range(attempts):
                if abort_requested():
                    return "deferred"
                try:
                    answer = ok_dialog(text(heading_id), text(body_id))
                except Exception:
                    return "failed"
                if answer is True:
                    store.acknowledge(current.record_id)
                    status = "acknowledged"
                    break
            else:
                return "unacknowledged"
        return status
    finally:
        set_flag("")


@dataclass(frozen=True)
class ContinuationBaseline:
    """The restart-awaiting transaction as it stood before the continuation ran."""
    transaction_id: str
    session_id: str
    restart_count: int


def begin_if_continuing(store: Optional[PresentationStore] = None, transaction_store=None):
    """Service hook before the frozen continuation.

    Writes the ``continuation`` marker only for a transaction awaiting restart and returns
    ``(store, baseline)`` for settling, else None. A leftover marker is resolved here: no
    transaction means the result was lost before it was recorded; a transaction not
    awaiting restart means that continuation ended. Never raises.
    """
    try:
        from resources.lib.frozen_install import FrozenInstallPhase, FrozenInstallStore
        transaction = (transaction_store or FrozenInstallStore(create=False)).inspect()
        store = store or PresentationStore()
        has_marker = any(e.state == STATE_CONTINUATION for e in store.read())
        awaiting = transaction is not None and transaction.phase is FrozenInstallPhase.AWAITING_RESTART
        if not has_marker and not awaiting:
            return None
        store.resolve_crashed_continuation(transaction is not None)
        if awaiting:
            store.begin_continuation()
            return store, ContinuationBaseline(transaction.transaction_id,
                                               transaction.originating_kodi_session_id,
                                               transaction.lifecycle_restart_count)
        store.settle(None)      # stale marker beside a non-awaiting transaction
        return None
    except Exception:
        return None


def further_restart_required(baseline: Optional[ContinuationBaseline], result) -> bool:
    """True only when the continuation durably established a NEW restart boundary.

    Waiting codes (resume pending, same session) leave the restart count and session
    unchanged and are not a new restart. This never causes a restart by itself.
    """
    try:
        from resources.lib.frozen_install import FrozenInstallPhase
        transaction = getattr(result, "transaction", None)
        if (baseline is None or getattr(result, "outcome", None) != "awaiting_restart"
                or transaction is None or transaction.phase is not FrozenInstallPhase.AWAITING_RESTART):
            return False
        return (transaction.transaction_id != baseline.transaction_id
                or transaction.originating_kodi_session_id != baseline.session_id
                or transaction.lifecycle_restart_count > baseline.restart_count)
    except Exception:
        return False


class ResultRecorder:
    """Record / acknowledge calls injected into the presentation layer (no engine import there)."""

    def __init__(self, store: Optional[PresentationStore] = None):
        self._store = store

    def record(self, outcome: str) -> str:
        return (self._store or PresentationStore()).add_result(outcome)

    def acknowledge(self, token: str) -> None:
        (self._store or PresentationStore()).acknowledge(token)
