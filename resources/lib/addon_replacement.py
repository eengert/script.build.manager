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

Durability order
----------------
The journal may never get ahead of the disk. Every extracted file and directory is synchronised, and then the
directory that holds the new copy, *before* the exchange; the add-ons directory and the kept-copy directory are
synchronised right after it and after every restore; and only then does a caller advance the journal. The journal
itself is written, synchronised, renamed into place and its directory synchronised, and a failure of any of those
steps is an error, never ignored. Cleanup runs in the opposite order: the journal first says ``committed``, then
the kept copies go, and the journal is removed last, because it is the index to the evidence.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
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
from typing import Callable, Dict, FrozenSet, Iterable, Mapping, Optional, Tuple

from resources.lib import addon_zip
from resources.lib.kodi_version import meets_version, versions_equal
from resources.lib.plan_model import version_direction

SELF_ADDON_ID = "script.build.manager"
JOURNAL_FILENAME = "frozen_replacement_journal.json"
ROLLBACK_DIRNAME = "replaced"
_SCHEMA = 1
_ADDON_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~:-]{0,63}$")
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_STAGE_NAME = "stage"           # inside the kept-copy directory; never inside the add-ons directory
_UNREADABLE = object()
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

_ABI = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~:-]{0,63}$")


@dataclass(frozen=True)
class InstalledDependent:
    """An installed add-on that declares an ``<import>`` of the add-on being replaced.

    ``min_version`` and ``version`` are the import's ``minversion`` and ``version`` attributes exactly as Kodi's
    ``Addons.GetAddons`` reports them (``0.0.0`` when absent); ``""`` also means ``0.0.0``. They are the two ends of
    the interval Kodi's ``MeetsVersion`` checks (see ``assess_replacement``).
    """

    addon_id: str
    enabled: bool
    min_version: str = ""
    version: str = ""
    optional: bool = False

    def __post_init__(self) -> None:
        if (not isinstance(self.addon_id, str) or not _ADDON_ID.fullmatch(self.addon_id)
                or type(self.enabled) is not bool or type(self.optional) is not bool
                or any(not isinstance(v, str) or (v and not _VERSION.fullmatch(v))
                       for v in (self.min_version, self.version))):
            raise ReplacementError("dependency information is malformed")


@dataclass(frozen=True)
class ReplacementFacts:
    """Read-only facts about one installed add-on, gathered once and judged by ``assess_replacement``.

    ``replaceable`` is the backend's own statement that the add-on is a Build Manager-mutable one (its metadata
    was read from the home add-ons directory, not from the application bundle) and that a kept copy can be
    stored on the same filesystem. ``active_skin`` marks the add-on Kodi is displaying right now. ``dependents``
    is *complete or absent*: a backend that cannot read every installed add-on's imports returns no facts at all.
    """

    addon_id: str
    version: str
    enabled: bool
    broken: bool
    replaceable: bool
    active_skin: bool = False
    dependents: Tuple[InstalledDependent, ...] = ()


def artifact_abi_floor(xml_bytes: bytes) -> str:
    """The ``<backwards-compatibility abi>`` the saved package's ``addon.xml`` declares, ``""`` if it declares none.

    Kodi reads the first such element and, for an absent attribute, uses ``0.0.0``. Something Kodi would silently
    normalise (a second element, an attribute it cannot read) is refused here instead: the floor decides whether
    other add-ons keep working, so it must be known, not guessed.
    """
    try:
        root = ET.fromstring(xml_bytes, parser=ET.XMLParser(target=addon_zip._NoDTD()))
    except Exception as exc:
        raise ReplacementError("the saved package's add-on metadata could not be read") from exc
    if root.tag != "addon":
        raise ReplacementError("the saved package's add-on metadata is not an add-on")
    floors = root.findall("backwards-compatibility")
    if not floors:
        return ""
    if len(floors) != 1:
        raise ReplacementError("the saved package declares more than one ABI floor")
    value = floors[0].get("abi", "")
    if value and not _ABI.fullmatch(value):
        raise ReplacementError("the saved package declares an ABI floor Build Manager cannot read")
    return value


