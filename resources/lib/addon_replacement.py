"""Exact-version replacement of an installed add-on (D-054): facts, safety rules, journal and directory swap.

Until D-054 the installer refused every managed add-on whose installed version differed from the saved one (G6).
This module is the part of the answer that owns *files* and *evidence*; the frozen installer owns the order of
operations, quiescence, restart boundaries and verification, and the planner owns the review.

What a replacement is
---------------------
One add-on directory under the Kodi add-ons folder is exchanged for the directory built from the exact saved
package (``addon_zip`` validates and extracts it; a repository is never consulted). Nothing else is touched:
the add-on's settings and data live in ``userdata/addon_data/<id>`` and are not part of the swap. The previous
directory is *kept* outside the add-ons folder (Kodi would otherwise register it a second time) until the
whole operation has been verified; only then is it discarded. Until that moment every replacement can be undone.

Why a journal
-------------
A swap is a few directory operations, and a process can die between any two of them. Each entry records what is
about to happen *before* it happens (``intent``) and what is true afterwards, so a later process can look at the
journal and at the directories and decide, without guessing, whether the add-on is in its old state, its new
state, or in between, and put the old one back. ``restore`` accepts only states it can positively identify
(directory names carry a random token created for this operation, and the version inside ``addon.xml`` is read
from the directory itself); anything else is reported as uncertain and left exactly as found.

The swap is atomic where the platform offers it (``RENAME_SWAP`` on macOS, ``RENAME_EXCHANGE`` on Linux): no
instant exists in which the add-on directory is missing. Elsewhere it is two renames, covered by the journal.
All names are relative to directory descriptors opened without following links.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, Iterable, Mapping, Optional, Tuple

from resources.lib import addon_zip
from resources.lib.dependencies import _version_satisfies
from resources.lib.plan_model import version_direction

SELF_ADDON_ID = "script.build.manager"
JOURNAL_FILENAME = "frozen_replacement_journal.json"
ROLLBACK_DIRNAME = "replaced"
_SCHEMA = 1
_ADDON_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~:-]{0,63}$")
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_STAGE_PREFIX = ".bm-replace-"
_NEW_NAME = "replaced-new"
_XML_LIMIT = 1024 * 1024


class ReplacementError(Exception):
    """A replacement could not be completed. ``code`` is a fixed identifier, never raw text."""

    code = "REPLACEMENT_FAILED"


class ReplacementNotPermitted(ReplacementError):
    code = "REPLACEMENT_NOT_PERMITTED"


class ReplacementBreaksDependent(ReplacementError):
    code = "REPLACEMENT_BREAKS_DEPENDENT"


class ReplacementStateUncertain(ReplacementError):
    """On-disk state cannot be proven to be an old or a new copy; it is left as found."""

    code = "REPLACEMENT_STATE_UNCERTAIN"


class ReplacementJournalError(ReplacementError):
    code = "REPLACEMENT_JOURNAL_INVALID"


# ---------------------------------------------------------------------------
# Facts and the one safety rule shared by the review and the installer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class InstalledDependent:
    """An installed add-on that declares a dependency on the add-on being replaced."""

    addon_id: str
    enabled: bool
    min_version: str = ""
    optional: bool = False


@dataclass(frozen=True)
class ReplacementFacts:
    """Read-only facts about one installed add-on, gathered once and judged by ``assess_replacement``.

    ``replaceable`` is the backend's own statement that the add-on is a Build Manager-mutable one (its metadata
    was read from the home add-ons directory, not from the application bundle) and that a kept copy can be
    stored on the same filesystem. ``active_skin`` marks the add-on Kodi is displaying right now.
    """

    addon_id: str
    version: str
    enabled: bool
    broken: bool
    replaceable: bool
    active_skin: bool = False
    dependents: Tuple[InstalledDependent, ...] = ()


def assess_replacement(addon_id: str, target_version: str, facts: Optional[ReplacementFacts],
                       managed_ids: Iterable[str]) -> Optional[str]:
    """Why replacing ``addon_id`` with ``target_version`` must not happen, or ``None``.

    Returns a ``BlockerCode`` *value* so both the planner and the installer can use it. Only facts a person can
    act on are judged:

    * Build Manager never replaces itself: the code that is running would be swapped under it.
    * A platform-provided or otherwise non-mutable add-on is never touched.
    * An installed add-on that is **not part of the build** and requires a version of this add-on that the saved
      version does not provide (a downgrade below its declared minimum) would stop working; the build cannot
      claim that is acceptable. Add-ons the build itself manages are consistent with each other by the frozen
      graph's own validation and are not judged here.
    """
    if facts is None:
        return "replacement_not_permitted"
    if addon_id == SELF_ADDON_ID or not facts.replaceable:
        return "replacement_not_permitted"
    managed = frozenset(managed_ids)
    for dependent in facts.dependents:
        if dependent.optional or dependent.addon_id in managed or not dependent.min_version:
            continue
        if not _version_satisfies(target_version, dependent.min_version):
            return "replacement_breaks_dependent"
    return None


# ---------------------------------------------------------------------------
# Journal
# ---------------------------------------------------------------------------

class ReplacementState(str, Enum):
    PLANNED = "planned"            # recorded; nothing on disk yet
    SWAPPING = "swapping"          # about to / in the middle of the directory exchange
    SWAPPED = "swapped"            # new directory is live, old one is kept
    VERIFIED = "verified"          # Kodi registered the exact new version
    ROLLED_BACK = "rolled_back"    # the old directory is live again


@dataclass(frozen=True)
class ReplacementEntry:
    addon_id: str
    from_version: str
    to_version: str
    package_sha256: str
    token: str
    was_enabled: bool
    active_skin: bool = False
    state: ReplacementState = ReplacementState.PLANNED

    def __post_init__(self) -> None:
        if (not isinstance(self.addon_id, str) or not _ADDON_ID.fullmatch(self.addon_id)
                or not isinstance(self.from_version, str) or not _VERSION.fullmatch(self.from_version)
                or not isinstance(self.to_version, str) or not _VERSION.fullmatch(self.to_version)
                or self.from_version == self.to_version
                or not isinstance(self.package_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.package_sha256)
                or not isinstance(self.token, str) or not _TOKEN.fullmatch(self.token)
                or type(self.was_enabled) is not bool or type(self.active_skin) is not bool
                or not isinstance(self.state, ReplacementState)):
            raise ReplacementJournalError("replacement entry is invalid")

    def to_dict(self) -> dict:
        return {"addon_id": self.addon_id, "from_version": self.from_version, "to_version": self.to_version,
                "package_sha256": self.package_sha256, "token": self.token, "was_enabled": self.was_enabled,
                "active_skin": self.active_skin, "state": self.state.value}

    @classmethod
    def from_dict(cls, value: object) -> "ReplacementEntry":
        keys = {"addon_id", "from_version", "to_version", "package_sha256", "token", "was_enabled",
                "active_skin", "state"}
        if not isinstance(value, dict) or set(value) != keys:
            raise ReplacementJournalError("replacement entry fields are unsupported")
        try:
            return cls(value["addon_id"], value["from_version"], value["to_version"], value["package_sha256"],
                       value["token"], value["was_enabled"], value["active_skin"],
                       ReplacementState(value["state"]))
        except ValueError as exc:
            raise ReplacementJournalError("replacement entry is invalid") from exc

    @staticmethod
    def new_token() -> str:
        return secrets.token_hex(16)


@dataclass(frozen=True)
class ReplacementRecord:
    """The journal's content: which transaction it belongs to and every entry, in the order they were begun."""

    transaction_id: str
    entries: Tuple[ReplacementEntry, ...] = ()

    def __post_init__(self) -> None:
        if (not isinstance(self.transaction_id, str) or not self.transaction_id
                or not isinstance(self.entries, tuple)
                or any(not isinstance(e, ReplacementEntry) for e in self.entries)
                or len({e.addon_id for e in self.entries}) != len(self.entries)
                or len({e.token for e in self.entries}) != len(self.entries)):
            raise ReplacementJournalError("replacement journal is invalid")

    def entry(self, addon_id: str) -> Optional[ReplacementEntry]:
        return next((e for e in self.entries if e.addon_id == addon_id), None)

    def with_entry(self, entry: ReplacementEntry) -> "ReplacementRecord":
        kept = tuple(entry if e.addon_id == entry.addon_id else e for e in self.entries)
        return replace(self, entries=kept if entry.addon_id in {e.addon_id for e in self.entries}
                       else self.entries + (entry,))

    def to_dict(self) -> dict:
        return {"schema_version": _SCHEMA, "transaction_id": self.transaction_id,
                "entries": [e.to_dict() for e in self.entries]}

    @classmethod
    def from_dict(cls, value: object) -> "ReplacementRecord":
        if (not isinstance(value, dict) or set(value) != {"schema_version", "transaction_id", "entries"}
                or value["schema_version"] != _SCHEMA or not isinstance(value["entries"], list)):
            raise ReplacementJournalError("replacement journal fields are unsupported")
        return cls(value["transaction_id"], tuple(ReplacementEntry.from_dict(e) for e in value["entries"]))


