"""Durable, acknowledgement-only record of operation results awaiting presentation.

This is presentation state, never authority: it cannot execute, resume, finalize, release a
hold or report success to anything but the dialog that shows it. Acknowledging an entry
deletes only that entry; transaction journals and activation holds are owned elsewhere.

Entries (a short ordered list, so one unacknowledged result is never overwritten):

* ``reserved`` - written BEFORE a confirmed Install/Update/Repair executes, tagged with the
  Kodi process session that owns it. Its id is also the operation id the frozen transaction
  (and so its publication journal) is created with. It is NOT evidence of success: it only
  guarantees capacity and that an interruption can never make the eventual outcome vanish.
  Settled to a terminal outcome the moment the foreground has it, released if the attempt
  ended non-terminally (restart required, cancelled), and otherwise recovered at the first
  startup of a LATER Kodi session from durable evidence bound to that operation id (see
  :meth:`PresentationStore.recover_reservations`), else shown as ``unconfirmed``.
* ``continuation`` - the same idea for a post-restart continuation.
* ``pending`` - a confirmed terminal outcome, shown until an explicit OK.

Synchronization. Foreground and the startup service run in independent Kodi interpreter
contexts, so no in-process lock would serialize them. Every read-modify-write of the file
holds an OS-backed ``flock`` on ``completion_presentation.lock`` for its few microseconds
(released before any dialog), and presenting a result requires the separate claim
``completion_presentation.claim``, held only while one presenter owns the dialog. Both are
released by the OS if the holder dies. Kodi's ``Dialog().ok`` returns True only for OK, so
only a literal True acknowledges.
"""
import json
import os
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

FILENAME = "completion_presentation.json"
LOCK_FILENAME = "completion_presentation.lock"
CLAIM_FILENAME = "completion_presentation.claim"
SCHEMA = 1
STATE_CONTINUATION = "continuation"
STATE_RESERVED = "reserved"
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
UNSAVED_NOTICE_ID = 33042
_ID = re.compile(r"^[0-9a-f]{32}$")
_TARGET = re.compile(r"^[0-9a-f]{64}:[a-z0-9][a-z0-9._-]{0,63}$")
_SESSION = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_MAX_AGE_SECONDS = 30 * 24 * 3600
_BASE_KEYS = {"id", "state", "outcome", "created"}
_RESERVED_KEYS = _BASE_KEYS | {"target", "session"}
_LOCK_ATTEMPTS = 100
_LOCK_PAUSE = 0.02


class PresentationUnavailable(Exception):
    """The store cannot be mutated now (capacity, contention, unreadable file or storage)."""


class PresentationFull(PresentationUnavailable):
    """Too many unacknowledged results; nothing is overwritten to make room."""


@dataclass(frozen=True)
class PendingResult:
    record_id: str
    state: str
    outcome: str


def outcome_for_result(result) -> Optional[str]:
    """Map a frozen result to a presentable terminal outcome, else None.

    ``awaiting_restart`` and every other non-terminal outcome return None: an intermediate
    state is never presented as a result and never as success.
    """
    value = getattr(result, "outcome", None)
    if value in ("complete", "superseded"):
        return "complete"
    if value in ("failed", "needs_attention"):
        return value
    return None


def target_key(entry_id: str, device_profile_id: str) -> str:
    return "%s:%s" % (entry_id, device_profile_id)


def operation_id(token: str) -> str:
    """The canonical UUID form of a reservation id: the id its operation's transaction carries."""
    return str(uuid.UUID(token))


def default_session() -> str:
    """The Kodi process-scoped session id (a new one for every Kodi launch)."""
    from resources.lib.session import get_current_kodi_session_id
    return get_current_kodi_session_id()