def package_abi_floor(data: bytes, addon_id: str, version: str) -> str:
    """``artifact_abi_floor`` of a validated saved package (the same bytes the swap will extract)."""
    try:
        package = addon_zip.validated_root(data, addon_id, version)
    except Exception as exc:
        raise ReplacementError("the saved package could not be validated") from exc
    return artifact_abi_floor(package.xml_bytes)


def assess_replacement(addon_id: str, target_version: str, facts: Optional[ReplacementFacts],
                       managed_ids: Iterable[str], *, abi_floor: Optional[str]) -> Optional[str]:
    """Why replacing ``addon_id`` with ``target_version`` must not happen, or ``None``.

    ``abi_floor`` is the saved package's declared ``<backwards-compatibility abi>`` (``""`` for none); ``None`` means
    it could not be read, which never permits a replacement. Returns a ``BlockerCode`` *value* so both the planner
    and the installer can use it. Only facts a person can act on are judged:

    * Build Manager never replaces itself: the code that is running would be swapped under it.
    * A platform-provided or otherwise non-mutable add-on is never touched.
    * An installed add-on that is **not part of the build** imports this one, and the replacement would not satisfy
      Kodi's own compatibility rule for that import (``CAddonInfo::MeetsVersion``), *either end*: the replacement
      is older than the importer's ``minversion``, or the replacement's ABI floor is newer than the ``version`` the
      importer was written against. Add-ons the build itself manages are consistent with each other by the frozen
      graph's own validation and are not judged here; optional imports are not judged because Kodi does not
      enforce them.
    """
    if facts is None or abi_floor is None:
        return "replacement_not_permitted"
    if addon_id == SELF_ADDON_ID or not facts.replaceable:
        return "replacement_not_permitted"
    managed = frozenset(managed_ids)
    for dependent in facts.dependents:
        if dependent.optional or dependent.addon_id in managed:
            continue
        if not meets_version(target_version, abi_floor, dependent.min_version, dependent.version):
            return "replacement_breaks_dependent"
    return None


def activation_closure(addon_id: str, imports: Mapping[str, Iterable[Tuple[str, bool]]]) -> FrozenSet[str]:
    """Every add-on Kodi's ``EnableAddon(addon_id)`` would try to switch on: ``ResolveDependencies`` (kodi 21.3).

    ``imports`` maps each installed add-on id to its ``(imported id, optional)`` pairs. Kodi follows only
    non-optional imports and skips ids that are not installed; so does this. The add-on itself is included. An
    ``addon_id`` that is not installed has no closure to speak of, which raises (the caller refuses).
    """
    if addon_id not in imports:
        raise ReplacementError("the add-on is not in the installed inventory")
    needed, pending = [], [addon_id]
    while pending:
        current = pending.pop()
        if current in needed or current not in imports:
            continue
        needed.append(current)
        pending.extend(dep for dep, optional in imports[current] if not optional)
    return frozenset(needed)


# ---------------------------------------------------------------------------
# Durability
# ---------------------------------------------------------------------------

def _fsync_file(fd: int) -> None:
    """Push one file's data and metadata to the device. ``OSError`` is a failure the caller must not ignore."""
    os.fsync(fd)


def _fsync_durable(fd: int) -> None:
    """``fsync`` plus, on macOS, ``F_FULLFSYNC``: ``fsync(2)`` there leaves the data in the drive's cache.

    Used for directories (their entries) and for the journal. A filesystem that does not implement
    ``F_FULLFSYNC`` keeps the plain ``fsync`` it has; any other failure is raised.
    """
    os.fsync(fd)
    command = getattr(fcntl, "F_FULLFSYNC", None) if sys.platform == "darwin" else None
    if command is None:
        return
    try:
        fcntl.fcntl(fd, command)
    except OSError as exc:
        if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY, errno.ENOSYS):
            raise