class ReplacementJournal:
    """One durable file beside the frozen transaction. Writes are atomic and fsynced; reads are strict."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / JOURNAL_FILENAME

    def load(self) -> Optional[ReplacementRecord]:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ReplacementJournalError("replacement journal could not be read") from exc
        try:
            return ReplacementRecord.from_dict(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReplacementJournalError("replacement journal is not valid") from exc

    def save(self, record: ReplacementRecord) -> None:
        data = (json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        staged = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".replacement.", suffix=".tmp", dir=self.root)
            staged = Path(name)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(staged, self.path)
            staged = None
            self._sync()
            if self.load() != record:
                raise ReplacementJournalError("replacement journal read-back differs")
        except ReplacementError:
            raise
        except OSError as exc:
            raise ReplacementJournalError("replacement journal could not be written") from exc
        finally:
            if staged is not None:
                try:
                    staged.unlink()
                except OSError:
                    pass

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ReplacementJournalError("replacement journal could not be cleared") from exc
        self._sync()

    def _sync(self) -> None:
        try:
            fd = os.open(self.root, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)


# ---------------------------------------------------------------------------
# Directory swap
# ---------------------------------------------------------------------------

def _rename_flags():
    if sys.platform == "darwin":
        return "renameatx_np", 2          # RENAME_SWAP
    if sys.platform.startswith("linux"):
        return "renameat2", 2             # RENAME_EXCHANGE
    return None, 0


def _rename_exchange(parent_fd: int, first: str, second: str) -> None:
    """Atomically exchange two sibling directories. ``OSError`` (ENOSYS, EINVAL, ENOTSUP...) means 'not here'."""
    symbol, flag = _rename_flags()
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, symbol, None) if symbol else None
    if rename is None:
        raise OSError(getattr(__import__("errno"), "ENOSYS"), "exchange unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(parent_fd, os.fsencode(first), parent_fd, os.fsencode(second), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _open_dir(name: str, dir_fd: int) -> int:
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)


def _identity(info: os.stat_result) -> Tuple[int, int]:
    return (info.st_dev, info.st_ino)


class AddonSwapper:
    """Exchange, verify and restore one add-on directory. POSIX only (as the rest of the add-on's file safety)."""

    def __init__(self, addons_dir: Path, rollback_root: Path):
        # The two roots are chosen by Build Manager, not by anything an add-on supplies, so a link in *their own*
        # path (macOS keeps temp and home folders behind one) is resolved once here; every name below them is then
        # opened without following links.
        self.addons_dir = Path(os.path.realpath(addons_dir))
        self.rollback_root = Path(os.path.realpath(rollback_root))

    # -- inspection ---------------------------------------------------------

    @staticmethod
    def _installed_version(parent_fd: int, name: str, addon_id: str) -> Optional[str]:
        """The version declared by ``<name>/addon.xml``, or ``None`` if there is no such regular add-on directory.

        Raises ``ReplacementStateUncertain`` for something present that is not a trustworthy add-on directory.
        """
        try:
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode):
            raise ReplacementStateUncertain("an add-on entry is not a directory")
        directory = _open_dir(name, parent_fd)
        try:
            try:
                fd = os.open("addon.xml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            except FileNotFoundError:
                return ""                              # a directory, but nothing that identifies it
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ReplacementStateUncertain("add-on metadata is not a regular file")
                raw = os.read(fd, _XML_LIMIT + 1)
            finally:
                os.close(fd)
        finally:
            os.close(directory)
        if len(raw) > _XML_LIMIT:
            raise ReplacementStateUncertain("add-on metadata is too large")
        try:
            parser = ET.XMLParser(target=addon_zip._NoDTD())
            root = ET.fromstring(raw, parser=parser)
        except Exception as exc:
            raise ReplacementStateUncertain("add-on metadata could not be read") from exc
        if root.tag != "addon" or root.get("id") != addon_id:
            raise ReplacementStateUncertain("add-on metadata names another add-on")
        return root.get("version") or ""

    def installed_version(self, addon_id: str) -> Optional[str]:
        parent = addon_zip._directory(self.addons_dir)
        try:
            return self._installed_version(parent, addon_id, addon_id)
        finally:
            os.close(parent)

    def can_keep_previous(self) -> bool:
        """Is a kept copy possible by rename (same filesystem as the add-ons directory)?"""
        try:
            return os.stat(self.addons_dir).st_dev == os.stat(self._existing_ancestor(self.rollback_root)).st_dev
        except OSError:
            return False

    @staticmethod
    def _existing_ancestor(path: Path) -> Path:
        current = Path(os.path.abspath(path))
        while not current.exists() and current != current.parent:
            current = current.parent
        return current

    # -- swap ----------------------------------------------------------------

    def swap(self, entry: ReplacementEntry, data: bytes) -> None:
        """Make the saved package's directory live and keep the previous one. Caller journals around this call.

        Preconditions are checked first and fail without touching anything: the live directory must be a real
        directory declaring exactly ``entry.from_version``; the package must be valid for ``entry.to_version``.
        """
        package = addon_zip.validated_root(data, entry.addon_id, entry.to_version)
        parent = addon_zip._directory(self.addons_dir)
        keep = None
        stage = _STAGE_PREFIX + entry.token
        staged = False
        exchanged = False
        try:
            found = self._installed_version(parent, entry.addon_id, entry.addon_id)
            if found != entry.from_version:
                raise ReplacementStateUncertain("the installed add-on is not the version that was reviewed")
            if not self.can_keep_previous():
                raise ReplacementNotPermitted("a kept copy cannot be stored beside the add-ons directory")
            keep = addon_zip._directory(self.rollback_root / entry.token, create=True)
            os.mkdir(stage, mode=0o700, dir_fd=parent)
            staged = True
            stage_fd = _open_dir(stage, parent)
            try:
                with addon_zip._open_archive(data) as archive:
                    addon_zip._write(archive, package, stage_fd)
                new_identity = _identity(os.fstat(stage_fd))
            finally:
                os.close(stage_fd)
            # From here the old directory's name or place changes. The caller has journalled ``SWAPPING``.
            try:
                _rename_exchange(parent, stage, entry.addon_id)
                exchanged = True
                os.rename(stage, entry.addon_id, src_dir_fd=parent, dst_dir_fd=keep)
            except OSError:
                if exchanged:
                    raise      # the exchange happened; moving the old copy away failed: restore() handles it
                os.rename(entry.addon_id, entry.addon_id, src_dir_fd=parent, dst_dir_fd=keep)
                addon_zip._rename_exclusive(parent, stage, entry.addon_id)
            staged = False
            live = os.stat(entry.addon_id, dir_fd=parent, follow_symlinks=False)
            if _identity(live) != new_identity:
                raise ReplacementStateUncertain("the replaced directory is not the one that was published")
        finally:
            if staged and not exchanged:
                # Nothing was exchanged: the stage is the half-built NEW copy, ours by its random name. (After an
                # exchange the stage name holds the OLD copy, which must survive for ``restore``.)
                try:
                    self._remove(parent, stage)
                except (OSError, ReplacementError):
                    pass
            if keep is not None:
                os.close(keep)
            os.close(parent)

    # -- restore / discard ------------------------------------------------------

    def restore(self, entry: ReplacementEntry) -> str:
        """Put ``entry.from_version`` back. Returns ``"unchanged"`` or ``"restored"``; raises if not provable.

        Handles every state a crash can leave: new directory live with the old one kept, new directory live with
        the old one still under the stage name, the live name missing, or nothing done at all. Anything else
        (a version that is neither the old nor the new one, a non-directory, a second candidate) is uncertain.
        """
        parent = addon_zip._directory(self.addons_dir)
        keep_root = None
        try:
            stage = _STAGE_PREFIX + entry.token
            live = self._installed_version(parent, entry.addon_id, entry.addon_id)
            staged = self._installed_version(parent, stage, entry.addon_id)
            kept = None
            try:
                keep_root = addon_zip._directory(self.rollback_root / entry.token)
                kept = self._installed_version(keep_root, entry.addon_id, entry.addon_id)
            except FileNotFoundError:
                keep_root = None
            old_sources = [name for name, version in (("stage", staged), ("kept", kept))
                           if version == entry.from_version]
            if live == entry.from_version and not old_sources:
                if staged == entry.to_version:
                    self._remove(parent, stage)
                return "unchanged"
            if live is not None and live not in (entry.to_version, entry.from_version):
                raise ReplacementStateUncertain("the live add-on is neither the old nor the new version")
            if len(old_sources) != 1 or (live == entry.from_version):
                raise ReplacementStateUncertain("the previous copy cannot be identified")
            if keep_root is None and old_sources == ["kept"]:
                raise ReplacementStateUncertain("the kept copy is missing")
            # Move the new copy out of the way (kept for evidence under the token), then the old one back.
            if live is not None:
                if keep_root is None:
                    keep_root = addon_zip._directory(self.rollback_root / entry.token, create=True)
                os.rename(entry.addon_id, _NEW_NAME, src_dir_fd=parent, dst_dir_fd=keep_root)
            if old_sources == ["stage"]:
                os.rename(stage, entry.addon_id, src_dir_fd=parent, dst_dir_fd=parent)
            else:
                os.rename(entry.addon_id, entry.addon_id, src_dir_fd=keep_root, dst_dir_fd=parent)
            if self._installed_version(parent, entry.addon_id, entry.addon_id) != entry.from_version:
                raise ReplacementStateUncertain("the restored add-on did not verify")
            if staged == entry.to_version:
                self._remove(parent, stage)
            return "restored"
        finally:
            if keep_root is not None:
                os.close(keep_root)
            os.close(parent)

    def discard(self, entry: ReplacementEntry) -> None:
        """Forget the kept copy and any stage left by this entry. Best effort; the kept copy is ours by token."""
        parent = addon_zip._directory(self.addons_dir)
        try:
            stage = _STAGE_PREFIX + entry.token
            try:
                if self._installed_version(parent, stage, entry.addon_id) is not None:
                    self._remove(parent, stage)
            except (OSError, ReplacementError):
                pass
        finally:
            os.close(parent)
        try:
            root = addon_zip._directory(self.rollback_root)
        except OSError:
            return
        try:
            try:
                self._remove(root, entry.token)
            except FileNotFoundError:
                pass
        finally:
            os.close(root)

    @staticmethod
    def _remove(parent_fd: int, name: str) -> None:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise ReplacementStateUncertain("refusing to remove a non-directory")
        addon_zip._remove_owned(parent_fd, name, info)


__all__ = [
    "AddonSwapper", "InstalledDependent", "ReplacementBreaksDependent", "ReplacementEntry", "ReplacementError",
    "ReplacementFacts", "ReplacementJournal", "ReplacementJournalError", "ReplacementNotPermitted",
    "ReplacementRecord", "ReplacementState", "ReplacementStateUncertain", "SELF_ADDON_ID", "assess_replacement",
    "version_direction",
]