def default_completion_evidence(op_id: str, target: str) -> Optional[str]:
    """Verified terminal outcome bound to THIS operation, or None.

    Authoritative evidence only: the publication journal written for the transaction whose id
    is ``op_id`` must be ACKNOWLEDGED, with no unresolved publication, and the verified
    applied association (validated against its resolution manifest) must equal that journal's
    candidate and the reserved target. A changed applied build alone proves nothing. Returns
    ``complete`` or, when the verified resolution records accepted skips, ``partial``.
    """
    try:
        from resources.lib.build_library import authoritative_build_library
        from resources.lib.frozen_resolution import InstallResolution
        library = authoritative_build_library()
        journal = library.publication_journal()
        if (journal is None or journal.transaction_id != op_id or journal.state != "acknowledged"
                or library.pending_publication() is not None):
            return None
        applied = library.current_applied_association()
        if (applied is None or applied != journal.candidate
                or target_key(applied.entry_id, applied.device_profile_id) != target):
            return None
        resolution = library._resolution(applied)
        skipped = any(record.resolution is InstallResolution.SKIPPED for record in resolution.records)
        return "partial" if skipped else "complete"
    except Exception:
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

    # -- synchronization -----------------------------------------------------
    @contextmanager
    def _guard(self):
        """Short-lived cross-context mutation lock; never held while a dialog is open."""
        from resources.lib.transaction import TransactionLock, TransactionLockBusy
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise PresentationUnavailable("presentation storage is unavailable") from exc
        lock = TransactionLock(str(self.root / LOCK_FILENAME))
        for attempt in range(_LOCK_ATTEMPTS):
            try:
                lock.acquire()
                break
            except TransactionLockBusy:
                if attempt == _LOCK_ATTEMPTS - 1:
                    raise PresentationUnavailable("presentation store is busy") from None
                time.sleep(_LOCK_PAUSE)
            except Exception as exc:
                raise PresentationUnavailable("presentation store lock is unavailable") from exc
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def claim(self, wait: float = 0.0):
        """Exclusive right to present results. Yields True only to the one owner at a time.

        ``flock`` is atomic and per open file, so it excludes other Kodi interpreter contexts
        and other threads alike, and the OS releases it if the owner is killed or shuts down.
        """
        from resources.lib.transaction import TransactionLock, TransactionLockBusy
        lock = TransactionLock(str(self.root / CLAIM_FILENAME))
        owned = False
        deadline = time.monotonic() + max(0.0, wait)
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            while True:
                try:
                    lock.acquire()
                    owned = True
                    break
                except TransactionLockBusy:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
        except Exception:
            owned = False
        try:
            yield owned
        finally:
            if owned:
                try:
                    lock.release()
                except Exception:
                    pass

    # -- persistence ---------------------------------------------------------
    def _write(self, entries: List[dict]) -> None:
        if not entries:
            self.discard()
            return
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
                if (not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
                        or not _ID.fullmatch(entry["id"]) or entry["id"] in seen
                        or entry.get("state") not in (STATE_CONTINUATION, STATE_RESERVED, STATE_PENDING)
                        or entry.get("outcome") not in OUTCOME_TEXT or type(entry.get("created")) is not int):
                    raise ValueError
                if entry["state"] == STATE_RESERVED:
                    if (set(entry) != _RESERVED_KEYS or not isinstance(entry["target"], str)
                            or not _TARGET.fullmatch(entry["target"]) or not isinstance(entry["session"], str)
                            or not _SESSION.fullmatch(entry["session"])):
                        raise ValueError
                elif set(entry) != _BASE_KEYS:
                    raise ValueError
                seen.add(entry["id"])
            if sum(1 for e in entries if e["state"] == STATE_CONTINUATION) > 1:
                raise ValueError
            return entries, False
        except Exception:
            return [], True

    @contextmanager
    def _mutation(self):
        """Lock, load, yield the mutable list; the caller writes via the returned setter."""
        with self._guard():
            entries, malformed = self._load()
            if malformed:
                raise PresentationUnavailable("existing presentation state is unreadable; present it first")
            try:
                yield entries
            except OSError as exc:
                raise PresentationUnavailable("presentation storage is unavailable") from exc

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

    def is_pending(self, record_id: str) -> bool:
        return any(e.record_id == record_id for e in self.pending())

    def _entry(self, state: str, outcome: str, **extra) -> dict:
        entry = {"id": uuid.uuid4().hex, "state": state, "outcome": outcome, "created": int(self._clock())}
        entry.update(extra)
        return entry

    def _room(self, entries) -> None:
        if len(entries) >= MAX_ENTRIES:
            raise PresentationFull("too many unacknowledged results")

    # -- operations (every one is a serialized read-modify-write) --------------
    def add_result(self, outcome: str) -> str:
        """Append a confirmed terminal outcome. Returns its id."""
        if outcome not in OUTCOME_TEXT or outcome == "unconfirmed":
            raise ValueError("outcome")
        with self._mutation() as entries:
            self._room(entries)
            entry = self._entry(STATE_PENDING, outcome)
            self._write(entries + [entry])
            return entry["id"]

    def reserve(self, target: str, session: str) -> str:
        """Reserve capacity for a confirmed operation about to run. Not evidence of success.

        ``session`` is the owning Kodi process session; the returned id doubles as the operation
        id (see :func:`operation_id`).
        """
        if not _TARGET.fullmatch(target) or not _SESSION.fullmatch(session):
            raise ValueError("target")
        with self._mutation() as entries:
            self._room(entries)
            entry = self._entry(STATE_RESERVED, "unconfirmed", target=target, session=session)
            self._write(entries + [entry])
            return entry["id"]

    def settle_reservation(self, record_id: str, outcome: str) -> str:
        """Turn the reservation into the confirmed outcome (in place, order preserved)."""
        if outcome not in OUTCOME_TEXT or outcome == "unconfirmed":
            raise ValueError("outcome")
        with self._mutation() as entries:
            for i, e in enumerate(entries):
                if e["id"] == record_id and e["state"] == STATE_RESERVED:
                    entries[i] = {"id": e["id"], "state": STATE_PENDING, "outcome": outcome,
                                  "created": int(self._clock())}
                    self._write(entries)
                    return record_id
            self._room(entries)             # reservation was recovered meanwhile: append, never lose
            entry = self._entry(STATE_PENDING, outcome)
            self._write(entries + [entry])
            return entry["id"]

    def release_reservation(self, record_id: str) -> None:
        with self._mutation() as entries:
            kept = [e for e in entries if not (e["id"] == record_id and e["state"] == STATE_RESERVED)]
            if len(kept) != len(entries):
                self._write(kept)

    def begin_continuation(self) -> None:
        """Mark that a continuation is about to run (idempotent; never disturbs other entries)."""
        with self._mutation() as entries:
            if any(e["state"] == STATE_CONTINUATION for e in entries):
                return
            self._room(entries)
            self._write(entries + [self._entry(STATE_CONTINUATION, "unconfirmed")])

    def settle(self, outcome: Optional[str]) -> None:
        """Turn the continuation marker into the terminal outcome, or drop it for a non-terminal one."""
        if outcome is not None and (outcome not in OUTCOME_TEXT or outcome == "unconfirmed"):
            raise ValueError("outcome")
        with self._mutation() as entries:
            index = next((i for i, e in enumerate(entries) if e["state"] == STATE_CONTINUATION), None)
            if outcome is None:
                if index is not None:
                    del entries[index]
                    self._write(entries)
                return
            if index is None:
                self._room(entries)
                entries.append(self._entry(STATE_PENDING, outcome))
            else:
                entries[index] = {"id": entries[index]["id"], "state": STATE_PENDING,
                                  "outcome": outcome, "created": int(self._clock())}
            self._write(entries)

    def resolve_crashed_continuation(self, transaction_present: bool) -> None:
        """A continuation marker with no transaction means the result was lost: uncertain, not success."""
        with self._mutation() as entries:
            for i, e in enumerate(entries):
                if e["state"] == STATE_CONTINUATION and not transaction_present:
                    entries[i] = {"id": e["id"], "state": STATE_PENDING, "outcome": "unconfirmed",
                                  "created": int(self._clock())}
                    self._write(entries)
                    return

    def recover_reservations(self, current_session: str, transaction=None,
                             evidence: Callable[[str, str], Optional[str]] = default_completion_evidence) -> None:
        """Resolve reservations abandoned by an EARLIER Kodi session, from durable evidence only.

        Ownership is the Kodi process session recorded at reservation time: a reservation from
        another session can no longer be running (a rapid crash and relaunch is recovered at the
        first subsequent startup), and one from the current session is never touched, however
        long its operation runs. Evidence must be bound to the reserved operation id:

        * the frozen transaction carrying that id decides ``awaiting_restart`` (dropped: the
          restart machinery owns it) and ``needs_attention``; one still publishing is left for
          a later startup; any other phase means interrupted mid-operation -> ``unconfirmed``;
        * otherwise ``complete`` / ``partial`` only if ``evidence(op_id, target)`` proves the
          operation's own verified terminal outcome (acknowledged publication journal bound to
          that id), else ``unconfirmed``. A changed applied build alone is never evidence and a
          vanished transaction is never success.
        """
        with self._mutation() as entries:
            stale = lambda e: e["state"] == STATE_RESERVED and e["session"] != current_session
            if not any(stale(e) for e in entries):
                return
            result: List[dict] = []
            for e in entries:
                if not stale(e):
                    result.append(e)
                    continue
                op = operation_id(e["id"])
                phase = (transaction.phase.value if transaction is not None
                         and getattr(transaction, "transaction_id", None) == op else None)
                if phase in ("publication_pending", "complete"):
                    result.append(e)         # its publication is still resolving; decide next startup
                    continue
                if phase == "awaiting_restart":
                    continue
                if phase == "needs_attention":
                    outcome = "needs_attention"
                elif phase is not None:
                    outcome = "unconfirmed"
                else:
                    try:
                        proven = evidence(op, e["target"])
                    except Exception:
                        proven = None
                    outcome = proven if proven in ("complete", "partial") else "unconfirmed"
                result.append({"id": e["id"], "state": STATE_PENDING, "outcome": outcome,
                               "created": int(self._clock())})
            self._write(result)

    def discard(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def acknowledge(self, record_id: str) -> bool:
        """Consume one pending presentation only; any other id changes nothing."""
        with self._guard():
            entries, malformed = self._load()
            if malformed:
                if record_id == "":
                    self.discard()      # the unreadable file itself was what was presented
                    return True
                return False
            for i, e in enumerate(entries):
                if e["id"] == record_id and e["state"] == STATE_PENDING:
                    del entries[i]
                    try:
                        self._write(entries)
                    except OSError as exc:
                        raise PresentationUnavailable("presentation storage is unavailable") from exc
                    return True
            return False


def present_pending_result(store: PresentationStore, *, text: Callable[[int], str],
                           ok_dialog: Callable[[str, str], object],
                           abort_requested: Callable[[], bool] = lambda: False,
                           attempts: int = 5, only: Optional[frozenset] = None,
                           claim_wait: float = 0.0) -> str:
    """Show each pending result, oldest first, in a blocking OK dialog.

    Ownership is the cross-context claim; no mutation lock is held while a dialog is open.
    After claiming, each result is re-checked as still pending, so one already acknowledged
    elsewhere is never shown. ``only`` restricts the run to entries that already existed when
    the caller started waiting. Returns one of: none, busy, deferred, failed, unacknowledged,
    acknowledged. Only an explicit OK (a literal ``True``) acknowledges its own entry.
    """
    def mine():
        return [e for e in store.pending() if only is None or e.record_id in only]
    if not mine():
        return "none"
    status = "none"
    with store.claim(claim_wait) as owned:
        if not owned:
            return "busy"
        for current in mine():
            if not store.is_pending(current.record_id):
                continue            # acknowledged by another presenter while we waited
            heading_id, body_id = OUTCOME_TEXT[current.outcome]
            for _ in range(attempts):
                if abort_requested():
                    return "deferred"
                try:
                    answer = ok_dialog(text(heading_id), text(body_id))
                except Exception:
                    return "failed"
                if answer is True:
                    try:
                        store.acknowledge(current.record_id)
                    except Exception:
                        pass            # stays pending and is shown again; nothing re-executes
                    status = "acknowledged"
                    break
            else:
                return "unacknowledged"
    return status


@dataclass(frozen=True)
class ContinuationBaseline:
    """The restart-awaiting transaction as it stood before the continuation ran."""
    transaction_id: str
    session_id: str
    restart_count: int


@dataclass(frozen=True)
class ContinuationTracker:
    store: PresentationStore
    baseline: ContinuationBaseline
    recorded: bool          # False when the marker could not be written (capacity / storage)


def begin_if_continuing(store: Optional[PresentationStore] = None, transaction_store=None,
                        evidence: Callable[[str, str], Optional[str]] = default_completion_evidence,
                        session: Callable[[], str] = default_session):
    """Service hook before the frozen continuation.

    Recovers reservations and stale markers from durable evidence, then writes the
    ``continuation`` marker for a transaction awaiting restart and returns a tracker (also
    when the marker could not be written, so the outcome is still presented inline rather
    than lost). Returns None when there is nothing to continue. Never raises, and a store
    failure never prevents the protected continuation itself.
    """
    try:
        from resources.lib.frozen_install import FrozenInstallPhase, FrozenInstallStore
        transaction = (transaction_store or FrozenInstallStore(create=False)).inspect()
        store = store or PresentationStore()
        awaiting = transaction is not None and transaction.phase is FrozenInstallPhase.AWAITING_RESTART
        baseline = (ContinuationBaseline(transaction.transaction_id, transaction.originating_kodi_session_id,
                                         transaction.lifecycle_restart_count) if awaiting else None)
    except Exception:
        return None
    try:
        store.recover_reservations(session(), transaction, evidence)
        has_marker = any(e.state == STATE_CONTINUATION for e in store.read())
        if has_marker:
            store.resolve_crashed_continuation(transaction is not None)
        if awaiting:
            store.begin_continuation()
            return ContinuationTracker(store, baseline, True)
        if has_marker:
            store.settle(None)      # stale marker beside a non-awaiting transaction
        return None
    except Exception:
        return ContinuationTracker(store, baseline, False) if awaiting else None


def recover_deferred_reservations(store: Optional[PresentationStore] = None, transaction_store=None,
                                  evidence: Optional[Callable[[str, str], Optional[str]]] = None,
                                  session: Optional[Callable[[], str]] = None) -> None:
    """Re-evaluate reservations the pre-continuation hook deferred, AFTER backend startup recovery.

    A previous-session reservation whose transaction was still ``publication_pending`` is left
    reserved by :func:`begin_if_continuing`. The backend's own startup recovery then resolves
    that publication; this runs after it (and before results are selected for presentation) so a
    newly verified outcome is presentable during the SAME startup. It applies exactly the same
    operation-bound evidence rules: a still-unresolved publication stays deferred, an outcome
    that cannot be proven becomes ``unconfirmed`` (never success), and a reservation of the
    running session is never touched. It reads the transaction record and writes only
    presentation state. Never raises.
    """
    try:
        from resources.lib.frozen_install import FrozenInstallStore
        store = store or PresentationStore()
        if not any(e.state == STATE_RESERVED for e in store.read()):
            return
        transaction = (transaction_store or FrozenInstallStore(create=False)).inspect()
        store.recover_reservations((session or default_session)(), transaction,
                                   evidence or default_completion_evidence)
    except Exception:
        pass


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
    """The calls the presentation layer needs, injected so it imports no engine module.

    Every method fails closed to ``None``/``False`` so a storage problem never blocks, repeats
    or changes a finished operation; the caller then says honestly that the result was not saved.
    """

    def __init__(self, store: Optional[PresentationStore] = None,
                 session: Callable[[], str] = default_session):
        self._store = store
        self._session = session

    def _s(self) -> PresentationStore:
        return self._store or PresentationStore()

    def reserve(self, entry_id: str, device_profile_id: str) -> Optional[str]:
        try:
            return self._s().reserve(target_key(entry_id, device_profile_id), self._session())
        except Exception:
            return None

    @staticmethod
    def operation_id(token: Optional[str]) -> Optional[str]:
        """The id the operation's frozen transaction must carry so evidence binds to it."""
        try:
            return operation_id(token) if token is not None else None
        except Exception:
            return None

    def settle(self, token: Optional[str], outcome: str) -> Optional[str]:
        try:
            if token is None:
                return self._s().add_result(outcome)
            return self._s().settle_reservation(token, outcome)
        except Exception:
            return None

    def release(self, token: Optional[str]) -> None:
        try:
            if token is not None:
                self._s().release_reservation(token)
        except Exception:
            pass

    def present(self, token: str, show: Callable[[], object], *, claim_wait: float = 5.0) -> str:
        """Own the dialog for ``token``, re-check it is still pending, show it, acknowledge on OK.

        Returns: ``acknowledged`` (OK pressed), ``unacknowledged`` (shown, no OK), ``already``
        (acknowledged elsewhere; nothing shown), ``busy`` (another presenter owns the dialog;
        the result stays pending for the next startup), or ``unavailable``.
        """
        store = self._s()
        with store.claim(claim_wait) as owned:
            if not owned:
                return "busy"
            if not store.is_pending(token):
                return "already"
            answer = show()         # an exception here propagates; the claim is released by the context
            if answer is True:
                try:
                    store.acknowledge(token)
                except Exception:
                    pass            # stays pending and is shown again; nothing re-executes
                return "acknowledged"
            return "unacknowledged"