def _sync_tree(directory_fd: int, *, top: bool = True) -> None:
    """Synchronise every file and every directory below ``directory_fd``, then ``directory_fd`` itself.

    Files are opened without following links; anything that is neither a regular file nor a directory is not
    something a package extraction produces and is refused, not skipped. Subdirectories take a plain ``fsync``; the
    drive-cache flush (``_fsync_durable``) is taken once, on the top directory, after everything beneath it was
    handed to the device, because that flush covers all earlier writes and a skin has hundreds of directories.
    """
    for name in os.listdir(directory_fd):
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            child = _open_dir(name, directory_fd)
            try:
                _sync_tree(child, top=False)
            finally:
                os.close(child)
        elif stat.S_ISREG(info.st_mode):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ReplacementStateUncertain("an extracted entry changed type")
                _fsync_file(fd)
            finally:
                os.close(fd)
        else:
            raise ReplacementStateUncertain("an extracted entry is neither a file nor a directory")
    (_fsync_durable if top else _fsync_file)(directory_fd)


def _make_directory(path: Path) -> int:
    """``addon_zip._directory(path, create=True)`` that also makes every directory it creates durable."""
    absolute = Path(os.path.abspath(path))
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in absolute.parts[1:]:
            created = True
            try:
                os.mkdir(part, dir_fd=fd)
            except FileExistsError:
                created = False
            if created:
                _fsync_durable(fd)               # the new entry lives in the directory we are leaving
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


# ---------------------------------------------------------------------------
# Journal
# ---------------------------------------------------------------------------

class ReplacementState(str, Enum):
    PLANNED = "planned"            # recorded; nothing on disk yet
    SWAPPING = "swapping"          # about to / in the middle of the directory exchange
    SWAPPED = "swapped"            # new directory is live, old one is kept
    VERIFIED = "verified"          # Kodi registered the exact new version
    ROLLED_BACK = "rolled_back"    # the old directory is live again
    COMMITTED = "committed"        # the operation was verified: only cleanup remains, nothing may be undone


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
        """Make ``record`` the journal, durably, or raise. The previous journal stays valid until the rename."""
        data = (json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        staged = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".replacement.", suffix=".tmp", dir=self.root)
            staged = Path(name)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                _fsync_durable(handle.fileno())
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
        """Make the journal's directory entry durable. A journal that may not survive is not a journal."""
        try:
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        except OSError as exc:
            raise ReplacementJournalError("replacement journal directory could not be synchronised") from exc
        try:
            _fsync_durable(fd)
        except OSError as exc:
            raise ReplacementJournalError("replacement journal directory could not be synchronised") from exc
        finally:
            os.close(fd)


# ---------------------------------------------------------------------------
# Directory swap
# ---------------------------------------------------------------------------

def _rename_flags():
    """(symbol, exchange flag, no-replace flag) of the kernel rename that can do each, or ``None``."""
    if sys.platform == "darwin":
        return "renameatx_np", 2, 4          # RENAME_SWAP, RENAME_EXCL
    if sys.platform.startswith("linux"):
        return "renameat2", 2, 1             # RENAME_EXCHANGE, RENAME_NOREPLACE
    return None, 0, 0


def _kernel_rename(first_fd: int, first: str, second_fd: int, second: str, which: int) -> None:
    symbol, exchange, noreplace = _rename_flags()
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, symbol, None) if symbol else None
    if rename is None:
        raise OSError(errno.ENOSYS, "this rename is unavailable here")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(first_fd, os.fsencode(first), second_fd, os.fsencode(second), (exchange, noreplace)[which]):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _rename_exchange(first_fd: int, first: str, second_fd: int, second: str) -> None:
    """Atomically exchange two directories, in the same directory or in two (same filesystem).

    At no instant is either name missing. ``OSError`` (ENOSYS, EINVAL, ENOTSUP...) means 'not here'."""
    _kernel_rename(first_fd, first, second_fd, second, 0)


def _rename_noreplace(source_fd: int, source: str, target_fd: int, target: str) -> None:
    """Rename a directory to a name that must not exist yet (the kernel refuses to replace anything)."""
    _kernel_rename(source_fd, source, target_fd, target, 1)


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
        Order: build the new copy under the stage name *inside the kept-copy directory* (never in the add-ons
        directory, where a Kodi scan with hidden files shown could register it), make every file and directory of it
        durable, exchange it with the live directory in one atomic step, give the previous copy its kept name, make
        the add-ons directory and the kept-copy directory durable. Only when this returns may the caller record
        ``VERIFIED``.
        """
        package = addon_zip.validated_root(data, entry.addon_id, entry.to_version)
        parent = addon_zip._directory(self.addons_dir)
        keep = None
        staged = False
        exchanged = False
        try:
            found = self._installed_version(parent, entry.addon_id, entry.addon_id)
            if not versions_equal(found, entry.from_version):
                raise ReplacementStateUncertain("the installed add-on is not the version that was reviewed")
            if not self.can_keep_previous():
                raise ReplacementNotPermitted("a kept copy cannot be stored beside the add-ons directory")
            keep = _make_directory(self.rollback_root / entry.token)
            _fsync_durable(keep)
            os.mkdir(_STAGE_NAME, mode=0o700, dir_fd=keep)
            staged = True
            stage_fd = _open_dir(_STAGE_NAME, keep)
            try:
                with addon_zip._open_archive(data) as archive:
                    addon_zip._write(archive, package, stage_fd)
                _sync_tree(stage_fd)
                new_identity = _identity(os.fstat(stage_fd))
            finally:
                os.close(stage_fd)
            _fsync_durable(keep)             # the stage's own entry exists on disk before it becomes the live one
            # From here the old directory's name or place changes. The caller has journalled ``SWAPPING``.
            try:
                _rename_exchange(parent, entry.addon_id, keep, _STAGE_NAME)
                exchanged = True
                os.rename(_STAGE_NAME, entry.addon_id, src_dir_fd=keep, dst_dir_fd=keep)   # the old copy, kept
            except OSError:
                if exchanged:
                    raise      # the exchange happened; naming the old copy failed: restore() handles it
                # No atomic exchange here: two renames, the name missing for an instant, covered by the journal.
                os.rename(entry.addon_id, entry.addon_id, src_dir_fd=parent, dst_dir_fd=keep)
                _rename_noreplace(keep, _STAGE_NAME, parent, entry.addon_id)
            staged = False
            _fsync_durable(parent)
            _fsync_durable(keep)
            live = os.stat(entry.addon_id, dir_fd=parent, follow_symlinks=False)
            if _identity(live) != new_identity:
                raise ReplacementStateUncertain("the replaced directory is not the one that was published")
        finally:
            if staged and not exchanged:
                # Nothing was exchanged: the stage is the half-built NEW copy, ours by its place and random token.
                # (After an exchange the stage name holds the OLD copy, which must survive for ``restore``.)
                try:
                    self._remove(keep, _STAGE_NAME)
                except (OSError, ReplacementError):
                    pass
            if keep is not None:
                os.close(keep)
            os.close(parent)

    # -- restore / discard ------------------------------------------------------

    def restore(self, entry: ReplacementEntry) -> str:
        """Put ``entry.from_version`` back. Returns ``"unchanged"`` or ``"restored"``; raises if not provable.

        Handles every state a crash can leave: new directory live with the old one kept, new directory live with the
        old one still under the stage name, the live name missing, a half-built stage, or nothing done at all.
        Anything else (a version that is neither the old nor the new one, a non-directory, a second candidate) is
        uncertain. The live name is exchanged with the old copy in one atomic step, so it is never missing (Kodi
        forgets an add-on it cannot find during a scan); where the platform cannot exchange, two renames. Whatever
        it changes is made durable before it returns, so a caller may record the outcome.
        """
        parent = addon_zip._directory(self.addons_dir)
        keep_root = None
        try:
            live = self._installed_version(parent, entry.addon_id, entry.addon_id)
            staged = kept = None
            try:
                keep_root = addon_zip._directory(self.rollback_root / entry.token)
            except FileNotFoundError:
                keep_root = None
            if keep_root is not None:
                try:
                    staged = self._installed_version(keep_root, _STAGE_NAME, entry.addon_id)
                except ReplacementStateUncertain:
                    # A stage whose metadata cannot be read: a half-written ``addon.xml`` after a crash, or
                    # something else. It is only ever the half-built NEW copy unless the live name lost the old
                    # one, which is checked below before anything is removed.
                    if not versions_equal(live, entry.from_version):
                        raise
                    staged = _UNREADABLE
                kept = self._installed_version(keep_root, entry.addon_id, entry.addon_id)
            from_here = versions_equal(live, entry.from_version)
            old_sources = [name for name, version in ((_STAGE_NAME, staged), (entry.addon_id, kept))
                           if version is not _UNREADABLE and versions_equal(version, entry.from_version)]
            if from_here and not old_sources:
                if keep_root is not None and (staged is _UNREADABLE or staged == ""
                                              or (staged is not None and versions_equal(staged, entry.to_version))):
                    # A half-built or complete NEW copy under our own stage name: never the old copy, because
                    # the live name still holds the old one.
                    self._remove(keep_root, _STAGE_NAME)
                _fsync_durable(parent)
                if keep_root is not None:
                    _fsync_durable(keep_root)
                return "unchanged"
            if live is not None and not from_here and not versions_equal(live, entry.to_version):
                raise ReplacementStateUncertain("the live add-on is neither the old nor the new version")
            if len(old_sources) != 1 or from_here:
                raise ReplacementStateUncertain("the previous copy cannot be identified")
            source = old_sources[0]
            if live is None:
                _rename_noreplace(keep_root, source, parent, entry.addon_id)   # nothing live to exchange with
            else:
                self._exchange_back(parent, keep_root, entry.addon_id, source)
            if not versions_equal(self._installed_version(parent, entry.addon_id, entry.addon_id),
                                  entry.from_version):
                raise ReplacementStateUncertain("the restored add-on did not verify")
            if source == entry.addon_id and staged is not None and (
                    staged is _UNREADABLE or staged == "" or versions_equal(staged, entry.to_version)):
                self._remove(keep_root, _STAGE_NAME)                            # leftover stage of the new copy
            _fsync_durable(parent)
            _fsync_durable(keep_root)
            return "restored"
        finally:
            if keep_root is not None:
                os.close(keep_root)
            os.close(parent)

    def _exchange_back(self, parent: int, keep_root: int, addon_id: str, source: str) -> None:
        """Make the old copy (``keep_root/source``) live and keep the new one as evidence under ``_NEW_NAME``."""
        try:
            self._remove_if_present(keep_root, _NEW_NAME)           # evidence of an earlier attempt: ours, replaced
            _rename_exchange(parent, addon_id, keep_root, source)
        except OSError:
            # No atomic exchange here: the new copy out of the way, then the old one in (the name is missing for
            # an instant; the journal covers it).
            os.rename(addon_id, _NEW_NAME, src_dir_fd=parent, dst_dir_fd=keep_root)
            _rename_noreplace(keep_root, source, parent, addon_id)
        else:
            os.rename(source, _NEW_NAME, src_dir_fd=keep_root, dst_dir_fd=keep_root)

    def _remove_if_present(self, parent_fd: int, name: str) -> None:
        try:
            self._remove(parent_fd, name)
        except FileNotFoundError:
            pass

    def discard(self, entry: ReplacementEntry) -> None:
        """Forget the kept copy: everything under this entry's token. The kept copy is ours by token.

        A failure to *remove* is raised: the caller decides whether the journal (the index to the evidence) may go,
        and it must not go while the evidence still exists.
        """
        try:
            root = addon_zip._directory(self.rollback_root)
        except FileNotFoundError:
            return
        try:
            try:
                self._remove(root, entry.token)
            except FileNotFoundError:
                pass
            _fsync_durable(root)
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
    "ReplacementRecord", "ReplacementState", "ReplacementStateUncertain", "SELF_ADDON_ID", "activation_closure",
    "artifact_abi_floor", "assess_replacement", "package_abi_floor", "version_direction",
]
