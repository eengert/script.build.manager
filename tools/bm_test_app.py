#!/usr/bin/env python3
"""Host-side qualification helper for the portable Build Manager Test.app.

Subcommands (every one prints deterministic, sanitized JSON on stdout):

  identify   read-only bundle and process identity of the authorized Test.app
  stage      install an exact, Git-pinned candidate into the portable add-ons
             directory while the Test.app is NOT running
  verify     read-only proof that the installed trees equal the stage manifest
  run MODE   trigger the BM-023A adapter (install|retry|recover|status) over
             loopback JSON-RPC and report its fresh, allowlisted result
  quit       ask the running Test.app to quit gracefully (Application.Quit over
             loopback JSON-RPC) and prove it stopped; never sends a signal
  snapshot   read-only, secret-blind qualification census
  platform-preflight     Git-bound read-only local TCP runtime preflight
  platform-adapter-state Git-bound checked enable/disable of diagnostic driver
  af3-health authenticated read-only health inspection of the existing AF3 set
  af3-prepare-zip generate a private, isolated pinned-release adapter candidate
  af3-verify-zip verify the installed ZIP projection and adapter while stopped
  af3-health-zip authenticated health using the separate pinned ZIP binding

HTTP remains the default. Explicit --rpc-transport tcp is restricted to
127.0.0.1:9090, the diagnostic control commands, and run platform_check.
TCP uses local process/listener identity and never HTTP Basic credentials.

The only runtime target is ``/Applications/Kodi Build Manager Test.app`` and its
portable ``-p`` data. The path is a constant: there is no command-line or
environment override. Internals take an injected target so the unit tests can
use temporary fake bundles and never touch /Applications. Nothing here reads or
stats the normal Kodi application or its normal profile.

Candidate bytes come from Git objects of an explicit commit, never from
working-tree files. Credentials are entered through a controlling-terminal
prompt only: never argv, environment, files, logs, or output.

This module performs no live operation at import time.
"""

from __future__ import annotations

import argparse
import ast
import base64
import ctypes
import errno
import getpass
import hashlib
import http.client
import io
import ipaddress
import json
import os
import plistlib
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
import warnings
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace
from typing import (
    Any, Callable, Dict, Iterable, List, Mapping, NoReturn, Optional, Sequence, Set, Tuple,
)

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

# Only the allowlists and the sanctioned secret-blind status reader are shared
# with the in-Kodi adapter; no candidate bytes are ever taken from this import.
from tools import bm023a_adapter_support as _adapter  # noqa: E402


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

HELPER_NAME = "bm_test_app"
OUTPUT_SCHEMA = "bm-test-app-output/1"
MANIFEST_SCHEMA = "bm-test-app-stage-manifest/1"
CONFIG_SCHEMA = "bm-test-app-config/1"

AUTHORIZED_TEST_APP = "/Applications/Kodi Build Manager Test.app"
# Forbidden surfaces: matched lexically only. These paths are never stat'ed,
# listed, opened or resolved by this module.
_NORMAL_KODI_APP = "/Applications/Kodi.app"
_NORMAL_KODI_PROFILE_LITERAL = "/Users/eengert/Library/Application Support/Kodi"
_DATA_VOLUME_ALIAS = "/System/Volumes/Data"

BUILD_MANAGER_ID = _adapter.ADDON_ID
DRIVER_ID = _adapter.DRIVER_ADDON_ID
ADAPTER_MODES = ("install", "retry", "recover", "status", "platform_check", "af3_fixture", "af3_fixture_verify", "auto_keep", "xbmc_metadata_observe")
RESULT_FILENAME = "bm023a_live_result.json"
STAGE_AREA_NAME = ".bm-stage"

# The one auxiliary executable a normal portable launch starts beside the main
# Kodi executable. It is recognized only by its full kernel executable path.
AUXILIARY_NAME = "XBMCHelper"
AUXILIARY_RELATIVE_PARTS = ("Resources", "Kodi", "tools", "darwin", "runtime", AUXILIARY_NAME)

ADAPTER_CONFIG_KEYS = (
    "MANIFEST_PATH",
    "ARTIFACT_ROOT",
    "CONFIGURATION_PATH",
    "OVERLAY_SOURCE",
    "DEVICE_PROFILE_ID",
    "EXPECTED_OVERLAY_ID",
)
ADAPTER_PATH_KEYS = ("MANIFEST_PATH", "ARTIFACT_ROOT", "CONFIGURATION_PATH", "OVERLAY_SOURCE")

# The staged product set: exactly the runtime content of the add-on.
PRODUCT_ROOT_FILES = ("addon.xml", "default.py", "service.py")
PRODUCT_TREE_DIRS = ("resources",)
PRODUCT_REQUIRED = (
    "addon.xml",
    "default.py",
    "service.py",
    "resources/lib/__init__.py",
    "resources/lib/frozen_install.py",
)
# What the candidate's own driver builder needs (read from the same commit).
BUILDER_TREE_DIR = "tools"
BUILDER_REQUIRED = (
    "tools/__init__.py",
    "tools/build_bm023a_adapter.py",
    "tools/bm023a_adapter_support.py",
    "tools/bm023a_adapter/addon.xml.in",
    "tools/bm023a_adapter/default.py.in",
)
DRIVER_FILES = (
    "addon.xml",
    "default.py",
    "adapter_config.py",
    "adapter_support.py",
    "bundled_frozen_install.py",
)
# Driver files that are byte copies of candidate blobs (adapter_config.py is
# generated from machine-local configuration and is bound by hash only).
DRIVER_SOURCE_PATHS = {
    "default.py": "tools/bm023a_adapter/default.py.in",
    "addon.xml": "tools/bm023a_adapter/addon.xml.in",
    "adapter_support.py": "tools/bm023a_adapter_support.py",
    "bundled_frozen_install.py": "resources/lib/frozen_install.py",
}

MAX_BLOB_BYTES = 8 * 1024 * 1024
MAX_CANDIDATE_BYTES = 64 * 1024 * 1024
MAX_CANDIDATE_FILES = 2000
MAX_GIT_OUTPUT = 128 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TREE_ENTRIES = 20000
MAX_TREE_DEPTH = 24
MAX_PLIST_BYTES = 1024 * 1024
MAX_XML_BYTES = 4 * 1024 * 1024
MAX_CONFIG_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_RESULT_BYTES = 1024 * 1024
MAX_RPC_BYTES = 1024 * 1024
LIST_CAP = 50

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_ADAPTER_FAILED = 4
EXIT_INTERRUPTED = 130

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_ADDON_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}")
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~\-]{0,63}")
_SAFE_TEXT_RE = re.compile(r"[A-Za-z0-9._:/+@=~ \-]*")
_PYC_NAME_RE = re.compile(r"[A-Za-z0-9_.\-]{1,200}\.pyc")
_UTC_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


# ---------------------------------------------------------------------------
# Error vocabulary: only these fixed codes ever leave the helper
# ---------------------------------------------------------------------------

ERROR_CODES = frozenset({
    # arguments / configuration
    "argument_invalid", "argument_path_invalid", "argument_path_forbidden",
    "argument_path_inside_test_app", "argument_path_symlink", "argument_path_not_found",
    "config_unreadable", "config_unsafe_permissions", "config_invalid",
    "config_credential_field", "config_missing_section", "output_exists",
    "output_write_failed", "evidence_dir_invalid",
    # target / identity
    "target_path_not_authorized", "target_path_forbidden", "bundle_missing",
    "bundle_path_symlink", "info_plist_invalid", "bundle_executable_invalid",
    "layout_missing", "addons_dir_exists", "profile_identity_changed", "stage_outcome_uncertain", "addons_dir_not_empty", "process_listing_failed", "foreign_kodi_process_present",
    "multiple_test_app_processes", "test_app_process_mismatch",
    "test_app_process_ambiguous", "test_app_not_portable", "test_app_running",
    "test_app_not_running",
    # candidate / git
    "candidate_id_invalid", "candidate_commit_missing", "candidate_not_a_commit",
    "candidate_id_mismatch", "candidate_git_failed", "candidate_git_unavailable",
    "candidate_git_output_too_large", "candidate_tree_malformed",
    "candidate_unsafe_entry", "candidate_path_collision", "candidate_incomplete",
    "candidate_too_large", "candidate_blob_missing", "candidate_blob_too_large",
    "candidate_blob_mismatch", "candidate_blob_stream_malformed",
    "candidate_object_format_invalid", "candidate_addon_xml_invalid",
    "candidate_export_failed",
    # driver build
    "driver_build_failed", "driver_output_unexpected", "driver_source_mismatch",
    "driver_config_mismatch", "driver_version_mismatch",
    # manifest / verify
    "manifest_unreadable", "manifest_invalid", "manifest_too_large",
    "installed_tree_mismatch",
    # stage
    "stage_area_exists", "stage_area_invalid", "stage_write_failed",
    "stage_new_tree_mismatch", "stage_backup_failed", "stage_swap_failed",
    "stage_post_verify_failed", "rollback_failed", "rollback_ancestor_unsafe",
    "stage_durability_failed", "evidence_exists",
    # rpc / run
    "rpc_config_invalid", "rpc_host_not_loopback", "rpc_port_invalid",
    "listener_lookup_failed", "listener_not_found", "listener_pid_mismatch",
    "credential_prompt_unavailable", "credential_missing", "credential_unsupported", "rpc_transport_failed",
    "rpc_auth_failed", "rpc_http_error", "rpc_response_invalid",
    "rpc_response_too_large", "rpc_error", "rpc_execute_rejected",
    "platform_source_unverifiable", "platform_source_changed",
    "tcp_endpoint_refused", "tcp_method_refused", "tcp_response_timeout",
    "tcp_response_incomplete", "adapter_state_mismatch", "platform_build_mismatch",
    "addon_not_visible_to_kodi", "addon_view_mismatch", "af3_health_refused",
    "result_path_unsafe", "result_not_produced", "result_stale",
    "result_malformed", "result_from_future", "adapter_mode_mismatch",
    "kodi_exited_before_result", "kodi_quit_rejected", "kodi_quit_timeout",
    # snapshot / privacy
    "private_path_denied", "read_not_allowlisted", "output_blocked_secret_detected",
    "build_library_state_invalid",
    "build_library_state_changed",
    # generic
    "interrupted", "unexpected_error", "internal_error",
})


class HelperError(Exception):
    """A fail-closed error carrying only a fixed code and sanitized scalar detail."""

    def __init__(self, code: str, /, **detail: Any) -> None:
        super().__init__(code)
        self.code = code if code in ERROR_CODES else "internal_error"
        self.detail = {key: _scalar(value) for key, value in sorted(detail.items())}


def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, (list, tuple)):
        return [_scalar(item) for item in list(value)[:LIST_CAP]]
    return "<unsupported>"


def safe_text(value: str, limit: int = 200) -> str:
    """Return value if it is short printable ASCII, else a short digest marker."""
    if len(value) <= limit and _SAFE_TEXT_RE.fullmatch(value):
        return value
    digest = hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return f"<unsafe:{digest}>"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_object_id(kind: bytes, data: bytes, algo: str) -> str:
    """Git object id of ``data`` (used to re-verify every blob read from Git)."""
    digest = hashlib.new(algo)
    digest.update(kind + b" " + str(len(data)).encode("ascii") + b"\0")
    digest.update(data)
    return digest.hexdigest()


def canonical_json(payload: Any) -> str:
    """Deterministic JSON text: sorted keys, ASCII only, no NaN, trailing newline."""
    return json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_utc_from_ns(nanoseconds: int) -> str:
    return iso_utc(datetime.fromtimestamp(nanoseconds / 1e9, timezone.utc))


def capped(items: Iterable[str], cap: int = LIST_CAP) -> Tuple[List[str], bool]:
    """Sorted, sanitized, bounded list of names plus a truncation flag."""
    ordered = sorted(items)
    return [safe_text(item) for item in ordered[:cap]], len(ordered) > cap


class SecretRegistry:
    """Values that must never appear in any emitted output."""

    def __init__(self) -> None:
        self._values: List[str] = []

    def register(self, value: Optional[str], *, minimum: int = 1) -> None:
        if isinstance(value, str) and len(value) >= minimum:
            # Output is JSON, so a secret must also be caught in its escaped form.
            for spelling in (value, json.dumps(value)[1:-1]):
                if spelling not in self._values:
                    self._values.append(spelling)

    def leaks(self, text: str) -> bool:
        return any(value in text for value in self._values)


# ---------------------------------------------------------------------------
# Clock
# ---------------------------------------------------------------------------

class SystemClock:
    def time_ns(self) -> int:
        return time.time_ns()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def utcnow(self) -> datetime:
        return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Filesystem primitives (no symlink following, bounded, fail closed)
# ---------------------------------------------------------------------------

class FsProblem(Exception):
    """A low-level filesystem condition; callers map it to a HelperError code."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class FileRead:
    data: bytes
    st_dev: int
    st_ino: int
    st_size: int
    st_mtime_ns: int
    st_mode: int
    st_uid: int


def _read_flags() -> int:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
        raise FsProblem("unreadable")
    return os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def read_regular_file(path: Any, max_bytes: int) -> FileRead:
    """Read one regular file without following a final symlink or blocking.

    The path is lstat'ed, opened with O_NOFOLLOW|O_NONBLOCK, fstat'ed to prove
    it is the same regular file, read with a hard bound, and lstat'ed again.
    """
    flags = _read_flags()
    text = os.fspath(path)
    try:
        before = os.lstat(text)
    except (FileNotFoundError, NotADirectoryError):
        raise FsProblem("absent") from None
    except OSError:
        raise FsProblem("unreadable") from None
    if not stat.S_ISREG(before.st_mode):
        raise FsProblem("not_regular")
    try:
        fd = os.open(text, flags)
    except OSError:
        raise FsProblem("unreadable") from None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            before.st_dev, before.st_ino
        ):
            raise FsProblem("changed")
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(1 << 20, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise FsProblem("too_large")
        after = os.lstat(text)
        if (
            not stat.S_ISREG(after.st_mode)
            or (after.st_dev, after.st_ino) != (opened.st_dev, opened.st_ino)
            or after.st_size != total
            or after.st_mtime_ns != opened.st_mtime_ns
        ):
            raise FsProblem("changed")
    except OSError:
        raise FsProblem("unreadable") from None
    finally:
        os.close(fd)
    return FileRead(
        data=b"".join(chunks),
        st_dev=opened.st_dev,
        st_ino=opened.st_ino,
        st_size=total,
        st_mtime_ns=opened.st_mtime_ns,
        st_mode=opened.st_mode,
        st_uid=opened.st_uid,
    )


def lstat_real_dir(path: Any) -> os.stat_result:
    """lstat a path that must be a real directory (never a symlink)."""
    try:
        info = os.lstat(os.fspath(path))
    except (FileNotFoundError, NotADirectoryError):
        raise FsProblem("absent") from None
    except OSError:
        raise FsProblem("unreadable") from None
    if stat.S_ISLNK(info.st_mode):
        raise FsProblem("symlink")
    if not stat.S_ISDIR(info.st_mode):
        raise FsProblem("not_directory")
    return info


def reject_symlink_components(path: Any) -> None:
    """Reject any existing symlink component; targets are never dereferenced."""
    normalized = os.fspath(normalize_path(path))
    parts = Path(normalized).parts
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        try:
            info = os.lstat(str(current))
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError:
            raise FsProblem("unreadable") from None
        if stat.S_ISLNK(info.st_mode):
            raise FsProblem("symlink")


@dataclass(frozen=True)
class TreeEntry:
    rel: str
    kind: str  # "file" | "dir" | "symlink" | "other"
    size: int


def walk_tree(
    root: Any, *, max_entries: int = MAX_TREE_ENTRIES, max_depth: int = MAX_TREE_DEPTH
) -> List[TreeEntry]:
    """Deterministic, bounded, non-following inventory of everything below root."""
    base = os.fspath(root)
    entries: List[TreeEntry] = []
    stack: List[Tuple[str, int]] = [("", 0)]
    while stack:
        rel_dir, depth = stack.pop()
        directory = os.path.join(base, rel_dir) if rel_dir else base
        try:
            with os.scandir(directory) as iterator:
                children = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            raise FsProblem("unreadable") from None
        for child in children:
            rel = f"{rel_dir}/{child.name}" if rel_dir else child.name
            try:
                info = child.stat(follow_symlinks=False)
            except OSError:
                raise FsProblem("unreadable") from None
            if stat.S_ISLNK(info.st_mode):
                kind = "symlink"
            elif stat.S_ISDIR(info.st_mode):
                kind = "dir"
            elif stat.S_ISREG(info.st_mode):
                kind = "file"
            else:
                kind = "other"
            entries.append(TreeEntry(rel, kind, info.st_size))
            if len(entries) > max_entries:
                raise FsProblem("too_many_entries")
            if kind == "dir":
                if depth + 1 > max_depth:
                    raise FsProblem("too_deep")
                stack.append((rel, depth + 1))
    entries.sort(key=lambda entry: entry.rel)
    return entries


def tree_digest(files: Iterable[Tuple[str, str, int]]) -> str:
    """SHA-256 over sorted ``path NUL sha256 NUL size`` lines."""
    lines = [
        f"{path}\0{digest}\0{size}\n".encode("utf-8", "surrogateescape")
        for path, digest, size in sorted(files)
    ]
    return sha256_hex(b"".join(lines))


def write_new_file(path: Any, data: bytes, mode: int = 0o644) -> None:
    """Create a new file (never overwriting, never following a symlink)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(os.fspath(path), flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(os.fspath(path), mode)


def fsync_directory(path: Any) -> None:
    try:
        fd = os.open(os.fspath(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def fsync_directory_strict(path: Any) -> None:
    """Publish critical directory entries or fail closed; never best effort."""
    fd = None
    try:
        reject_symlink_components(path)
        fd = os.open(os.fspath(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                     | getattr(os, "O_NOFOLLOW", 0))
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("not a directory")
        os.fsync(fd)
    except (OSError, FsProblem):
        raise HelperError("stage_durability_failed") from None
    finally:
        if fd is not None:
            os.close(fd)


def _sync_tree_directories(root: Path) -> None:
    """Bottom-up publication of all entries, including symlinks (no traversal)."""
    directories = [root] + [root / entry.rel for entry in walk_tree(root) if entry.kind == "dir"]
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        fsync_directory_strict(directory)


def write_new_file_atomic(path: Any, data: bytes, mode: int = 0o644) -> None:
    """Publish a new file atomically; refuse to replace an existing one."""
    final = os.fspath(path)
    parent = os.path.dirname(final)
    temporary = os.path.join(parent, f".{os.path.basename(final)}.{os.getpid()}.{token_hex(4)}.tmp")
    write_new_file(temporary, data, mode)
    try:
        try:
            os.link(temporary, final)
        except FileExistsError:
            raise HelperError("output_exists") from None
        except OSError:
            raise HelperError("output_write_failed") from None
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass
    fsync_directory(parent)


# ---------------------------------------------------------------------------
# Forbidden surfaces and path hygiene (lexical; never touches the filesystem)
# ---------------------------------------------------------------------------

def _lexical_path(path: Any) -> str:
    """Canonical macOS spelling without any filesystem lookup.

    Opaque namespaces are refused before normpath can erase their components.
    Data-volume spellings are mapped to the ordinary namespace for both policy
    comparisons and subsequent I/O. No realpath/stat is used here.
    """
    text = os.fsdecode(path)
    if not text or "\x00" in text:
        raise HelperError("argument_path_invalid")
    absolute = text if os.path.isabs(text) else os.path.join(os.getcwd(), text)
    parts = unicodedata.normalize("NFD", absolute).casefold().split("/")
    if any(part in (".vol", ".nofollow", ".resolve") for part in parts):
        raise HelperError("argument_path_forbidden")
    canonical = os.path.normpath("/" + absolute.lstrip("/"))
    alias = _DATA_VOLUME_ALIAS.casefold()
    folded = canonical.casefold()
    if folded == alias or folded.startswith(alias + "/"):
        canonical = canonical[len(_DATA_VOLUME_ALIAS):] or "/"
    return canonical


def _folded_abspath(path: Any) -> str:
    return unicodedata.normalize("NFD", _lexical_path(path)).casefold()


def _forbidden_prefixes() -> Tuple[str, ...]:
    bases = [_NORMAL_KODI_APP, _NORMAL_KODI_PROFILE_LITERAL]
    home = os.path.expanduser("~")
    if home and home != "~" and os.path.isabs(home):
        bases.append(os.path.join(home, "Library", "Application Support", "Kodi"))
    return tuple(_folded_abspath(base) for base in bases)


def is_forbidden_path(path: Any) -> bool:
    """True for forbidden nodes or opaque macOS namespace spellings."""
    try:
        candidate = _folded_abspath(path)
    except HelperError:
        return True
    return any(candidate == prefix or candidate.startswith(prefix + "/")
               for prefix in _forbidden_prefixes())


def is_inside(path: Any, root: Any) -> bool:
    candidate = _folded_abspath(path)
    anchor = _folded_abspath(root)
    return candidate == anchor or candidate.startswith(anchor + "/")


def normalize_path(raw: Any) -> Path:
    path = Path(_lexical_path(raw))
    if is_forbidden_path(path):
        raise HelperError("argument_path_forbidden")
    return path


# ---------------------------------------------------------------------------
# The authorized target
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TestAppTarget:
    """Layout of one Test.app bundle and its portable data."""

    __test__ = False  # not a unittest case

    root: Path
    production: bool = False

    def __post_init__(self) -> None:
        text = os.fspath(self.root)
        if (
            not os.path.isabs(text)
            or os.path.normpath(text) != text
            or "\x00" in text
            or text == os.sep
        ):
            raise HelperError("target_path_not_authorized")
        if is_forbidden_path(text):
            raise HelperError("target_path_forbidden")
        if self.production and text != AUTHORIZED_TEST_APP:
            raise HelperError("target_path_not_authorized")

    @classmethod
    def authorized(cls) -> "TestAppTarget":
        """The one production target. Performs no filesystem access."""
        return cls(Path(AUTHORIZED_TEST_APP), production=True)

    @classmethod
    def for_tests(cls, root: Any) -> "TestAppTarget":
        """A fake bundle in a temporary directory (used only by the unit tests)."""
        return cls(Path(os.fspath(root)), production=False)

    @property
    def contents_dir(self) -> Path:
        return self.root / "Contents"

    @property
    def info_plist(self) -> Path:
        return self.contents_dir / "Info.plist"

    @property
    def macos_dir(self) -> Path:
        return self.contents_dir / "MacOS"

    @property
    def portable_data(self) -> Path:
        return self.contents_dir / "Resources" / "Kodi" / "portable_data"

    @property
    def addons_dir(self) -> Path:
        return self.portable_data / "addons"

    @property
    def userdata_dir(self) -> Path:
        return self.portable_data / "userdata"

    @property
    def addon_data_dir(self) -> Path:
        return self.userdata_dir / "addon_data"

    @property
    def bm_data_dir(self) -> Path:
        return self.addon_data_dir / BUILD_MANAGER_ID

    @property
    def build_library_dir(self) -> Path:
        return self.bm_data_dir / "build-library"

    @property
    def build_library_registry(self) -> Path:
        return self.build_library_dir / "registry.json"

    @property
    def build_library_selection(self) -> Path:
        return self.build_library_dir / "selection.json"

    @property
    def result_path(self) -> Path:
        return self.bm_data_dir / RESULT_FILENAME

    @property
    def stage_area(self) -> Path:
        return self.portable_data / STAGE_AREA_NAME

    def addon_dir(self, addon_id: str) -> Path:
        if not _ADDON_ID_RE.fullmatch(addon_id):
            raise HelperError("argument_invalid")
        return self.addons_dir / addon_id

    def contains(self, path: Any) -> bool:
        return is_inside(path, self.root)

    def exe_aliases(self, executable: str) -> Tuple[str, ...]:
        """Lexical spellings under which the main executable may be reported."""
        main = os.fspath(self.macos_dir / executable)
        return (main, _DATA_VOLUME_ALIAS + main)

    @property
    def auxiliary_executable(self) -> Path:
        """The exact sanctioned auxiliary executable (a path, never a pattern)."""
        return self.contents_dir.joinpath(*AUXILIARY_RELATIVE_PARTS)

    def auxiliary_aliases(self) -> Tuple[str, ...]:
        """Lexical spellings under which the sanctioned auxiliary may be reported."""
        auxiliary = os.fspath(self.auxiliary_executable)
        return (auxiliary, _DATA_VOLUME_ALIAS + auxiliary)

    def require_chain(self, path: Path) -> None:
        """Every component from / down to path must be a real, non-symlink node."""
        if not self.contains(path):
            raise HelperError("target_path_not_authorized")
        try:
            reject_symlink_components(path)
        except FsProblem:
            raise HelperError("bundle_path_symlink") from None


# ---------------------------------------------------------------------------
# Identity: bundle (Info.plist) and process state
# ---------------------------------------------------------------------------

_BUNDLE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,154}")
_EXEC_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ \-]{0,127}")
_KODI_NAME_PREFIXES = ("kodi", "xbmc")


@dataclass(frozen=True)
class BundleInfo:
    identifier: str
    executable: str
    package_type: str
    short_version: Optional[str]
    build_version: Optional[str]
    info_plist_sha256: str
    portable_data_present: bool
    addons_dir_present: bool
    userdata_dir_present: bool


def _plist_text(info: Mapping[str, Any], key: str, pattern: "re.Pattern[str]") -> Optional[str]:
    value = info.get(key)
    if isinstance(value, str) and pattern.fullmatch(value):
        return value
    return None


def _optional_dir(path: Path) -> bool:
    """True if a real directory, False if absent; a symlink is refused."""
    try:
        lstat_real_dir(path)
    except FsProblem as exc:
        if exc.kind == "absent":
            return False
        if exc.kind == "symlink":
            raise HelperError("bundle_path_symlink") from None
        raise HelperError("layout_missing") from None
    return True


def inspect_bundle(target: TestAppTarget) -> BundleInfo:
    """Read-only identity of the bundle from its Info.plist and layout."""
    target.require_chain(target.root)
    target.require_chain(target.macos_dir)
    for directory in (target.root, target.contents_dir, target.macos_dir):
        try:
            lstat_real_dir(directory)
        except FsProblem as exc:
            raise HelperError(
                "bundle_path_symlink" if exc.kind == "symlink" else "bundle_missing"
            ) from None
    try:
        raw = read_regular_file(target.info_plist, MAX_PLIST_BYTES)
    except FsProblem:
        raise HelperError("info_plist_invalid") from None
    try:
        info = plistlib.loads(raw.data)
    except Exception:
        raise HelperError("info_plist_invalid") from None
    if not isinstance(info, dict):
        raise HelperError("info_plist_invalid")
    identifier = _plist_text(info, "CFBundleIdentifier", _BUNDLE_ID_RE)
    executable = _plist_text(info, "CFBundleExecutable", _EXEC_NAME_RE)
    package_type = info.get("CFBundlePackageType")
    if identifier is None or executable is None or package_type != "APPL":
        raise HelperError("info_plist_invalid")
    if executable in (".", "..") or "/" in executable:
        raise HelperError("bundle_executable_invalid")
    try:
        executable_info = os.lstat(os.fspath(target.macos_dir / executable))
    except OSError:
        raise HelperError("bundle_executable_invalid") from None
    if not stat.S_ISREG(executable_info.st_mode) or not executable_info.st_mode & 0o111:
        raise HelperError("bundle_executable_invalid")
    target.require_chain(target.portable_data)
    portable = _optional_dir(target.portable_data)
    target.require_chain(target.addons_dir)
    target.require_chain(target.userdata_dir)
    addons = portable and _optional_dir(target.addons_dir)
    userdata = portable and _optional_dir(target.userdata_dir)
    return BundleInfo(
        identifier=identifier,
        executable=executable,
        package_type="APPL",
        short_version=_plist_text(info, "CFBundleShortVersionString", _VERSION_RE),
        build_version=_plist_text(info, "CFBundleVersion", _VERSION_RE),
        info_plist_sha256=sha256_hex(raw.data),
        portable_data_present=portable,
        addons_dir_present=addons,
        userdata_dir_present=userdata,
    )


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    exe: str


class ProcessVanished(Exception):
    """Legacy-named marker for an executable-path lookup reporting ESRCH.

    ESRCH does not prove that the PID exited or was reaped. The census must
    confirm absence in a fresh PID snapshot; target-specific lookups refuse.
    This internal marker carries no text and is never part of helper output.
    """


# Observation only: never used to authorize a PID or choose a retry/API.
# Readers without this optional metadata report ERRNO_UNAVAILABLE. No raw errno,
# syscall text, process display field or executable path enters census errors.
_EXECUTABLE_FAILURE_CATEGORIES = frozenset({
    "ENOENT", "ESRCH", "EPERM", "EACCES", "EINVAL", "OTHER_ERRNO",
    "ERRNO_UNAVAILABLE", "INVALID_RESULT_LENGTH",
})


def parse_ps_listing(text: str) -> List[ProcessInfo]:
    """Validate every ps row before any executable lookup; names are not authority.

    PID tokens are canonical ASCII decimals, with ordinary space padding.
    Space-only display fields are opaque; extra separator spaces cannot be
    distinguished from them. Retain the PID for kernel identity verification.
    Reject detectable truncation and malformed rows, never a partial census.
    Structural validity does not establish global completeness or atomicity.
    """
    if not isinstance(text, str) or not text or not text.endswith("\n") or "\ufffd" in text:
        raise HelperError("process_listing_failed", stage="initial_parse", reason="invalid_output")
    found: List[ProcessInfo] = []
    pids = set()
    for line in text.split("\n")[:-1]:
        match = re.fullmatch(r" *(0|[1-9][0-9]*) +([^\x00-\x1f\x7f-\x9f\u2028\u2029]+)", line)
        if match is None or len(match.group(1)) > 10:
            raise HelperError("process_listing_failed", stage="initial_parse", reason="malformed_row")
        pid = int(match.group(1))
        if pid > 2147483647 or pid in pids:
            raise HelperError("process_listing_failed", stage="initial_parse", reason="invalid_pid")
        pids.add(pid)
        found.append(ProcessInfo(pid, match.group(2)))
    return found


class MacProcessReader:
    """Kernel executable path and NUL-delimited argv, never ps command text.

    proc_pidpath identifies the executable vnode independently of argv[0].
    KERN_PROCARGS2 supplies argc, an exec path, padding, then argc argv strings.
    Environment bytes returned by sysctl are never parsed or emitted.
    """

    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise HelperError("process_listing_failed")
        self.lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        self.lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        self.lib.proc_pidpath.restype = ctypes.c_int
        self.lib.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                                   ctypes.c_void_p, ctypes.c_size_t]
        self.lib.sysctl.restype = ctypes.c_int

    def executable(self, pid: int) -> Optional[str]:
        """Kernel executable path, None if unreadable, ProcessVanished on ESRCH.

        A failed proc_pidpath call whose own errno is exactly ESRCH is marked
        for independent census confirmation, never proof the PID exited.
        errno is cleared first and read straight after (ctypes
        keeps a private copy because the library is opened with use_errno), so
        a stale value can never pass for ESRCH. Every other failure, including
        an errno of zero, an unexpected errno or a malformed length, stays an
        unreadable identity.
        """
        # Optional immediate-call provenance; reset even after a prior failure.
        # The return/ProcessVanished contract remains authoritative and unchanged.
        self.last_executable_failure = None
        buffer = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
        ctypes.set_errno(0)
        count = self.lib.proc_pidpath(pid, buffer, len(buffer))
        error = ctypes.get_errno()
        if count == 0:
            names = {errno.ENOENT: "ENOENT", errno.ESRCH: "ESRCH", errno.EPERM: "EPERM",
                     errno.EACCES: "EACCES", errno.EINVAL: "EINVAL"}
            self.last_executable_failure = names.get(
                error, "OTHER_ERRNO" if error in errno.errorcode else "ERRNO_UNAVAILABLE")
        if count == 0 and error == errno.ESRCH:
            raise ProcessVanished()
        if count <= 0 or count >= len(buffer):
            if count != 0:
                self.last_executable_failure = "INVALID_RESULT_LENGTH"
            return None
        return os.fsdecode(buffer.value)

    def argv(self, pid: int) -> Optional[Tuple[str, ...]]:
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        buffer = ctypes.create_string_buffer(262144)
        size = ctypes.c_size_t(len(buffer))
        if self.lib.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
            return None
        return self.parse_argv(buffer.raw[:size.value])

    @staticmethod
    def parse_argv(raw: bytes) -> Optional[Tuple[str, ...]]:
        if len(raw) < 5:
            return None
        argc = int.from_bytes(raw[:4], byteorder=sys.byteorder, signed=True)
        if not 1 <= argc <= 20000:
            return None
        offset = raw.find(b"\0", 4)  # skip exec path, not argv[0]
        if offset < 0:
            return None
        while offset < len(raw) and raw[offset] == 0:
            offset += 1
        arguments = []
        for _ in range(argc):
            end = raw.find(b"\0", offset)
            if end < 0:
                return None
            arguments.append(os.fsdecode(raw[offset:end]))
            offset = end + 1
        return tuple(arguments)


class PsProcessLister:
    """Kernel paths classify PIDs; display names only scope unreadable identities.

    Kodi/XBMC indicators (including Test.app and XBMCHelper) require kernel
    identity. Other unreadable identities may be omitted. A disguised Kodi
    process with both an unrelated display name and unreadable kernel path can
    escape detection; this census does not claim comprehensive discovery.
    Successful lookups always retain their kernel path, regardless of name.
    ESRCH confirmation and target-specific identity checks remain mandatory.
    """

    PS = "/bin/ps"

    def __init__(self, runner: Callable[..., Any] = subprocess.run,
                 native: Optional[Any] = None) -> None:
        self._run = runner
        self._native = native

    @property
    def native(self) -> Any:
        if self._native is None:
            self._native = MacProcessReader()
        return self._native

    def kernel_processes(self, listed: Iterable[ProcessInfo]) -> List[ProcessInfo]:
        found = []
        pending = set()
        for process in listed:
            # macOS reserves PID 0 for the kernel, never a user executable.
            # Exclude only that numeric identity, regardless of its ps name.
            if process.pid == 0:
                continue
            try:
                exe = self.native.executable(process.pid)
            except ProcessVanished:
                pending.add(process.pid)
                continue
            if not exe:
                # Validated ps text is a conservative hint, never executable authority.
                # Substring matching also covers auxiliary and renamed display prefixes.
                if not any(name in process.exe.casefold() for name in _KODI_NAME_PREFIXES):
                    continue
                category = getattr(self.native, "last_executable_failure", None)
                if type(category) is not str or category not in _EXECUTABLE_FAILURE_CATEGORIES:
                    category = "ERRNO_UNAVAILABLE"
                raise HelperError("process_listing_failed", stage="executable_lookup",
                                  reason="identity_unavailable", pid=process.pid,
                                  errno_category=category)
            found.append(ProcessInfo(process.pid, exe))
        if pending:
            # One successful, structurally complete snapshot validates every
            # pending PID. Presence (including reuse) or uncertainty refuses.
            # Absence is point-in-time evidence, not continuous exclusion.
            if pending & self._fresh_pid_snapshot():
                raise HelperError("process_listing_failed", stage="esrch_confirmation",
                                  reason="pending_pid_present")
        return found

    def _fresh_pid_snapshot(self) -> Set[int]:
        """Use the same structural validation, retaining only confirmation PIDs."""
        try:
            code, text = self._ps(["-axww", "-o", "pid=,comm="])
        except HelperError:
            raise HelperError("process_listing_failed", stage="confirmation_ps",
                              reason="execution_failed") from None
        if code != 0:
            raise HelperError("process_listing_failed", stage="confirmation_ps", reason="nonzero_exit")
        try:
            return {process.pid for process in parse_ps_listing(text)}
        except HelperError as exc:
            raise HelperError("process_listing_failed", stage="confirmation_parse",
                              reason=exc.detail["reason"]) from None

    def _ps(self, arguments: Sequence[str]) -> Tuple[int, str]:
        try:
            proc = self._run(
                [self.PS, *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                timeout=30,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise HelperError("process_listing_failed", stage="ps_execution", reason="execution_failed") from None
        return proc.returncode, proc.stdout.decode("utf-8", "replace")

    def list_all(self) -> List[ProcessInfo]:
        try:
            code, text = self._ps(["-axww", "-o", "pid=,comm="])
        except HelperError:
            raise HelperError("process_listing_failed", stage="initial_ps", reason="execution_failed") from None
        if code != 0:
            raise HelperError("process_listing_failed", stage="initial_ps", reason="nonzero_exit")
        return self.kernel_processes(parse_ps_listing(text))

    def command_line(self, pid: int) -> Optional[Tuple[str, ...]]:
        try:
            before = self.native.executable(pid)
            argv = self.native.argv(pid)
            after = self.native.executable(pid)
        except ProcessVanished:
            return None  # unavailable target identity, regardless of PID liveness
        if not before or before != after or not argv:
            return None
        # Preserve the two sanctioned Data-volume spellings without accepting
        # an unrelated argv[0] as evidence of executable identity.
        if (argv[0] != before and argv[0] != _DATA_VOLUME_ALIAS + before
                and before != _DATA_VOLUME_ALIAS + argv[0]):
            return None
        return argv


def lsof_listener_pids(port: int, runner: Callable[..., Any] = subprocess.run) -> Set[int]:
    """PIDs with a TCP LISTEN socket on port, at any local address."""
    command = ["/usr/sbin/lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-Fp"]
    try:
        proc = runner(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": "/usr/sbin:/usr/bin:/bin", "LC_ALL": "C"},
            timeout=30,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise HelperError("listener_lookup_failed") from None
    text = proc.stdout.decode("utf-8", "replace")
    if proc.returncode == 1 and not text.strip():
        return set()  # lsof exits 1 when nothing matches
    if proc.returncode != 0:
        raise HelperError("listener_lookup_failed")
    return {int(line[1:]) for line in text.splitlines() if line.startswith("p") and line[1:].isdigit()}


def _kodi_like(exe: str) -> bool:
    """String-only test: never touches the filesystem for a foreign process."""
    parts = [part.casefold() for part in exe.split("/") if part]
    if not parts:
        return False
    if parts[-1].startswith(_KODI_NAME_PREFIXES):
        return True
    return any(
        part.endswith(".app") and part.startswith(_KODI_NAME_PREFIXES) for part in parts
    )


@dataclass(frozen=True)
class ProcessView:
    test_app: Tuple[ProcessInfo, ...]
    inside_bundle_other: Tuple[ProcessInfo, ...]
    foreign: Tuple[ProcessInfo, ...]
    # Exact sanctioned auxiliary executables only (see AUXILIARY_RELATIVE_PARTS).
    auxiliary: Tuple[ProcessInfo, ...] = ()


def classify_processes(
    processes: Iterable[ProcessInfo], target: TestAppTarget, executable: str
) -> ProcessView:
    aliases = set(target.exe_aliases(executable))
    auxiliary_aliases = set(target.auxiliary_aliases())
    root = os.fspath(target.root)
    inside_prefixes = (root + "/", _DATA_VOLUME_ALIAS + root + "/")
    main: List[ProcessInfo] = []
    auxiliary: List[ProcessInfo] = []
    other: List[ProcessInfo] = []
    foreign: List[ProcessInfo] = []
    for process in processes:
        if process.exe in aliases:
            main.append(process)
        elif process.exe in auxiliary_aliases:
            # Exact kernel-path equality only: never a basename, suffix, prefix,
            # name, argv or parent-pid match. Anything else inside the bundle
            # falls through to ``other`` and is refused.
            auxiliary.append(process)
        elif process.exe.startswith(inside_prefixes):
            other.append(process)
        elif _kodi_like(process.exe):
            foreign.append(process)
    return ProcessView(tuple(main), tuple(other), tuple(foreign), tuple(auxiliary))


@dataclass(frozen=True)
class Identity:
    bundle: BundleInfo
    state: str  # "not_running" | "running_portable"
    pid: Optional[int]
    test_app_process_count: int
    auxiliary_process_count: int = 0

    def report(self) -> Dict[str, Any]:
        bundle = self.bundle
        process: Dict[str, Any] = {
            "pid": self.pid,
            "portable_flag": True if self.state == "running_portable" else None,
            "state": self.state,
            "test_app_process_count": self.test_app_process_count,
        }
        if self.auxiliary_process_count:
            # Audit trail only: a fixed name and a bounded count, never a path.
            process["auxiliary"] = AUXILIARY_NAME
            process["auxiliary_process_count"] = self.auxiliary_process_count
        return {
            "bundle": {
                "build_version": bundle.build_version,
                "executable": bundle.executable,
                "identifier": bundle.identifier,
                "info_plist_sha256": bundle.info_plist_sha256,
                "package_type": bundle.package_type,
                "short_version": bundle.short_version,
            },
            "layout": {
                "addons_dir_present": bundle.addons_dir_present,
                "portable_data_present": bundle.portable_data_present,
                "userdata_dir_present": bundle.userdata_dir_present,
            },
            "process": process,
        }


def identify(services: "Services", require: Optional[str] = None) -> Identity:
    """Prove which Test.app this is and whether exactly one portable instance runs.

    require="not_running" or "running" additionally enforces that process state;
    "not_running" holds only when no main process, no sanctioned auxiliary and
    no other in-bundle process exists. Any ambiguity fails closed.
    """
    bundle = inspect_bundle(services.target)
    try:
        processes = services.process_lister.list_all()
    except HelperError:
        raise
    except Exception:
        raise HelperError("process_listing_failed") from None
    view = classify_processes(processes, services.target, bundle.executable)
    if view.foreign:
        raise HelperError("foreign_kodi_process_present", foreign_kodi_process_count=len(view.foreign))
    if view.inside_bundle_other:
        raise HelperError("test_app_process_mismatch", process_count=len(view.inside_bundle_other))
    if len(view.test_app) > 1:
        raise HelperError("multiple_test_app_processes", process_count=len(view.test_app))
    # The sanctioned auxiliary is accepted only beside exactly one main process
    # that passes every check below. Several are ambiguous, and one on its own
    # is a detached helper that outlived Kodi: the bundle is not quiescent, so
    # it must never read as "not_running" (staging relies on that proof).
    if len(view.auxiliary) > 1 or (view.auxiliary and not view.test_app):
        raise HelperError(
            "test_app_process_mismatch",
            process_count=len(view.auxiliary),
            auxiliary_process_count=len(view.auxiliary),
            test_app_process_count=len(view.test_app),
        )
    if not view.test_app:
        identity = Identity(bundle, "not_running", None, 0)
    else:
        process = view.test_app[0]
        try:
            command = services.process_lister.command_line(process.pid)
        except HelperError:
            raise
        except Exception:
            raise HelperError("test_app_process_ambiguous") from None
        if (not isinstance(command, tuple) or not command
                or command[0] not in services.target.exe_aliases(bundle.executable)):
            raise HelperError("test_app_process_ambiguous", pid=process.pid)
        # -p must be an option, not the value of an unknown/data-path option.
        # Refuse ambiguous prefixes; the documented launch starts with -p.
        portable = False
        for argument in command[1:]:
            if argument == "-p":
                portable = True
                break
            if argument not in ("--debug", "-fs", "--fullscreen", "--standalone",
                                "-q", "--quiet"):
                break
        if not portable:
            raise HelperError("test_app_not_portable", pid=process.pid)
        identity = Identity(bundle, "running_portable", process.pid, 1, len(view.auxiliary))
    if require == "not_running" and identity.state != "not_running":
        raise HelperError("test_app_running", pid=identity.pid)
    if require == "running" and identity.state == "not_running":
        raise HelperError("test_app_not_running")
    return identity


# ---------------------------------------------------------------------------
# Exact candidate source: Git objects of an explicit commit
# ---------------------------------------------------------------------------

_GIT_SAFE_PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
_PATH_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f\\]")
_ALLOWED_GIT_MODES = frozenset({"100644", "100755"})


def find_git() -> Optional[str]:
    return shutil.which("git", path="/usr/bin:/bin")


def _git_environment(git_exe: str) -> Dict[str, str]:
    return {
        "PATH": os.path.dirname(git_exe) + os.pathsep + _GIT_SAFE_PATH,
        "LC_ALL": "C",
        "LANG": "C",
        # Replace refs and user/system config must not influence the bytes.
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_LITERAL_PATHSPECS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    }


@dataclass(frozen=True)
class CommitIdentity:
    commit: str
    tree: str
    object_format: str  # "sha1" | "sha256"


@dataclass(frozen=True)
class GitTreeEntry:
    mode: str
    oid: str
    path: str


class GitSource:
    """Read-only Git plumbing against one repository (object data only)."""

    def __init__(
        self,
        repo: Path,
        git_exe: Optional[str],
        runner: Callable[..., Any] = subprocess.run,
        timeout: float = 60.0,
    ) -> None:
        if not git_exe:
            raise HelperError("candidate_git_unavailable")
        self.repo = repo
        self.git_exe = git_exe
        self._runner = runner
        self._timeout = timeout

    def _run(
        self, arguments: Sequence[str], *, stdin: Optional[bytes] = None,
        failure: str = "candidate_git_failed",
    ) -> bytes:
        command = [self.git_exe, "--no-pager", "-C", os.fspath(self.repo), *arguments]
        try:
            proc = self._runner(
                command,
                input=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_git_environment(self.git_exe),
                timeout=self._timeout,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise HelperError(failure) from None
        if proc.returncode != 0:
            raise HelperError(failure, returncode=proc.returncode)
        if len(proc.stdout) > MAX_GIT_OUTPUT:
            raise HelperError("candidate_git_output_too_large")
        return proc.stdout

    def resolve_commit(self, commit: str) -> CommitIdentity:
        """Accept only a full object id that names a commit; no refs, no tags."""
        if not (_HEX40.fullmatch(commit) or _HEX64.fullmatch(commit)):
            raise HelperError("candidate_id_invalid")
        kind = self._run(["cat-file", "-t", commit], failure="candidate_commit_missing").strip()
        if kind != b"commit":
            raise HelperError("candidate_not_a_commit")
        verified = self._run(
            ["rev-parse", "--verify", "--quiet", commit + "^{commit}"],
            failure="candidate_commit_missing",
        ).strip().decode("ascii", "replace")
        if verified != commit:
            raise HelperError("candidate_id_mismatch")
        tree = self._run(["rev-parse", "--verify", commit + "^{tree}"]).strip().decode("ascii", "replace")
        object_format = self._run(["rev-parse", "--show-object-format"]).strip().decode("ascii", "replace")
        expected_length = {"sha1": 40, "sha256": 64}.get(object_format)
        if (
            expected_length is None
            or len(commit) != expected_length
            or not re.fullmatch(r"[0-9a-f]{%d}" % expected_length, tree)
        ):
            raise HelperError("candidate_object_format_invalid")
        return CommitIdentity(commit, tree, object_format)

    def subtree_oid(self, identity: CommitIdentity, path: str) -> str:
        oid = self._run(
            ["rev-parse", "--verify", f"{identity.commit}:{path}"]
        ).strip().decode("ascii", "replace")
        if not re.fullmatch(r"[0-9a-f]{%d}" % len(identity.commit), oid):
            raise HelperError("candidate_tree_malformed")
        return oid

    def list_tree(self, identity: CommitIdentity, pathspecs: Sequence[str]) -> List[GitTreeEntry]:
        output = self._run(
            ["ls-tree", "-r", "-z", "--full-tree", identity.commit, "--", *pathspecs]
        )
        entries: List[GitTreeEntry] = []
        for record in output.split(b"\0"):
            if not record:
                continue
            meta, separator, raw_path = record.partition(b"\t")
            fields = meta.split(b" ")
            if not separator or len(fields) != 3:
                raise HelperError("candidate_tree_malformed")
            try:
                mode, kind, oid = (field_.decode("ascii") for field_ in fields)
                path = raw_path.decode("utf-8")
            except UnicodeDecodeError:
                raise HelperError("candidate_unsafe_entry") from None
            if kind != "blob" or mode not in _ALLOWED_GIT_MODES:
                # Symlinks (120000), submodules (160000) and anything else.
                raise HelperError("candidate_unsafe_entry", mode=mode)
            if not re.fullmatch(r"[0-9a-f]{%d}" % len(identity.commit), oid):
                raise HelperError("candidate_tree_malformed")
            validate_repo_path(path)
            entries.append(GitTreeEntry(mode, oid, path))
        return sorted(entries, key=lambda entry: entry.path)

    def read_blobs(self, identity: CommitIdentity, oids: Sequence[str]) -> Dict[str, bytes]:
        """Blob bytes by oid; every blob is re-hashed so objects cannot be swapped."""
        unique = list(dict.fromkeys(oids))
        if not unique:
            return {}
        output = self._run(["cat-file", "--batch"], stdin=("\n".join(unique) + "\n").encode("ascii"))
        position = 0
        blobs: Dict[str, bytes] = {}
        for expected in unique:
            newline = output.find(b"\n", position)
            if newline < 0:
                raise HelperError("candidate_blob_stream_malformed")
            header = output[position:newline].decode("ascii", "replace").split(" ")
            position = newline + 1
            if len(header) != 3 or header[0] != expected or header[1] != "blob":
                raise HelperError("candidate_blob_missing")
            if not header[2].isdigit():
                raise HelperError("candidate_blob_stream_malformed")
            size = int(header[2])
            if size > MAX_BLOB_BYTES:
                raise HelperError("candidate_blob_too_large")
            data = output[position:position + size]
            if len(data) != size or output[position + size:position + size + 1] != b"\n":
                raise HelperError("candidate_blob_stream_malformed")
            position += size + 1
            if git_object_id(b"blob", data, identity.object_format) != expected:
                raise HelperError("candidate_blob_mismatch")
            blobs[expected] = data
        return blobs


def validate_repo_path(path: str) -> None:
    """A repository path must be a plain relative path with safe components."""
    if not path or len(path) > 240 or path.startswith("/") or path.endswith("/"):
        raise HelperError("candidate_unsafe_entry")
    for component in path.split("/"):
        if (
            component in ("", ".", "..")
            or _PATH_BAD_CHARS.search(component)
            or component.casefold() == ".git"
        ):
            raise HelperError("candidate_unsafe_entry")


def _collision_key(path: str) -> str:
    # APFS preserves case and normalization but compares insensitively.
    return unicodedata.normalize("NFD", path).casefold()


@dataclass(frozen=True)
class CandidateFile:
    path: str
    mode: str
    blob: str
    data: bytes

    @property
    def sha256(self) -> str:
        return sha256_hex(self.data)

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class Candidate:
    identity: CommitIdentity
    resources_tree: str
    product: Tuple[CandidateFile, ...]
    tools: Tuple[CandidateFile, ...]
    addon_version: str
    adapter_version: str

    def product_file(self, path: str) -> CandidateFile:
        for item in self.product:
            if item.path == path:
                return item
        raise HelperError("candidate_incomplete")

    def source_file(self, path: str) -> CandidateFile:
        for item in (*self.product, *self.tools):
            if item.path == path:
                return item
        raise HelperError("candidate_incomplete")


def parse_addon_xml(data: bytes) -> Tuple[str, str]:
    """(id, version) of an addon.xml; DTDs and entities are refused outright."""
    if len(data) > MAX_XML_BYTES or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("unsafe xml")
    root = ET.fromstring(data)
    if root.tag != "addon":
        raise ValueError("not an addon")
    addon_id = root.get("id", "")
    version = root.get("version", "")
    if not _ADDON_ID_RE.fullmatch(addon_id) or not _VERSION_RE.fullmatch(version):
        raise ValueError("bad id or version")
    return addon_id, version


def declared_adapter_version(source: bytes) -> Optional[str]:
    """ADAPTER_VERSION read as a literal; the candidate module is never imported."""
    try:
        tree = ast.parse(source, filename="<adapter-support>")
    except (SyntaxError, ValueError):
        return None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "ADAPTER_VERSION"
        ):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                return None
            return value if isinstance(value, str) and _VERSION_RE.fullmatch(value) else None
    return None


def load_candidate(source: GitSource, commit: str) -> Candidate:
    """Read the product set and the builder inputs of one commit from Git objects."""
    identity = source.resolve_commit(commit)
    product_entries = source.list_tree(identity, [*PRODUCT_ROOT_FILES, *PRODUCT_TREE_DIRS])
    tools_entries = source.list_tree(identity, [BUILDER_TREE_DIR])
    for entry in product_entries:
        if entry.path not in PRODUCT_ROOT_FILES and not any(
            entry.path.startswith(prefix + "/") for prefix in PRODUCT_TREE_DIRS
        ):
            raise HelperError("candidate_unsafe_entry")
    for entry in tools_entries:
        if not entry.path.startswith(BUILDER_TREE_DIR + "/"):
            raise HelperError("candidate_unsafe_entry")
    everything = [*product_entries, *tools_entries]
    if len(everything) > MAX_CANDIDATE_FILES:
        raise HelperError("candidate_too_large")
    keys: Set[str] = set()
    for entry in everything:
        key = _collision_key(entry.path)
        if key in keys:
            raise HelperError("candidate_path_collision")
        keys.add(key)
    for entry in everything:
        # A file may not collide with another entry's parent directory either.
        if any(_collision_key(parent) in keys for parent in _parents(entry.path)):
            raise HelperError("candidate_path_collision")
    product_paths = {entry.path for entry in product_entries}
    tools_paths = {entry.path for entry in tools_entries}
    missing = [path for path in PRODUCT_REQUIRED if path not in product_paths] + [
        path for path in BUILDER_REQUIRED if path not in tools_paths
    ]
    if missing:
        raise HelperError("candidate_incomplete", missing_count=len(missing))
    blobs = source.read_blobs(identity, [entry.oid for entry in everything])
    if sum(len(data) for data in blobs.values()) > MAX_CANDIDATE_BYTES:
        raise HelperError("candidate_too_large")
    product = tuple(CandidateFile(e.path, e.mode, e.oid, blobs[e.oid]) for e in product_entries)
    tools = tuple(CandidateFile(e.path, e.mode, e.oid, blobs[e.oid]) for e in tools_entries)
    candidate_addon = next(item for item in product if item.path == "addon.xml")
    try:
        addon_id, addon_version = parse_addon_xml(candidate_addon.data)
    except (ET.ParseError, ValueError):
        raise HelperError("candidate_addon_xml_invalid") from None
    if addon_id != BUILD_MANAGER_ID:
        raise HelperError("candidate_addon_xml_invalid")
    support = next(item for item in tools if item.path == "tools/bm023a_adapter_support.py")
    adapter_version = declared_adapter_version(support.data)
    if adapter_version is None:
        raise HelperError("candidate_incomplete", reason="adapter_version")
    return Candidate(
        identity=identity,
        resources_tree=source.subtree_oid(identity, "resources"),
        product=product,
        tools=tools,
        addon_version=addon_version,
        adapter_version=adapter_version,
    )


def _parents(path: str) -> List[str]:
    parts = path.split("/")
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


# ---------------------------------------------------------------------------
# Machine-local configuration (schema validated, never holds credentials)
# ---------------------------------------------------------------------------

_CONFIG_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,127}")
_USERNAME_RE = re.compile(r"[A-Za-z0-9._\-@]{1,64}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_CREDENTIAL_KEY_RE = re.compile(r"pass|secret|token|credential|auth|cookie|api_?key", re.IGNORECASE)
DEFAULT_RPC_HOST = "127.0.0.1"
DEFAULT_RPC_USERNAME = "kodi"


def _no_duplicate_keys(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def parse_json_strict(data: bytes) -> Any:
    return json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)


def validate_loopback_host(host: Any) -> str:
    """Loopback IP literals only; hostnames are never resolved."""
    if not isinstance(host, str):
        raise HelperError("rpc_host_not_loopback")
    if host == "localhost":
        return "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise HelperError("rpc_host_not_loopback") from None
    # Only plain 127.0.0.0/8 and ::1. IPv4-mapped IPv6 literals and zone ids are
    # refused outright: how ipaddress classifies them differs between Python versions.
    if "%" in host or (isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None):
        raise HelperError("rpc_host_not_loopback")
    if not address.is_loopback:
        raise HelperError("rpc_host_not_loopback")
    return str(address)


def validate_port(port: Any) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise HelperError("rpc_port_invalid")
    return port


def _scan_credential_keys(node: Any) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and _CREDENTIAL_KEY_RE.search(key):
                raise HelperError("config_credential_field")
            _scan_credential_keys(value)
    elif isinstance(node, list):
        for item in node:
            _scan_credential_keys(item)


def check_cli_path(raw: Any, services: "Services", *, allow_inside_app: bool = False) -> Path:
    """Normalize a user-supplied path and refuse forbidden/symlinked locations."""
    path = normalize_path(raw)
    if is_forbidden_path(path):
        raise HelperError("argument_path_forbidden")
    if not allow_inside_app and services.target.contains(path):
        raise HelperError("argument_path_inside_test_app")
    try:
        reject_symlink_components(path)
    except FsProblem:
        raise HelperError("argument_path_symlink") from None
    return path


def load_config(path: Path, services: "Services") -> Dict[str, Any]:
    """Validate the machine-local config; returns {"adapter": ..., "rpc": ...}."""
    path = check_cli_path(path, services)
    try:
        raw = read_regular_file(path, MAX_CONFIG_BYTES)
    except FsProblem as exc:
        raise HelperError(
            "argument_path_not_found" if exc.kind == "absent" else "config_unreadable"
        ) from None
    if raw.st_mode & 0o022 or raw.st_uid != os.getuid():
        raise HelperError("config_unsafe_permissions")
    try:
        document = parse_json_strict(raw.data)
    except (ValueError, UnicodeDecodeError):
        raise HelperError("config_invalid", reason="json") from None
    if not isinstance(document, dict):
        raise HelperError("config_invalid", reason="root")
    _scan_credential_keys(document)
    if not set(document) <= {"schema", "adapter", "rpc"} or document.get("schema") != CONFIG_SCHEMA:
        raise HelperError("config_invalid", reason="keys")
    adapter_values: Optional[Dict[str, str]] = None
    if "adapter" in document:
        adapter_values = _validate_adapter_values(document["adapter"], services)
    rpc = _validate_rpc_section(document.get("rpc", {}))
    # The machine-local paths must never be echoed by any output.
    for key in ADAPTER_PATH_KEYS:
        if adapter_values is not None:
            services.secrets.register(adapter_values[key], minimum=8)
    return {"adapter": adapter_values, "rpc": rpc}


def _validate_adapter_values(section: Any, services: Optional["Services"] = None) -> Dict[str, str]:
    if (not isinstance(section, dict) or not set(ADAPTER_CONFIG_KEYS) <= set(section) or
            not set(section) <= set(ADAPTER_CONFIG_KEYS) | {"PLATFORM_MANIFEST_SHA256"}):
        raise HelperError("config_invalid", reason="adapter_keys")
    values: Dict[str, str] = {}
    for key in ADAPTER_CONFIG_KEYS:
        value = section[key]
        if not isinstance(value, str) or not value or len(value) > 4096 or _CONTROL_RE.search(value):
            raise HelperError("config_invalid", reason="adapter_value", key=key)
        if key in ADAPTER_PATH_KEYS:
            if not os.path.isabs(value) or os.path.normpath(value) != value:
                raise HelperError("config_invalid", reason="adapter_path", key=key)
            path = normalize_path(value)
            if services is not None and services.target.contains(path):
                raise HelperError("argument_path_inside_test_app")
            try:
                reject_symlink_components(path)
            except FsProblem:
                raise HelperError("argument_path_symlink") from None
            value = os.fspath(path)
        elif not _CONFIG_ID_RE.fullmatch(value):
            raise HelperError("config_invalid", reason="adapter_id", key=key)
        values[key] = value
    if "PLATFORM_MANIFEST_SHA256" in section:
        pin = section["PLATFORM_MANIFEST_SHA256"]
        if not isinstance(pin, str) or not _HEX64.fullmatch(pin):
            raise HelperError("config_invalid", reason="platform_manifest_sha256")
        values["PLATFORM_MANIFEST_SHA256"] = pin
    return values


def _validate_rpc_section(section: Any) -> Dict[str, Any]:
    if not isinstance(section, dict) or not set(section) <= {"host", "port", "username"}:
        raise HelperError("config_invalid", reason="rpc_keys")
    rpc: Dict[str, Any] = {}
    if "host" in section:
        rpc["host"] = validate_loopback_host(section["host"])
    if "port" in section:
        rpc["port"] = validate_port(section["port"])
    if "username" in section:
        if not isinstance(section["username"], str) or not _USERNAME_RE.fullmatch(section["username"]):
            raise HelperError("config_invalid", reason="rpc_username")
        rpc["username"] = section["username"]
    return rpc


def config_fingerprint(values: Mapping[str, str]) -> str:
    """Fingerprint of the six adapter values; the values themselves never leave."""
    canonical = json.dumps({key: values[key] for key in (*ADAPTER_CONFIG_KEYS, "PLATFORM_MANIFEST_SHA256")
        if key in values}, sort_keys=True, separators=(",", ":"))
    return "sha256:" + sha256_hex(b"bm-test-app-config-fingerprint/1\n" + canonical.encode("utf-8"))


# ---------------------------------------------------------------------------
# Driver build: run the CANDIDATE's own builder on a temp export of the commit
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DriverBuild:
    files: Tuple[Tuple[str, bytes], ...]
    addon_version: str
    adapter_version: str
    frozen_install_sha256: str

    def data(self, name: str) -> bytes:
        return dict(self.files)[name]


def export_candidate(workspace: Path, candidate: Candidate) -> Path:
    """Write the product and builder files of the commit into workspace/export."""
    export_root = workspace / "export"
    try:
        os.mkdir(export_root, 0o700)
        for item in (*candidate.product, *candidate.tools):
            destination = export_root / item.path
            if not is_inside(destination, export_root):
                raise HelperError("candidate_export_failed")
            os.makedirs(destination.parent, mode=0o700, exist_ok=True)
            write_new_file(destination, item.data, 0o755 if item.mode == "100755" else 0o644)
    except OSError:
        raise HelperError("candidate_export_failed") from None
    return export_root


def _parse_adapter_config(source: bytes) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for node in ast.parse(source, filename="<adapter-config>").body:
        if not (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            raise ValueError("unexpected statement")
        key = node.targets[0].id
        value = ast.literal_eval(node.value)
        if not isinstance(value, str) or key in values:
            raise ValueError("bad assignment")
        values[key] = value
    return values


def build_driver(
    candidate: Candidate,
    adapter_values: Mapping[str, str],
    workspace: Path,
    python_exe: str,
    runner: Callable[..., Any] = subprocess.run,
) -> DriverBuild:
    export_root = export_candidate(workspace, candidate)
    config_dir = workspace / "cfg"
    output_dir = workspace / "driver-out"
    try:
        os.mkdir(config_dir, 0o700)
        os.mkdir(output_dir, 0o700)
        # The six machine-local values reach the builder through a private file
        # (its existing --reuse-config-from input), never through argv.
        config_text = "".join(f"{key} = {adapter_values[key]!r}\n" for key in ADAPTER_CONFIG_KEYS)
        config_file = config_dir / "adapter_config_input.py"
        write_new_file(config_file, config_text.encode("utf-8"), 0o600)
    except OSError:
        raise HelperError("driver_build_failed", reason="workspace") from None
    command = [
        python_exe, "-I", "-B",
        os.fspath(export_root / "tools" / "build_bm023a_adapter.py"),
        "--output-dir", os.fspath(output_dir),
        "--reuse-config-from", os.fspath(config_file),
    ]
    if candidate.adapter_version == "0.0.17":
        command += ["--candidate-commit", candidate.identity.commit]
        if "PLATFORM_MANIFEST_SHA256" in adapter_values:
            command += ["--platform-manifest-sha256", adapter_values["PLATFORM_MANIFEST_SHA256"]]
    try:
        proc = runner(
            command,
            cwd=os.fspath(workspace),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C", "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=120,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise HelperError("driver_build_failed", reason="launch") from None
    if proc.returncode != 0:
        raise HelperError("driver_build_failed", returncode=proc.returncode)
    driver_dir = output_dir / DRIVER_ID
    try:
        listing = walk_tree(driver_dir)
        if any(entry.kind != "file" for entry in listing) or sorted(
            entry.rel for entry in listing
        ) != sorted(DRIVER_FILES):
            raise HelperError("driver_output_unexpected")
        files = {name: read_regular_file(driver_dir / name, MAX_BLOB_BYTES).data for name in DRIVER_FILES}
    except FsProblem:
        raise HelperError("driver_output_unexpected") from None
    for name, source_path in DRIVER_SOURCE_PATHS.items():
        if files[name] != candidate.source_file(source_path).data:
            raise HelperError("driver_source_mismatch", file=name)
    frozen_digest = candidate.source_file("resources/lib/frozen_install.py").sha256
    try:
        generated = _parse_adapter_config(files["adapter_config.py"])
    except (SyntaxError, ValueError):
        raise HelperError("driver_config_mismatch") from None
    expected_keys = set(ADAPTER_CONFIG_KEYS) | {"EXPECTED_FROZEN_INSTALL_SHA256"}
    if candidate.adapter_version == "0.0.17":
        expected_keys.add("PLATFORM_SOURCE_BINDING")
    if set(generated) != expected_keys or any(
        generated[key] != adapter_values[key] for key in ADAPTER_CONFIG_KEYS
    ) or generated["EXPECTED_FROZEN_INSTALL_SHA256"] != frozen_digest:
        raise HelperError("driver_config_mismatch")
    if candidate.adapter_version == "0.0.17":
        expected_binding = _adapter.platform_source_binding(
            {item.path: item.sha256 for item in candidate.product},
            {name: sha256_hex(data) for name, data in files.items()
                if name in _adapter._PLATFORM_ADAPTER_FILES},
            candidate.identity.commit, adapter_values.get("PLATFORM_MANIFEST_SHA256", ""))
        if generated.get("PLATFORM_SOURCE_BINDING") != expected_binding:
            raise HelperError("driver_config_mismatch")
    try:
        driver_id, driver_version = parse_addon_xml(files["addon.xml"])
    except (ET.ParseError, ValueError):
        raise HelperError("driver_version_mismatch") from None
    if driver_id != DRIVER_ID or driver_version != candidate.adapter_version:
        raise HelperError("driver_version_mismatch")
    return DriverBuild(
        files=tuple(sorted(files.items())),
        addon_version=driver_version,
        adapter_version=candidate.adapter_version,
        frozen_install_sha256=frozen_digest,
    )


# ---------------------------------------------------------------------------
# Stage manifest: binds the exact staged bytes
# ---------------------------------------------------------------------------

def tool_identity() -> Dict[str, str]:
    try:
        digest = sha256_hex(Path(__file__).resolve().read_bytes())
    except OSError:
        digest = "0" * 64
    return {"name": HELPER_NAME, "schema": OUTPUT_SCHEMA, "sha256": digest}


def build_manifest(
    candidate: Candidate,
    driver: DriverBuild,
    fingerprint: str,
    created_utc: str,
) -> Dict[str, Any]:
    product = sorted(candidate.product, key=lambda item: item.path)
    build_manager_files = [
        {
            "git_blob": item.blob,
            "git_mode": item.mode,
            "path": item.path,
            "sha256": item.sha256,
            "size": item.size,
        }
        for item in product
    ]
    driver_files = []
    for name, data in driver.files:
        source_path = DRIVER_SOURCE_PATHS.get(name)
        driver_files.append({
            "generated": source_path is None,
            "path": name,
            "sha256": sha256_hex(data),
            "size": len(data),
            "source_git_blob": candidate.source_file(source_path).blob if source_path else None,
            "source_git_path": source_path,
        })
    tool = tool_identity()
    return {
        "build_manager": {
            "addon_id": BUILD_MANAGER_ID,
            "addon_version": candidate.addon_version,
            "file_count": len(build_manager_files),
            "files": build_manager_files,
            "install_dir": BUILD_MANAGER_ID,
            "total_bytes": sum(entry["size"] for entry in build_manager_files),
            "tree_sha256": tree_digest(
                (entry["path"], entry["sha256"], entry["size"]) for entry in build_manager_files
            ),
        },
        "candidate": {
            "commit": candidate.identity.commit,
            "object_format": candidate.identity.object_format,
            "resources_tree": candidate.resources_tree,
            "tree": candidate.identity.tree,
        },
        "configuration_fingerprint": fingerprint,
        "created_utc": created_utc,
        "driver": {
            "addon_id": DRIVER_ID,
            "addon_version": driver.addon_version,
            "adapter_version": driver.adapter_version,
            "default_py_sha256": sha256_hex(driver.data("default.py")),
            "file_count": len(driver_files),
            "files": driver_files,
            "frozen_install_sha256": driver.frozen_install_sha256,
            "install_dir": DRIVER_ID,
            "total_bytes": sum(entry["size"] for entry in driver_files),
            "tree_sha256": tree_digest(
                (entry["path"], entry["sha256"], entry["size"]) for entry in driver_files
            ),
        },
        "ignored_runtime_artifacts": ["__pycache__"],
        "schema": MANIFEST_SCHEMA,
        "tool": {"name": tool["name"], "sha256": tool["sha256"]},
    }


def manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    return canonical_json(manifest).encode("ascii")


def _need(condition: bool, name: str) -> None:
    if not condition:
        raise HelperError("manifest_invalid", field=name)


def _is_hex(value: Any, length: int = 64) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _manifest_path_ok(path: Any) -> bool:
    if not isinstance(path, str) or not path or len(path) > 240 or path.startswith("/"):
        return False
    return all(
        part not in ("", ".", "..") and not _PATH_BAD_CHARS.search(part) and part.casefold() != ".git"
        for part in path.split("/")
    )


def _validate_tree_files(files: Any, key_set: frozenset, name: str) -> None:
    _need(isinstance(files, list) and 0 < len(files) <= MAX_CANDIDATE_FILES, name)
    seen: Set[str] = set()
    previous = ""
    for entry in files:
        _need(isinstance(entry, dict) and set(entry) == key_set, name)
        path = entry["path"]
        _need(_manifest_path_ok(path) and path > previous, name + ".path")
        previous = path
        collision = _collision_key(path)
        _need(collision not in seen, name + ".collision")
        seen.add(collision)
        _need(_is_hex(entry["sha256"]) and _is_count(entry["size"]), name + ".hash")
    for entry in files:
        for parent in _parents(entry["path"]):
            _need(_collision_key(parent) not in seen, name + ".collision")


_BM_FILE_KEYS = frozenset({"git_blob", "git_mode", "path", "sha256", "size"})
_DRIVER_FILE_KEYS = frozenset({"generated", "path", "sha256", "size", "source_git_blob", "source_git_path"})
_TREE_KEYS = frozenset({
    "addon_id", "addon_version", "file_count", "files", "install_dir", "total_bytes", "tree_sha256",
})


def validate_manifest(document: Any) -> Dict[str, Any]:
    """Strict, closed-schema validation; unknown keys and bad shapes are refused."""
    _need(isinstance(document, dict), "root")
    _need(
        set(document) == {
            "build_manager", "candidate", "configuration_fingerprint", "created_utc", "driver",
            "ignored_runtime_artifacts", "schema", "tool",
        },
        "keys",
    )
    _need(document["schema"] == MANIFEST_SCHEMA, "schema")
    _need(isinstance(document["created_utc"], str) and _UTC_RE.fullmatch(document["created_utc"]), "created_utc")
    _need(document["ignored_runtime_artifacts"] == ["__pycache__"], "ignored_runtime_artifacts")
    fingerprint = document["configuration_fingerprint"]
    _need(isinstance(fingerprint, str) and fingerprint.startswith("sha256:") and _is_hex(fingerprint[7:]), "configuration_fingerprint")
    tool = document["tool"]
    _need(isinstance(tool, dict) and set(tool) == {"name", "sha256"} and tool["name"] == HELPER_NAME and _is_hex(tool["sha256"]), "tool")
    candidate = document["candidate"]
    _need(isinstance(candidate, dict) and set(candidate) == {"commit", "object_format", "resources_tree", "tree"}, "candidate")
    length = {"sha1": 40, "sha256": 64}.get(candidate["object_format"])
    _need(length is not None, "candidate.object_format")
    for key in ("commit", "resources_tree", "tree"):
        _need(_is_hex(candidate[key], length), "candidate." + key)

    build_manager = document["build_manager"]
    _need(isinstance(build_manager, dict) and set(build_manager) == _TREE_KEYS, "build_manager")
    _need(build_manager["addon_id"] == BUILD_MANAGER_ID and build_manager["install_dir"] == BUILD_MANAGER_ID, "build_manager.addon_id")
    _need(isinstance(build_manager["addon_version"], str) and _VERSION_RE.fullmatch(build_manager["addon_version"]), "build_manager.addon_version")
    _validate_tree_files(build_manager["files"], _BM_FILE_KEYS, "build_manager.files")
    for entry in build_manager["files"]:
        _need(entry["git_mode"] in _ALLOWED_GIT_MODES and _is_hex(entry["git_blob"], length), "build_manager.files.git")
    _check_tree_totals(build_manager, "build_manager")

    driver = document["driver"]
    _need(isinstance(driver, dict) and set(driver) == _TREE_KEYS | {"adapter_version", "default_py_sha256", "frozen_install_sha256"}, "driver")
    _need(driver["addon_id"] == DRIVER_ID and driver["install_dir"] == DRIVER_ID, "driver.addon_id")
    for key in ("addon_version", "adapter_version"):
        _need(isinstance(driver[key], str) and _VERSION_RE.fullmatch(driver[key]), "driver." + key)
    _need(_is_hex(driver["default_py_sha256"]) and _is_hex(driver["frozen_install_sha256"]), "driver.hashes")
    _validate_tree_files(driver["files"], _DRIVER_FILE_KEYS, "driver.files")
    _need([entry["path"] for entry in driver["files"]] == sorted(DRIVER_FILES), "driver.files.set")
    for entry in driver["files"]:
        expected_source = DRIVER_SOURCE_PATHS.get(entry["path"])
        _need(
            entry["generated"] is (expected_source is None)
            and entry["source_git_path"] == expected_source
            and (entry["source_git_blob"] is None if expected_source is None else _is_hex(entry["source_git_blob"], length)),
            "driver.files.source",
        )
    _check_tree_totals(driver, "driver")
    return document


def _check_tree_totals(tree: Mapping[str, Any], name: str) -> None:
    files = tree["files"]
    _need(tree["file_count"] == len(files), name + ".file_count")
    _need(tree["total_bytes"] == sum(entry["size"] for entry in files), name + ".total_bytes")
    _need(
        tree["tree_sha256"] == tree_digest((entry["path"], entry["sha256"], entry["size"]) for entry in files),
        name + ".tree_sha256",
    )


def load_manifest(path: Any, services: "Services") -> Tuple[Dict[str, Any], str]:
    """(validated manifest, sha256 of the exact file bytes)."""
    checked = check_cli_path(path, services)
    try:
        raw = read_regular_file(checked, MAX_MANIFEST_BYTES)
    except FsProblem as exc:
        if exc.kind == "too_large":
            raise HelperError("manifest_too_large") from None
        raise HelperError(
            "argument_path_not_found" if exc.kind == "absent" else "manifest_unreadable"
        ) from None
    try:
        document = parse_json_strict(raw.data)
    except (ValueError, UnicodeDecodeError):
        raise HelperError("manifest_invalid", field="json") from None
    return validate_manifest(document), sha256_hex(raw.data)


# ---------------------------------------------------------------------------
# verify: installed trees against the stage manifest
# ---------------------------------------------------------------------------

def verify_tree_dir(directory: Path, tree: Mapping[str, Any], object_format: str) -> Dict[str, Any]:
    """Compare one directory with a manifest tree. Reports booleans, counts, names."""
    expected = {entry["path"]: entry for entry in tree["files"]}
    expected_dirs = {parent for path in expected for parent in _parents(path)}
    problems: List[str] = []
    missing: List[str] = []
    unexpected: List[str] = []
    unexpected_dirs: List[str] = []
    modified: List[str] = []
    symlinks: List[str] = []
    special: List[str] = []
    unreadable: List[str] = []
    blob_mismatch: List[str] = []
    found: Dict[str, Tuple[str, int]] = {}
    pycache_dirs = 0
    pyc_files = 0
    try:
        lstat_real_dir(directory)
        listing = walk_tree(directory)
    except FsProblem as exc:
        listing = []
        problems.append({
            "absent": "addon_dir_missing",
            "symlink": "addon_dir_is_symlink",
            "not_directory": "addon_dir_not_directory",
        }.get(exc.kind, "addon_dir_unreadable" if exc.kind == "unreadable" else "tree_too_large"))
    for entry in listing:
        parts = entry.rel.split("/")
        if entry.kind == "symlink":
            symlinks.append(entry.rel)
            continue
        if entry.kind == "other":
            special.append(entry.rel)
            continue
        if "__pycache__" in parts:
            index = parts.index("__pycache__")
            if index == len(parts) - 1 and entry.kind == "dir":
                pycache_dirs += 1
                continue
            if index == len(parts) - 2 and entry.kind == "file" and _PYC_NAME_RE.fullmatch(parts[-1]):
                pyc_files += 1
                continue
            unexpected.append(entry.rel)
            continue
        if entry.kind == "dir":
            if entry.rel in expected:
                modified.append(entry.rel)
            elif entry.rel not in expected_dirs:
                unexpected_dirs.append(entry.rel)
            continue
        try:
            content = read_regular_file(directory / entry.rel, MAX_BLOB_BYTES)
        except FsProblem:
            unreadable.append(entry.rel)
            continue
        digest = sha256_hex(content.data)
        found[entry.rel] = (digest, len(content.data))
        wanted = expected.get(entry.rel)
        if wanted is None:
            unexpected.append(entry.rel)
        elif digest != wanted["sha256"] or len(content.data) != wanted["size"]:
            modified.append(entry.rel)
        else:
            blob = wanted.get("git_blob", wanted.get("source_git_blob"))
            if blob is not None and git_object_id(b"blob", content.data, object_format) != blob:
                blob_mismatch.append(entry.rel)
    missing = [path for path in expected if path not in found and path not in modified and path not in unreadable]
    for name, items in (
        ("missing_files", missing), ("unexpected_files", unexpected),
        ("unexpected_directories", unexpected_dirs), ("modified_files", modified),
        ("symlinks_present", symlinks), ("special_files_present", special),
        ("unreadable_files", unreadable), ("git_blob_mismatch", blob_mismatch),
    ):
        if items:
            problems.append(name)
    shown: Dict[str, Any] = {}
    truncated = False
    for key, items in (
        ("missing", missing), ("unexpected", unexpected), ("unexpected_directories", unexpected_dirs),
        ("modified", modified), ("symlinks", symlinks), ("special", special),
        ("unreadable", unreadable), ("git_blob_mismatch", blob_mismatch),
    ):
        names, cut = capped(items)
        shown[key] = names
        shown[key + "_count"] = len(items)
        truncated = truncated or cut
    report: Dict[str, Any] = {
        "addon_id": tree["addon_id"],
        "expected_file_count": len(expected),
        "found_file_count": len(found),
        "ignored_pycache_dirs": pycache_dirs,
        "ignored_pyc_files": pyc_files,
        "lists_truncated": truncated,
        "ok": not problems,
        "problems": problems,
        "tree_sha256_actual": tree_digest((path, digest, size) for path, (digest, size) in found.items()),
        "tree_sha256_expected": tree["tree_sha256"],
    }
    report.update(shown)
    return report


def verify_git_binding(
    services: "Services", manifest: Mapping[str, Any], repo: Path
) -> Dict[str, Any]:
    """Prove the manifest's blob ids are exactly what the candidate commit holds."""
    problems: List[str] = []
    try:
        source = GitSource(repo, services.git_exe, services.git_runner)
        identity = source.resolve_commit(manifest["candidate"]["commit"])
        if identity.tree != manifest["candidate"]["tree"]:
            problems.append("tree_mismatch")
        if identity.object_format != manifest["candidate"]["object_format"]:
            problems.append("object_format_mismatch")
        if source.subtree_oid(identity, "resources") != manifest["candidate"]["resources_tree"]:
            problems.append("resources_tree_mismatch")
        product = {e.path: e for e in source.list_tree(identity, [*PRODUCT_ROOT_FILES, *PRODUCT_TREE_DIRS])}
        tool_paths = sorted({
            entry["source_git_path"] for entry in manifest["driver"]["files"]
            if entry["source_git_path"] and entry["source_git_path"].startswith(BUILDER_TREE_DIR + "/")
        })
        tools = {e.path: e for e in source.list_tree(identity, tool_paths)} if tool_paths else {}
    except HelperError as exc:
        return {"checked": True, "ok": False, "problems": [exc.code]}
    wanted = {entry["path"]: entry for entry in manifest["build_manager"]["files"]}
    if set(product) != set(wanted):
        problems.append("product_set_mismatch")
    if any(
        path not in product or product[path].oid != entry["git_blob"] or product[path].mode != entry["git_mode"]
        for path, entry in wanted.items()
    ):
        problems.append("product_blob_mismatch")
    for entry in manifest["driver"]["files"]:
        source_path = entry["source_git_path"]
        if source_path is None:
            continue
        found = product.get(source_path) or tools.get(source_path)
        if found is None or found.oid != entry["source_git_blob"]:
            problems.append("driver_source_blob_mismatch")
            break
    return {
        "candidate_tree": identity.tree,
        "checked": True,
        "ok": not problems,
        "problems": sorted(set(problems)),
    }


def verify_installed(
    services: "Services", manifest: Mapping[str, Any], *, git_repo: Optional[Path]
) -> Dict[str, Any]:
    """Read-only comparison of both installed trees with the manifest."""
    target = services.target
    object_format = manifest["candidate"]["object_format"]
    trees: Dict[str, Any] = {}
    for key in ("build_manager", "driver"):
        tree = manifest[key]
        directory = target.addon_dir(tree["install_dir"])
        try:
            target.require_chain(directory)
        except HelperError:
            trees[tree["addon_id"]] = {
                "addon_id": tree["addon_id"], "ok": False, "problems": ["addon_dir_path_symlink"],
            }
            continue
        trees[tree["addon_id"]] = verify_tree_dir(directory, tree, object_format)
    equals_manifest = all(report["ok"] for report in trees.values())
    binding: Dict[str, Any] = {"checked": False}
    if git_repo is not None:
        binding = verify_git_binding(services, manifest, git_repo)
    return {
        "git_binding": binding,
        "installed_equals_candidate": bool(equals_manifest and binding.get("ok") is True),
        "installed_equals_manifest": equals_manifest,
        "trees": trees,
    }


# ---------------------------------------------------------------------------
# stage: exact candidate -> portable add-ons directory, with rollback
# ---------------------------------------------------------------------------

def _make_dir(path: Path, mode: int = 0o755) -> None:
    os.mkdir(os.fspath(path), mode)
    os.chmod(os.fspath(path), mode)


def write_tree(root: Path, files: Sequence[Tuple[str, bytes, int]]) -> None:
    """Create root (which must not exist) holding exactly these files."""
    _make_dir(root)
    made: Set[str] = {""}
    for relative, data, mode in files:
        current = ""
        for part in relative.split("/")[:-1]:
            current = f"{current}/{part}" if current else part
            if current not in made:
                _make_dir(root / current)
                made.add(current)
        write_new_file(root / relative, data, mode)


def fingerprint_tree(root: Path) -> Dict[str, Any]:
    """Content fingerprint of a live tree: files by hash, symlinks by target."""
    rows: List[str] = []
    counts: Dict[str, Any] = {"bytes": 0, "directories": 0, "files": 0, "special": 0, "symlinks": 0}
    for entry in walk_tree(root):
        full = root / entry.rel
        if entry.kind == "file":
            content = read_regular_file(full, MAX_FILE_BYTES)
            fields = ("f", entry.rel, sha256_hex(content.data), str(len(content.data)))
            counts["files"] += 1
            counts["bytes"] += len(content.data)
        elif entry.kind == "symlink":
            link_text = os.readlink(full).encode("utf-8", "surrogateescape")
            fields = ("l", entry.rel, sha256_hex(link_text), "0")
            counts["symlinks"] += 1
        elif entry.kind == "dir":
            fields = ("d", entry.rel, "", "0")
            counts["directories"] += 1
        else:
            fields = ("o", entry.rel, "", "0")
            counts["special"] += 1
        rows.append("\0".join(fields))
    counts["digest"] = sha256_hex("\n".join(rows).encode("utf-8", "surrogateescape"))
    return counts


def copy_tree_exact(source: Path, destination: Path) -> None:
    """Byte-faithful copy that never follows symlinks (destination must not exist)."""
    listing = walk_tree(source)
    _make_dir(destination, 0o700)
    for entry in listing:
        origin = source / entry.rel
        target = destination / entry.rel
        if entry.kind == "dir":
            _make_dir(target, 0o700)
        elif entry.kind == "file":
            content = read_regular_file(origin, MAX_FILE_BYTES)
            write_new_file(target, content.data, stat.S_IMODE(content.st_mode) or 0o600)
            os.utime(os.fspath(target), ns=(content.st_mtime_ns, content.st_mtime_ns))
        elif entry.kind == "symlink":
            os.symlink(os.readlink(origin), os.fspath(target))
        # Special files cannot be copied; fingerprint_tree counts them so the
        # backup comparison fails closed instead of silently dropping them.


def _live_state(path: Path) -> str:
    """"absent" or "dir"; anything else (symlink, file) is refused."""
    try:
        lstat_real_dir(path)
    except FsProblem as exc:
        if exc.kind == "absent":
            return "absent"
        raise HelperError(
            "bundle_path_symlink" if exc.kind == "symlink" else "layout_missing"
        ) from None
    return "dir"


def _exists(path: Path) -> bool:
    try:
        os.lstat(os.fspath(path))
    except FileNotFoundError:
        return False
    return True


def _same_device(first: Path, second: Path) -> bool:
    """Renames between the two are atomic only on one filesystem."""
    try:
        return os.lstat(os.fspath(first)).st_dev == os.lstat(os.fspath(second)).st_dev
    except OSError:
        return False


def _has_entries(path: Path) -> bool:
    with os.scandir(os.fspath(path)) as iterator:
        return any(True for _ in iterator)


def _require_owned(target: TestAppTarget, owner: Tuple[Any, ...], *, area: bool = True) -> None:
    """The held profile root, this invocation's stage area and (when this invocation created it) the
    add-ons directory are all still the objects bound here."""
    (fd, root_id), area_id = owner[0], owner[1]
    addons_id = owner[2] if len(owner) > 2 else None
    _require_attached(target, fd, root_id)
    if area:
        try:
            info = lstat_real_dir(target.stage_area)
        except (FsProblem, OSError):
            raise HelperError("profile_identity_changed") from None
        if (info.st_dev, info.st_ino) != area_id:
            raise HelperError("profile_identity_changed")
    if addons_id is not None:
        try:
            addons = lstat_real_dir(target.addons_dir)
        except (FsProblem, OSError):
            raise HelperError("profile_identity_changed") from None
        if (addons.st_dev, addons.st_ino) != addons_id:
            raise HelperError("profile_identity_changed")


def _remove_stage_area(target: TestAppTarget, *, discard_old: bool,
                       journal: Optional["StageJournal"] = None,
                       owner: Optional[Tuple[Any, Tuple[int, int]]] = None,
                       require_owner: bool = False) -> bool:
    """Remove the helper-owned staging area only while its full path is safe.

    Unless discard_old is set (only after every replaced tree has a verified
    evidence copy), an area whose old/ directory still holds anything is kept.
    Validate the complete bundle-to-area chain before cleanup: lstat of only
    the final node does not detect an ancestor symlink and rmtree would then
    follow it to a relocated stage area.
    """
    area = target.stage_area
    if require_owner and owner is None:
        return False                  # no proven ownership: never clean by pathname
    try:
        if owner is not None:
            _require_owned(target, owner)
        if journal is not None:
            journal.check()
        target.require_chain(area)
        lstat_real_dir(area)
        if not discard_old and _exists(area / "old"):
            lstat_real_dir(area / "old")
            if _has_entries(area / "old"):
                return False
        # Recheck immediately before the destructive traversal in case the
        # chain changed while the retained-old check was running.
        if journal is not None:
            journal.check()
        if owner is not None:
            _require_owned(target, owner)
        target.require_chain(area)
        lstat_real_dir(area)
        shutil.rmtree(area)
    except (FsProblem, HelperError, OSError):
        return False
    return True


class StageJournal(list):
    """Rename intent plus directory identities fixed before the first mutation."""

    def __init__(self, target: TestAppTarget, area: Path,
                 expect: Optional[Mapping[Path, Tuple[int, int]]] = None) -> None:
        super().__init__()
        paths = set()
        for leaf in (target.addons_dir, area / "new", area / "old", area / "failed"):
            target.require_chain(leaf)
            paths.update((leaf, *leaf.parents))
        self.identities = []
        for path in sorted(paths, key=lambda path: (len(path.parts), str(path))):
            info = lstat_real_dir(path)
            # Authority comes from what this invocation bound, never from what is observed now.
            if expect and path in expect and expect[path] != (info.st_dev, info.st_ino):
                raise HelperError("profile_identity_changed")
            self.identities.append((path, (info.st_dev, info.st_ino)))

    def check(self) -> None:
        # Check shallowest first. Never inspect a descendant through a changed
        # ancestor, even when the replacement is another ordinary directory.
        try:
            for path, identity in self.identities:
                info = lstat_real_dir(path)
                if (info.st_dev, info.st_ino) != identity:
                    raise FsProblem("identity_changed")
        except (FsProblem, OSError):
            raise HelperError("rollback_ancestor_unsafe") from None

    def sync_parents(self, source: Path, destination: Path) -> None:
        for parent in (source.parent, destination.parent):
            self.check()
            fsync_directory_strict(parent)


def _swap_in(target: TestAppTarget, area: Path, addon_ids: Sequence[str],
             done: Optional[StageJournal] = None) -> StageJournal:
    """Record intent before each rename; publish both parent entries afterwards.

    When supplied a journal the caller owns rollback through the commit point.
    Direct callers get the same bounded rollback on failure inside the swap.
    """
    target.require_chain(target.addons_dir)
    target.require_chain(area)
    own_journal = done is None
    if done is None:
        done = StageJournal(target, area)
    try:
        for addon_id in addon_ids:
            done.check()
            live = target.addon_dir(addon_id)
            if _live_state(live) == "dir":
                old = area / "old" / addon_id
                done.append(("old", addon_id))
                done.check()
                os.rename(os.fspath(live), os.fspath(old))
                done.sync_parents(live, old)
            new = area / "new" / addon_id
            done.append(("new", addon_id))
            done.check()
            os.rename(os.fspath(new), os.fspath(live))
            done.sync_parents(new, live)
    except BaseException:
        if own_journal:
            _rollback(target, area, done)
        raise
    return done


def _rollback(target: TestAppTarget, area: Path, done: StageJournal) -> None:
    """Undo intent newest-first, stopping at the first unsafe/failed operation."""
    done.check()
    for action, addon_id in reversed(done):
        done.check()
        live = target.addon_dir(addon_id)
        if action == "new":
            if _exists(area / "new" / addon_id):
                continue  # the new tree never left staging
            source, destination = live, area / "failed" / addon_id
        else:
            source, destination = area / "old" / addon_id, live
            if not _exists(source):
                continue  # the live tree never moved aside
        done.check()
        try:
            os.rename(os.fspath(source), os.fspath(destination))
            done.sync_parents(source, destination)
        except BaseException as exc:
            if isinstance(exc, HelperError) and exc.code == "rollback_ancestor_unsafe":
                raise
            raise HelperError("rollback_failed", failed_steps=1) from None


def _bind_profile(target: "TestAppTarget") -> Tuple[int, Tuple[int, int]]:
    """Hold the authorized profile root open (no-follow) and return its identity."""
    try:
        fd = os.open(os.fspath(target.portable_data), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise HelperError("layout_missing") from None
    st = os.fstat(fd)
    return fd, (st.st_dev, st.st_ino)


def _require_attached(target: "TestAppTarget", fd: int, identity: Tuple[int, int]) -> None:
    """The held root is still the directory attached at the authorized pathname."""
    try:
        held = os.fstat(fd)
        path = os.lstat(os.fspath(target.portable_data))
    except OSError:
        raise HelperError("profile_identity_changed") from None
    if (not stat.S_ISDIR(path.st_mode) or (held.st_dev, held.st_ino) != identity
            or (path.st_dev, path.st_ino) != identity or held.st_nlink == 0):
        raise HelperError("profile_identity_changed")


def run_stage(
    services: "Services",
    *,
    candidate_id: str,
    config: Mapping[str, Any],
    repo: Path,
    evidence_dir: Optional[Path],
    dry_run: bool,
    create_addons_dir: bool = False,
) -> Dict[str, Any]:
    target = services.target
    repo = check_cli_path(repo, services)
    if evidence_dir is not None:
        evidence_dir = check_cli_path(evidence_dir, services)
    adapter_values = config.get("adapter")
    if adapter_values is None:
        raise HelperError("config_missing_section", section="adapter")
    adapter_values = _validate_adapter_values(adapter_values, services)
    if create_addons_dir:
        # Create-only contract: any existing entry (empty directory, populated directory, file,
        # symlink) refuses; it never falls back to the replacement path.
        try:
            os.lstat(os.fspath(target.addons_dir))
        except FileNotFoundError:
            pass
        except OSError:
            raise HelperError("addons_dir_exists") from None
        else:
            raise HelperError("addons_dir_exists")
    identity_before = identify(services, require="not_running")
    # A freshly bootstrapped profile has no add-ons directory yet. Only an explicit opt-in lets this
    # stage create that one empty directory (exclusively, never an existing or symlinked one).
    if not identity_before.bundle.portable_data_present or not (
            identity_before.bundle.addons_dir_present or create_addons_dir):
        raise HelperError("layout_missing")
    creating_addons = create_addons_dir
    bound_fd, bound_id = _bind_profile(target)
    try:
        return _run_stage_bound(services, target, repo, evidence_dir, dry_run, adapter_values,
                                identity_before, candidate_id, creating_addons, bound_fd, bound_id)
    finally:
        os.close(bound_fd)


def _run_stage_bound(services, target, repo, evidence_dir, dry_run, adapter_values,
                     identity_before, candidate_id, creating_addons, bound_fd, bound_id):
    source = GitSource(repo, services.git_exe, services.git_runner)
    candidate = load_candidate(source, candidate_id)
    fingerprint = config_fingerprint(adapter_values)
    # Explicit placement: never let tempfile consult inherited TMPDIR.
    workspace_root = check_cli_path(services.tmp_root or Path("/private/tmp"), services)
    try:
        lstat_real_dir(workspace_root)
    except FsProblem:
        raise HelperError("argument_path_invalid") from None
    workspace = Path(tempfile.mkdtemp(prefix="bm-test-app-", dir=workspace_root))
    try:
        driver = build_driver(candidate, adapter_values, workspace, services.python_exe, services.build_runner)
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    _require_attached(target, bound_fd, bound_id)       # the root must survive candidate/driver construction
    created = iso_utc(services.clock.utcnow())
    manifest = build_manifest(candidate, driver, fingerprint, created)
    manifest_data = manifest_bytes(manifest)
    manifest_sha = sha256_hex(manifest_data)
    addon_ids = (BUILD_MANAGER_ID, DRIVER_ID)
    payload: Dict[str, Any] = {
        "candidate": manifest["candidate"],
        "command": "stage",
        "dry_run": dry_run,
        "identity_before": identity_before.report(),
        "manifest": manifest,
        "manifest_sha256": manifest_sha,
        "ok": True,
    }
    if dry_run:
        payload["would_create_addons_dir"] = creating_addons
        payload["would_replace"] = {
            addon_id: _live_state(target.addon_dir(addon_id)) == "dir" for addon_id in addon_ids
        }
        return payload
    if evidence_dir is None:
        raise HelperError("evidence_dir_invalid")
    try:
        lstat_real_dir(evidence_dir)
    except FsProblem:
        raise HelperError("evidence_dir_invalid") from None
    if services.secrets.leaks(os.fspath(evidence_dir)):
        # Output naming this directory would be blocked by the leak guard.
        raise HelperError("evidence_dir_invalid", reason="overlaps_config_value")
    stamp = created.replace("-", "").replace(":", "")
    run_dir = evidence_dir / f"stage-{stamp}-{candidate.identity.commit[:12]}"
    try:
        os.mkdir(os.fspath(run_dir), 0o700)
    except FileExistsError:
        raise HelperError("evidence_exists") from None
    except OSError:
        raise HelperError("evidence_dir_invalid") from None
    manifest_path = run_dir / "stage_manifest.json"
    write_new_file_atomic(manifest_path, manifest_data, 0o600)
    new_files = {
        BUILD_MANAGER_ID: [
            (item.path, item.data, 0o755 if item.mode == "100755" else 0o644)
            for item in sorted(candidate.product, key=lambda item: item.path)
        ],
        DRIVER_ID: [(name, data, 0o644) for name, data in driver.files],
    }
    try:
        outcome = _apply_stage(services, manifest, new_files, run_dir, addon_ids,
                               create_addons=creating_addons, bound=(bound_fd, bound_id))
    except BaseException as exc:
        _record_stage_failure(run_dir, payload, exc)
        raise
    payload.update({
        "evidence": {
            "manifest_path": os.fspath(manifest_path),
            "result_path": os.fspath(run_dir / "stage_result.json"),
            "run_dir": os.fspath(run_dir),
        },
        "installed_dirs": list(addon_ids),
    })
    payload.update(outcome)
    write_new_file_atomic(run_dir / "stage_result.json", canonical_json(payload).encode("ascii"), 0o600)
    return payload


def _record_stage_failure(run_dir: Path, payload: Mapping[str, Any], error: BaseException) -> None:
    """Best-effort evidence that a stage did not complete (never raises)."""
    if isinstance(error, HelperError):
        code, detail = error.code, error.detail
    else:
        code = "interrupted" if isinstance(error, KeyboardInterrupt) else "unexpected_error"
        detail = {}
    record = {
        "candidate": payload["candidate"],
        "command": "stage",
        "error": {"code": code, "detail": detail},
        "manifest_sha256": payload["manifest_sha256"],
        "ok": False,
        "schema": OUTPUT_SCHEMA,
    }
    try:
        write_new_file_atomic(run_dir / "stage_result.json", canonical_json(record).encode("ascii"), 0o600)
    except Exception:
        pass


def _require_empty_addons(target: TestAppTarget, owner: Tuple[Any, ...]) -> None:
    """Create-only destination check: the directory this invocation created is still bound and EMPTY.

    Reads only the held-root-relative descriptor's entry list; never opens, fingerprints or copies any
    entry, so unexpected foreign content is refused without being read.
    """
    (root_fd, _), addons_id = owner[0], owner[2]
    try:
        fd = os.open(target.addons_dir.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
    except OSError:
        raise HelperError("profile_identity_changed") from None
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != addons_id:
            raise HelperError("profile_identity_changed")
        if os.listdir(fd):
            raise HelperError("addons_dir_not_empty")
    finally:
        os.close(fd)


def _backup_live_trees(
    target: TestAppTarget, run_dir: Path, addon_ids: Sequence[str], *, create_only: bool = False
) -> Dict[str, Any]:
    """Copy every live tree that will be replaced into the evidence directory.

    ``create_only`` (the destination was created empty by this invocation and verified empty by the
    caller) reports both add-ons as previously absent and reads nothing from the add-ons directory.
    """
    replaced: Dict[str, Any] = {}
    try:
        for addon_id in addon_ids:
            live = target.addon_dir(addon_id)
            if create_only or _live_state(live) == "absent":
                replaced[addon_id] = {"backed_up": False, "existed": False}
                continue
            before = fingerprint_tree(live)
            backup = run_dir / "replaced" / addon_id
            os.makedirs(os.fspath(backup.parent), mode=0o700, exist_ok=True)
            copy_tree_exact(live, backup)
            after = fingerprint_tree(backup)
            if after != before:
                raise HelperError("stage_backup_failed", addon_id=addon_id)
            replaced[addon_id] = {
                "backed_up": True,
                "backup_dir": os.fspath(backup),
                "backup_file_count": after["files"],
                "backup_tree_digest": after["digest"],
                "existed": True,
            }
    except (OSError, FsProblem):
        raise HelperError("stage_backup_failed") from None
    # Copied bytes have already been fsynced; publish every backup entry and
    # the run hierarchy before allowing a live rename.
    for info in replaced.values():
        if info["backed_up"]:
            _sync_tree_directories(Path(info["backup_dir"]))
    if any(info["backed_up"] for info in replaced.values()):
        fsync_directory_strict(run_dir / "replaced")
    fsync_directory_strict(run_dir)
    fsync_directory_strict(run_dir.parent)
    return replaced


def _recheck_backups(replaced: Mapping[str, Any]) -> None:
    for addon_id, info in replaced.items():
        if not info["backed_up"]:
            continue
        try:
            current = fingerprint_tree(Path(info["backup_dir"]))["digest"]
        except (OSError, FsProblem):
            current = None
        if current != info["backup_tree_digest"]:
            raise HelperError("stage_backup_failed", addon_id=addon_id)


def _check_moved_old(target: TestAppTarget, replaced: Mapping[str, Any],
                     addon_ids: Sequence[str]) -> None:
    """No moved-aside live bytes may be discarded without matching evidence."""
    for addon_id in addon_ids:
        old = target.stage_area / "old" / addon_id
        info = replaced[addon_id]
        try:
            present = _live_state(old) == "dir"
            if present != info["existed"]:
                raise HelperError("stage_backup_failed", addon_id=addon_id)
            if present and fingerprint_tree(old)["digest"] != info["backup_tree_digest"]:
                raise HelperError("stage_backup_failed", addon_id=addon_id)
        except (FsProblem, OSError):
            raise HelperError("stage_backup_failed", addon_id=addon_id) from None


def _apply_stage(
    services: "Services",
    manifest: Mapping[str, Any],
    new_files: Mapping[str, Sequence[Tuple[str, bytes, int]]],
    run_dir: Path,
    addon_ids: Sequence[str],
    create_addons: bool = False,
    bound: Optional[Tuple[int, Tuple[int, int]]] = None,
) -> Dict[str, Any]:
    """Mutate the portable add-ons directory; roll back on any failure.

    ``bound`` is the held profile-root descriptor and its identity from before candidate
    construction. The root must still be attached at the authorized path before each of the
    first mutation, the stage-area lock and the swap; a substituted root is refused.
    """
    target = services.target
    area = target.stage_area
    target.require_chain(target.portable_data)
    if bound is not None:
        _require_attached(target, *bound)
    addons_id = None
    if create_addons:
        try:   # exclusive, relative to the verified held root: refuses anything existing
            os.mkdir(target.addons_dir.name, 0o755, dir_fd=bound[0] if bound else None)
            if bound is not None:
                made_addons = os.stat(target.addons_dir.name, dir_fd=bound[0], follow_symlinks=False)
                addons_id = (made_addons.st_dev, made_addons.st_ino)   # the directory THIS invocation created
        except OSError:
            raise HelperError("addons_dir_exists") from None
        fsync_directory_strict(target.portable_data)
        if bound is not None:
            _require_attached(target, *bound)
    target.require_chain(target.addons_dir)
    owner = None
    try:
        if bound is not None:
            os.mkdir(area.name, 0o700, dir_fd=bound[0])    # exclusive: doubles as the stage lock
            made = os.stat(area.name, dir_fd=bound[0], follow_symlinks=False)
            owner = (bound, (made.st_dev, made.st_ino), addons_id)   # areas/dirs THIS invocation created
        else:
            os.mkdir(os.fspath(area), 0o700)
    except FileExistsError:
        raise HelperError("stage_area_exists") from None
    except OSError:
        raise HelperError("stage_area_invalid") from None
    if bound is not None:
        _require_owned(target, owner)    # failure here retains the stage lock as uncertain state
    done = None
    committed = False
    try:
        if not _same_device(area, target.addons_dir):
            raise HelperError("stage_area_invalid", reason="cross_device")
        for name in ("new", "old", "failed"):
            _make_dir(area / name, 0o700)
        try:
            for addon_id in addon_ids:
                write_tree(area / "new" / addon_id, new_files[addon_id])
        except OSError:
            raise HelperError("stage_write_failed") from None
        object_format = manifest["candidate"]["object_format"]
        for key in ("build_manager", "driver"):
            tree = manifest[key]
            if not verify_tree_dir(area / "new" / tree["addon_id"], tree, object_format)["ok"]:
                raise HelperError("stage_new_tree_mismatch", addon_id=tree["addon_id"])
        if owner is not None:
            _require_owned(target, owner)          # before any backup touches the add-ons directory
        create_only = owner is not None and owner[2] is not None
        if create_only:
            _require_empty_addons(target, owner)   # never read or back up foreign content
        # A verified evidence copy of everything replaced exists before any rename.
        replaced = _backup_live_trees(target, run_dir, addon_ids, create_only=create_only)
        _sync_tree_directories(area)
        fsync_directory_strict(target.portable_data)
        identify(services, require="not_running")  # nothing may have launched meanwhile
        if owner is not None:
            _require_owned(target, owner)
        done = StageJournal(target, area, None if owner is None else
                            {target.portable_data: bound[1], area: owner[1],
                             **({target.addons_dir: owner[2]} if owner[2] is not None else {})})
        if owner is not None:
            _require_owned(target, owner)          # before the first publication rename
        if create_only:
            _require_empty_addons(target, owner)
        _swap_in(target, area, addon_ids, done)
        done.check()
        if owner is not None:
            _require_owned(target, owner)
        verification = verify_installed(services, manifest, git_repo=None)
        if not verification["installed_equals_manifest"]:
            raise HelperError("stage_post_verify_failed")
        _recheck_backups(replaced)
        _check_moved_old(target, replaced, addon_ids)
        done.check()
        # Final durable-success boundary: every rename has synced both parents,
        # evidence is durable and all verification is complete. No subsequent
        # failure requires rollback; stage cleanup is conservative best effort.
        fsync_directory_strict(target.addons_dir)
        fsync_directory_strict(area / "old")
        done.check()
        if owner is not None:
            _require_owned(target, owner)          # never report success for a substituted tree
        committed = True
    except BaseException as exc:
        owned = True
        if owner is not None:
            try:
                _require_owned(target, owner)
            except HelperError:
                owned = False                       # identity lost: retain everything, touch nothing
        if done and not committed and owned:
            try:
                _rollback(target, area, done)
            except BaseException:
                # Never clean a substituted chain or a partially recovered area.
                raise
        retain = (not owned) or (bool(done) and isinstance(exc, HelperError) and exc.code in {
            "stage_backup_failed", "rollback_ancestor_unsafe", "rollback_failed"
        })
        if not retain:
            _remove_stage_area(target, discard_old=False, journal=done, owner=owner,
                               require_owner=bound is not None)
        if isinstance(exc, OSError) and done is not None:
            raise HelperError("stage_swap_failed") from None
        raise
    removed = _remove_stage_area(target, discard_old=True, journal=done, owner=owner,
                                 require_owner=bound is not None)
    if owner is not None:
        # Final success-return boundary: a lost root, area or add-ons identity (including during the
        # post-commit cleanup itself) is never a success. Publication may already be durable in the
        # originally held tree; nothing is rolled back or cleaned against whatever is attached now.
        try:
            _require_owned(target, owner, area=False)   # the area is legitimately gone after cleanup
        except HelperError:
            raise HelperError("stage_outcome_uncertain", durable_commit=True,
                              publication_in_active_path="unverified") from None
    return {
        "post_stage_verify": verification,
        "replaced": replaced,
        "stage_area_removed": removed,
        "durable_commit": committed,
    }


# ---------------------------------------------------------------------------
# Adapter result: allowlisted projection and freshness
# ---------------------------------------------------------------------------

def _opt(validator: Callable[[Any], Any]) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        return None if value is None else validator(value)
    return check


def _opt_empty_is_absent(validator: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Like _opt, but the adapter's "" also means absent and is projected as None.

    The adapter writes an absent optional string of a resolution record as "".
    Only those two fields use this; _opt and every other validator still reject "".
    """
    def check(value: Any) -> Any:
        return None if value is None or (isinstance(value, str) and not value) else validator(value)
    return check


def _v_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError("bool")


def _v_enum(allowed: Iterable[str]) -> Callable[[Any], str]:
    options = frozenset(allowed)

    def check(value: Any) -> str:
        if isinstance(value, str) and value in options:
            return value
        raise ValueError("enum")
    return check


def _v_int(low: int, high: int) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
            return value
        raise ValueError("int")
    return check


def _v_match(pattern: "re.Pattern[str]") -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if isinstance(value, str) and pattern.fullmatch(value):
            return value
        raise ValueError("pattern")
    return check


def _v_list(item: Callable[[Any], Any], limit: int) -> Callable[[Any], List[Any]]:
    def check(value: Any) -> List[Any]:
        if not isinstance(value, list) or len(value) > limit:
            raise ValueError("list")
        return [item(element) for element in value]
    return check


def _lenient_enum(allowed: Iterable[str]) -> Callable[[Any], Optional[str]]:
    """Like the adapter itself: a code outside the public allowlist becomes null."""
    options = frozenset(allowed)

    def check(value: Any) -> Optional[str]:
        return value if isinstance(value, str) and value in options else None
    return check


def _v_record(spec: Mapping[str, Callable[[Any], Any]]) -> Callable[[Any], Dict[str, Any]]:
    """Closed record: unknown keys are dropped; one invalid value withholds it all."""
    def check(value: Any) -> Dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("record")
        return {key: validator(value[key]) for key, validator in spec.items() if key in value}
    return check


def _v_installed(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict) or len(value) > 500:
        raise ValueError("installed")
    entry = _opt(_v_record({
        "broken": _opt(_v_bool), "enabled": _opt(_v_bool), "version": _opt(_v_match(_VERSION_RE)),
    }))
    result: Dict[str, Any] = {}
    for key in sorted(value):
        if not isinstance(key, str) or not _ADDON_ID_RE.fullmatch(key):
            raise ValueError("installed key")
        result[key] = entry(value[key])
    return result


_TOKEN_RE = re.compile(r"[a-z][a-z_]{0,31}")
_FINGERPRINT_RE = re.compile(r"(sha256:)?[0-9a-f]{64}")
_PHASES = _adapter.STATUS_FROZEN_PHASES
_LIFECYCLES = _adapter.STATUS_LIFECYCLE_STAGES
_FROZEN_CODES = _adapter.STATUS_FROZEN_CODES | frozenset({""})
_RESTART_CODES = _adapter.STATUS_RESTART_CODES
_POLICY_NAMES = _adapter.STATUS_UPDATE_POLICIES
_ADDON_ID_V = _v_match(_ADDON_ID_RE)

_INSTALL_TRANSACTION = _opt(_v_record({
    "activation_hold_ids": _v_list(_ADDON_ID_V, 64),
    "activation_hold_released": _opt(_v_bool),
    "lifecycle_restart_count": _opt(_v_int(0, 3)),
    "lifecycle_stage": _opt(_v_enum(_LIFECYCLES)),
    "original_update_policy": _opt(_v_int(0, 2)),
    "phase": _opt(_v_enum(_PHASES)),
    "private_overlay_required": _opt(_v_bool),
    "resolution_records": _v_list(_v_record({
        "addon_id": _ADDON_ID_V,
        "desired_enabled": _opt(_v_bool),
        "repository_id": _opt_empty_is_absent(_ADDON_ID_V),
        "resolution": _opt(_v_match(_TOKEN_RE)),
        "resolved_version": _opt_empty_is_absent(_v_match(_VERSION_RE)),
        "state": _opt(_v_match(_TOKEN_RE)),
    }), 500),
    "status_code": _lenient_enum(_FROZEN_CODES),
    "updater_guard_required": _opt(_v_bool),
}))
_RETRY_TRANSACTION = _opt(_v_record({
    "activation_hold_ids": _v_list(_ADDON_ID_V, 1),
    "activation_hold_released": _opt(_v_bool),
    "lifecycle_restart_count": _opt(_v_int(0, 3)),
    "lifecycle_stage": _opt(_v_enum(_LIFECYCLES | {"unknown"})),
    "phase": _opt(_v_enum(_PHASES | {"unknown"})),
    "updater_guard_required": _opt(_v_bool),
}))
_STATUS_RECORD = _v_record({
    "activation_hold_count": _opt(_v_int(0, 10000)),
    "activation_hold_released": _opt(_v_bool),
    "adapter_version": _opt(_v_match(_VERSION_RE)),
    "frozen_lifecycle_restart_count": _opt(_v_int(0, 10000)),
    "frozen_lifecycle_stage": _opt(_v_enum(_LIFECYCLES)),
    "frozen_lock_file_present": _opt(_v_bool),
    "frozen_phase": _opt(_v_enum(_PHASES)),
    "frozen_status_code": _lenient_enum(_FROZEN_CODES),
    "frozen_transaction_state": _opt(_v_enum(("absent", "present", "unreadable", "invalid"))),
    "original_update_policy": _opt(_v_enum(_POLICY_NAMES)),
    "private_overlay_required": _opt(_v_bool),
    "redlight_hold_present": _opt(_v_bool),
    "resolution_record_count": _opt(_v_int(0, 10000)),
    "restart_attempt_count": _opt(_v_int(0, 10000)),
    "restart_lock_file_present": _opt(_v_bool),
    "restart_phase": _opt(_v_enum(_adapter.STATUS_RESTART_PHASES)),
    "restart_status_code": _lenient_enum(_RESTART_CODES),
    "restart_transaction_linked": _opt(_v_bool),
    "restart_transaction_state": _opt(_v_enum(("absent", "present", "unreadable", "invalid"))),
    "updater_guard_required": _opt(_v_bool),
})
_OUTCOME = _v_enum(("complete", "failed", "needs_attention", "awaiting_restart", "unknown"))

_COMMON_FIELDS: Dict[str, Callable[[Any], Any]] = {
    "adapter_stage": _v_enum(_adapter.ADAPTER_STAGES),
    "error_type": _v_enum(_adapter.SAFE_ERROR_TYPES | {"not_started"}),
    "expected_sha256": _v_match(_HEX64),
    "failing_callable": _v_enum(_adapter.ADAPTER_CALLABLES),
    "failure_category": _v_enum(_adapter.FAILURE_CATEGORIES),
    "frozen_install_source": _v_record({
        "replaced": _opt(_v_bool),
        "sha256_after": _opt(_v_match(_HEX64)),
        "sha256_before": _opt(_v_match(_HEX64)),
    }),
    "observed_sha256": _v_match(_HEX64),
    "retained_inputs": _v_record({
        "artifact_entry_count": _opt(_v_int(0, 10 ** 7)),
        "artifact_store_present": _opt(_v_bool),
        "artifact_store_readable": _opt(_v_bool),
        "manifest_present": _opt(_v_bool),
        "manifest_readable": _opt(_v_bool),
    }),
}
_MODE_FIELDS: Dict[str, Dict[str, Callable[[Any], Any]]] = {
    "install": {
        "code": _lenient_enum(_FROZEN_CODES | _RESTART_CODES),
        "frozen_manifest_fingerprint": _v_match(_FINGERPRINT_RE),
        "installation_order": _v_list(_ADDON_ID_V, 500),
        "installed": _v_installed,
        "outcome": _v_match(_TOKEN_RE),
        "overlay_imported": _v_bool,
        "transaction": _INSTALL_TRANSACTION,
        "updater_policy": _opt(_v_int(0, 2)),
    },
    "recover": {
        "af3_installed": _v_bool,
        "frozen_addons_retained": _v_bool,
        "original_update_policy": _v_int(0, 2),
        "restart_transaction_present": _v_bool,
        "transaction_cleared": _v_bool,
        "update_policy_after": _v_int(0, 2),
        "updater_policy_restored": _v_bool,
    },
    "retry": {
        "outcome": _OUTCOME,
        "retry_invoked": _v_bool,
        "transaction": _RETRY_TRANSACTION,
    },
    "status": {"status": _STATUS_RECORD,
               "recovery_identity": _adapter.project_recovery_identity},
    "platform_check": {"platform_check": _adapter.project_platform_check},
    "auto_keep": {"platform_check": _adapter.project_platform_check, "auto_keep": _adapter.project_auto_keep},
    "af3_fixture": {"platform_check": _adapter.project_platform_check, "af3_fixture": _adapter.project_af3_fixture},
    "af3_fixture_verify": {"platform_check": _adapter.project_platform_check, "af3_fixture": _adapter.project_af3_fixture},
    "xbmc_metadata_observe": {"xbmc_metadata_observation": _adapter.project_xbmc_metadata_observation},
}


def project_adapter_result(mode: str, raw: Any) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Reduce an adapter result file to its allowlisted, validated fields.

    Unknown keys and invalid values are withheld (counted, never echoed).
    """
    if not isinstance(raw, dict):
        raise HelperError("result_malformed", reason="root")
    ok = raw.get("ok")
    if not isinstance(ok, bool):
        raise HelperError("result_malformed", reason="ok")
    observed = raw.get("adapter_mode")
    if observed != mode:
        shown = observed if isinstance(observed, str) and observed in (*ADAPTER_MODES, "unselected") else "invalid"
        raise HelperError("adapter_mode_mismatch", expected_mode=mode, observed_mode=shown)
    spec = {**_COMMON_FIELDS, **_MODE_FIELDS[mode]}
    projected: Dict[str, Any] = {"adapter_mode": mode, "ok": ok}
    invalid: List[str] = []
    for key in sorted(spec):
        if key not in raw:
            continue
        try:
            projected[key] = spec[key](raw[key])
        except ValueError:
            invalid.append(key)
    unknown = sorted(key for key in raw if key not in spec and key not in ("ok", "adapter_mode"))
    withheld = {
        "invalid_known_keys": invalid,
        "unknown_key_count": len(unknown),
        "unknown_key_names": [key for key in unknown if re.fullmatch(r"[a-z][a-z0-9_]{0,39}", str(key))][:20],
    }
    if mode == "platform_check":
        withheld["unknown_key_names"] = []
        diagnostic = projected.get("platform_check")
        if ("platform_check" in invalid or
                (diagnostic is None and ok) or
                (diagnostic is not None and ok != (diagnostic["overall"] == "requirements_verified"))):
            raise HelperError("result_malformed", reason="platform_check")
    if mode in ("af3_fixture", "af3_fixture_verify") and ok:
        fixture = projected.get("af3_fixture")
        expected_status = "verified" if mode == "af3_fixture_verify" else "complete"
        if (fixture is None or fixture["status"] != expected_status or invalid or
                projected.get("platform_check", {}).get("overall") != "requirements_verified"):
            raise HelperError("result_malformed", reason="af3_fixture")
    if mode == "auto_keep":
        result = projected.get("auto_keep")
        if ok and (result is None or invalid
                or result["status"] != "activated" or not result["scoped_preservation"]
                or result["final_setting"] != "skin.arctic.fuse.3"
                or result["reported_active"] != "skin.arctic.fuse.3"
                or projected.get("platform_check", {}).get("overall") != "requirements_verified"):
            raise HelperError("result_malformed", reason="auto_keep")
        if "auto_keep" in invalid:
            raise HelperError("result_malformed", reason="auto_keep")
    if mode == _adapter.XBMC_METADATA_MODE:
        observation = projected.get("xbmc_metadata_observation")
        observed = observation is not None and observation["status"] == "observed"
        if "xbmc_metadata_observation" in invalid or ok != observed:
            raise HelperError("result_malformed", reason="xbmc_metadata_observation")
    return projected, withheld


_PAST_SLACK_NS = 1_000_000_000
_FUTURE_SLACK_NS = 5_000_000_000


@dataclass(frozen=True)
class ResultObservation:
    state: str  # "absent" | "unreadable" | "ok"
    read: Optional[FileRead] = None
    sha256: Optional[str] = None

    def identity(self) -> Optional[Tuple[int, int, int, int, str]]:
        if self.read is None or self.sha256 is None:
            return None
        return (self.read.st_dev, self.read.st_ino, self.read.st_size, self.read.st_mtime_ns, self.sha256)


def observe_result(target: TestAppTarget) -> ResultObservation:
    """Hardened, read-only look at the adapter result file."""
    try:
        target.require_chain(target.result_path.parent)
    except HelperError:
        raise HelperError("result_path_unsafe") from None
    try:
        read = read_regular_file(target.result_path, MAX_RESULT_BYTES)
    except FsProblem as exc:
        if exc.kind == "absent":
            return ResultObservation("absent")
        if exc.kind == "not_regular":
            raise HelperError("result_path_unsafe") from None
        if exc.kind == "too_large":
            raise HelperError("result_malformed", reason="size") from None
        return ResultObservation("unreadable")
    return ResultObservation("ok", read, sha256_hex(read.data))


def judge_freshness(
    observation: ResultObservation,
    before: Optional[Tuple[int, int, int, int, str]],
    invoked_ns: int,
    now_ns: int,
) -> str:
    """"fresh" only for a file written by this invocation; fail closed otherwise."""
    if observation.state == "absent":
        return "absent"
    if observation.state != "ok" or observation.read is None:
        return "unreadable"
    if observation.read.st_mtime_ns > now_ns + _FUTURE_SLACK_NS:
        return "future"
    if before is not None and _same_file_and_content(observation, before):
        return "stale"  # same inode and same bytes: at most touched, never rewritten
    if observation.read.st_mtime_ns < invoked_ns - _PAST_SLACK_NS:
        return "stale"
    return "fresh"


def _same_file_and_content(
    observation: ResultObservation, before: Tuple[int, int, int, int, str]
) -> bool:
    current = observation.identity()
    return current is not None and (current[0], current[1], current[4]) == (before[0], before[1], before[4])


# ---------------------------------------------------------------------------
# Loopback JSON-RPC (credentials: terminal prompt only, memory only)
# ---------------------------------------------------------------------------

class HttpTransport:
    """Direct http.client connection: no proxies, no redirects, loopback IP only."""

    def post(
        self, host: str, port: int, path: str, body: bytes, headers: Mapping[str, str], timeout: float
    ) -> Tuple[int, bytes]:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            connection.request("POST", path, body=body, headers=dict(headers))
            response = connection.getresponse()
            payload = response.read(MAX_RPC_BYTES + 1)
            if len(payload) > MAX_RPC_BYTES:
                raise HelperError("rpc_response_too_large")
            return response.status, payload
        finally:
            connection.close()


def interactive_password_prompt(prompt: str) -> str:
    """Prompt on the controlling terminal; never falls back to stdin."""
    try:
        descriptor = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_NOCTTY", 0))
    except OSError:
        raise HelperError("credential_prompt_unavailable") from None
    os.close(descriptor)
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except (getpass.GetPassWarning, OSError):
            raise HelperError("credential_prompt_unavailable") from None
        except EOFError:
            raise HelperError("credential_missing") from None


class RpcClient:
    """JSON-RPC over HTTP to the one verified Test.app listener on loopback."""

    def __init__(self, services: "Services", pid: int, host: str, port: int, username: str) -> None:
        self._services = services
        self._pid = pid
        self._host = host
        self._port = port
        self._username = username
        self._auth: Optional[str] = None
        self.requests_sent = 0

    @property
    def authenticated(self) -> bool:
        return self._auth is not None

    def _guard_listener(self) -> None:
        """The listener on the port must be exactly the authorized Test.app pid."""
        identity = identify(self._services, require="running")
        if identity.pid != self._pid:
            raise HelperError("listener_pid_mismatch", port=self._port)
        pids = self._services.listener_lookup(self._port)
        if not pids:
            raise HelperError("listener_not_found", port=self._port)
        if pids != {self._pid}:
            raise HelperError("listener_pid_mismatch", port=self._port, listener_count=len(pids))

    def _authenticate(self) -> None:
        prompt = f"Kodi web interface password for '{self._username}' (input hidden): "
        password = self._services.password_prompt(prompt)
        if not isinstance(password, str) or not password:
            raise HelperError("credential_missing")
        if len(password) < 8:
            raise HelperError("credential_unsupported")
        token = base64.b64encode(f"{self._username}:{password}".encode("utf-8")).decode("ascii")
        self._auth = "Basic " + token
        self._services.secrets.register(password, minimum=8)
        self._services.secrets.register(token)
        self._services.secrets.register(self._auth)
        del password

    def call(self, method: str, params: Mapping[str, Any]) -> Any:
        body = json.dumps(
            {"id": 1, "jsonrpc": "2.0", "method": method, "params": dict(params)}, sort_keys=True
        ).encode("utf-8")
        for attempt in (1, 2):
            self._guard_listener()
            headers = {"Accept": "application/json", "Connection": "close", "Content-Type": "application/json"}
            if self._auth is not None:
                headers["Authorization"] = self._auth
            try:
                status, payload = self._services.transport.post(
                    self._host, self._port, "/jsonrpc", body, headers, 15.0
                )
            except HelperError:
                raise
            except Exception:
                raise HelperError("rpc_transport_failed") from None
            self.requests_sent += 1
            if status == 401:
                if self._auth is not None or attempt == 2:
                    raise HelperError("rpc_auth_failed")
                self._authenticate()
                continue
            if status != 200:
                raise HelperError("rpc_http_error", status=status)
            return self._parse(payload)
        raise HelperError("rpc_auth_failed")

    @staticmethod
    def _parse(payload: bytes) -> Any:
        if len(payload) > MAX_RPC_BYTES:
            raise HelperError("rpc_response_too_large")
        try:
            document = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HelperError("rpc_response_invalid") from None
        if not isinstance(document, dict) or document.get("jsonrpc") != "2.0" or document.get("id") != 1:
            raise HelperError("rpc_response_invalid")
        if "error" in document:
            error = document["error"]
            code = error.get("code") if isinstance(error, dict) else None
            raise HelperError("rpc_error", rpc_code=code if isinstance(code, int) else None)
        if "result" not in document:
            raise HelperError("rpc_response_invalid")
        return document["result"]


class TcpRpcClient(RpcClient):
    """One bounded raw TCP exchange per call, bound to the portable Kodi PID.

    This is local process identity, not HTTP authentication. Connections never
    resolve names, retry sends or outlive a single method. Notifications are
    consumed separately; a short bounded drain detects duplicate responses.
    """

    CONNECT_TIMEOUT = 3.0
    RESPONSE_TIMEOUT = 5.0
    DRAIN_TIMEOUT = 0.05
    MAX_NOTIFICATIONS = 32
    MAX_NOTIFICATION_BYTES = 16 * 1024

    def __init__(self, services, pid, host="127.0.0.1", port=9090, *,
                 platform_check=False, socket_factory=None):
        if type(host) is not str or host != "127.0.0.1" or type(port) is not int or port != 9090:
            raise HelperError("tcp_endpoint_refused")
        super().__init__(services, pid, host, port, "")
        self._platform_check = platform_check
        self._socket_factory = socket_factory or socket.socket
        self._next_id = 0

    def call(self, method, params):
        allowed = method == "JSONRPC.Ping" and params == {}
        allowed |= method == "Application.GetProperties" and params == {"properties": ["version"]}
        allowed |= (method == "Addons.GetAddonDetails" and isinstance(params, dict)
                    and set(params) == {"addonid", "properties"}
                    and params["addonid"] in (BUILD_MANAGER_ID, DRIVER_ID)
                    and params["properties"] == ["enabled", "version"])
        allowed |= (self._platform_check and method == "Addons.ExecuteAddon"
                    and params == {"addonid": DRIVER_ID, "params": "platform_check", "wait": False})
        if not allowed:
            raise HelperError("tcp_method_refused")
        return self._request(method, params)

    def set_adapter_enabled(self, *, expected_enabled, enabled, expected_version):
        if (type(expected_enabled) is not bool or type(enabled) is not bool
                or expected_enabled == enabled or expected_version != "0.0.17"):
            raise HelperError("adapter_state_mismatch")
        params = {"addonid": DRIVER_ID, "properties": ["enabled", "version"]}
        before = self.call("Addons.GetAddonDetails", params)
        self._require_adapter(before, expected_enabled, expected_version)
        # Only this checked transition can issue the single mutating request.
        accepted = self._request("Addons.SetAddonEnabled", {"addonid": DRIVER_ID, "enabled": enabled})
        if accepted != "OK":
            raise HelperError("adapter_state_mismatch")
        after = self.call("Addons.GetAddonDetails", params)
        self._require_adapter(after, enabled, expected_version)
        return {"before": expected_enabled, "enabled": enabled, "version": expected_version}

    @staticmethod
    def _invalid_constant(value):
        raise ValueError("non-finite JSON value")

    @staticmethod
    def _require_adapter(value, enabled, version):
        addon = value.get("addon") if isinstance(value, dict) else None
        if (not isinstance(addon, dict) or addon.get("addonid") != DRIVER_ID
                or type(addon.get("enabled")) is not bool or addon["enabled"] != enabled
                or addon.get("version") != version):
            raise HelperError("adapter_state_mismatch")

    def _request(self, method, params):
        self._guard_listener()  # before socket creation/connect
        self._next_id += 1
        request_id = self._next_id
        body = json.dumps({"jsonrpc": "2.0", "id": request_id,
                           "method": method, "params": params}).encode("utf-8")
        connection = None
        received = False
        try:
            connection = self._socket_factory(socket.AF_INET, socket.SOCK_STREAM)
            connection.settimeout(self.CONNECT_TIMEOUT)
            connection.connect((self._host, self._port))  # numeric IPv4; no resolver
            self._guard_listener()  # recheck after connect, immediately before send
            deadline = self._services.clock.monotonic() + self.RESPONSE_TIMEOUT
            self.requests_sent += 1  # even a failed sendall may have sent bytes
            connection.settimeout(self.RESPONSE_TIMEOUT)
            connection.sendall(body)
            buffer = b""
            total = notifications = 0
            response = None
            decoder = json.JSONDecoder()
            while True:
                remaining = deadline - self._services.clock.monotonic()
                if remaining <= 0:
                    raise HelperError("tcp_response_timeout")
                connection.settimeout(min(remaining, self.DRAIN_TIMEOUT)
                                      if response is not None and not buffer.strip() else remaining)
                try:
                    chunk = connection.recv(min(65536, MAX_RPC_BYTES + 1 - total))
                except (TimeoutError, socket.timeout):
                    if response is not None and not buffer.strip():
                        break
                    raise HelperError("tcp_response_timeout") from None
                if not chunk:
                    if response is not None and not buffer.strip():
                        break
                    raise HelperError("tcp_response_incomplete")
                received = True
                total += len(chunk)
                if total > MAX_RPC_BYTES:
                    raise HelperError("rpc_response_too_large")
                buffer += chunk
                while buffer.strip():
                    try:
                        text = buffer.decode("utf-8").lstrip()
                    except UnicodeDecodeError as exc:
                        if exc.reason == "unexpected end of data" and exc.end == len(buffer):
                            break
                        raise HelperError("rpc_response_invalid") from None
                    try:
                        _, end = decoder.raw_decode(text)
                    except json.JSONDecodeError:
                        break  # incomplete or malformed; never accepted on EOF/deadline
                    encoded = text[:end].encode("utf-8")
                    try:
                        document = json.loads(encoded.decode("utf-8"), object_pairs_hook=_no_duplicate_keys,
                                              parse_constant=self._invalid_constant)
                    except (ValueError, UnicodeError):
                        raise HelperError("rpc_response_invalid") from None
                    buffer = text[end:].encode("utf-8")
                    if not isinstance(document, dict) or document.get("jsonrpc") != "2.0":
                        raise HelperError("rpc_response_invalid")
                    if "id" not in document:
                        if (not {"jsonrpc", "method"} <= set(document) <= {"jsonrpc", "method", "params"}
                                or not isinstance(document["method"], str)
                                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,127}", document["method"])
                                or ("params" in document and not isinstance(document["params"], (dict, list)))
                                or len(encoded) > self.MAX_NOTIFICATION_BYTES):
                            raise HelperError("rpc_response_invalid")
                        notifications += 1
                        if notifications > self.MAX_NOTIFICATIONS:
                            raise HelperError("rpc_response_too_large")
                        continue
                    if (type(document["id"]) is not int or document["id"] != request_id
                            or response is not None
                            or set(document) not in ({"jsonrpc", "id", "result"}, {"jsonrpc", "id", "error"})):
                        raise HelperError("rpc_response_invalid")
                    response = document
            if "error" in response:
                error = response["error"]
                if not isinstance(error, dict) or type(error.get("code")) is not int or not isinstance(error.get("message"), str):
                    raise HelperError("rpc_response_invalid")
                raise HelperError("rpc_error", rpc_code=error["code"])
            return response["result"]
        except HelperError:
            raise
        except (OSError, ValueError, UnicodeError, RecursionError):
            raise HelperError("rpc_transport_failed") from None
        finally:
            if connection is not None:
                connection.close()
            if received:
                self._guard_listener()  # before accepting any received result


def _require_platform_build(properties):
    """One fixed build authority for TCP controls and diagnostic execution."""
    version = properties.get("version") if isinstance(properties, dict) else None
    if (not isinstance(version, dict) or any(type(version.get(k)) is not int for k in ("major", "minor"))
            or any(not isinstance(version.get(k), str) or not re.fullmatch(r"[A-Za-z0-9._+-]{0,128}", version[k])
                   for k in ("revision", "tag"))):
        raise HelperError("rpc_response_invalid")
    # Same fixed Kodi authority as the staged diagnostic; never trust the
    # response itself (or a configuration value) to choose the expected build.
    if (version["major"], version["minor"], version["revision"]) != (21, 3, _adapter.PLATFORM_BUILD):
        raise HelperError("platform_build_mismatch")
    return version


def run_platform_control(services, *, manifest, git_repo, host, port, enabled=None, expected_enabled=None):
    """Git-bound read-only preflight or one explicitly checked driver transition."""
    if git_repo is None or manifest["driver"]["adapter_version"] != "0.0.17":
        raise HelperError("argument_invalid")
    identity = identify(services, require="running")
    verification = verify_installed(services, manifest, git_repo=git_repo)
    if not verification["installed_equals_candidate"] or not verification["installed_equals_manifest"]:
        raise HelperError("installed_tree_mismatch")
    client = TcpRpcClient(services, identity.pid, host, port)
    if client.call("JSONRPC.Ping", {}) != "pong":
        raise HelperError("rpc_response_invalid")
    version = _require_platform_build(client.call("Application.GetProperties", {"properties": ["version"]}))
    view = {}
    for aid, wanted in ((BUILD_MANAGER_ID, manifest["build_manager"]["addon_version"]), (DRIVER_ID, "0.0.17")):
        value = client.call("Addons.GetAddonDetails", {"addonid": aid, "properties": ["enabled", "version"]})
        addon = value.get("addon") if isinstance(value, dict) else None
        if (not isinstance(addon, dict) or addon.get("addonid") != aid or addon.get("version") != wanted
                or type(addon.get("enabled")) is not bool or (aid == BUILD_MANAGER_ID and not addon["enabled"])):
            raise HelperError("addon_view_mismatch", addon_id=aid)
        view[aid] = {"enabled": addon["enabled"], "version": addon["version"]}
    transition = None
    if enabled is not None:
        transition = client.set_adapter_enabled(expected_enabled=expected_enabled, enabled=enabled, expected_version="0.0.17")
    return {"ok": True, "command": "platform-preflight" if enabled is None else "platform-adapter-state",
            "candidate_commit": manifest["candidate"]["commit"], "git_binding": verification["git_binding"],
            "transport": "tcp", "authentication": "local_pid_bound_no_http_basic", "authenticated": False,
            "build_verified": True,
            "pid": identity.pid, "host": host, "port": port,
            "version": {k: version[k] for k in ("major", "minor", "revision", "tag")},
            "addons_before": view, "transition": transition, "rpc_requests": client.requests_sent}


DEFAULT_TIMEOUTS = {"install": 1800, "retry": 900, "recover": 300, "status": 120, "platform_check": 300, "af3_fixture": 1800, "af3_fixture_verify": 300, "auto_keep": 120, "xbmc_metadata_observe": 120}
POLL_INTERVAL_SECONDS = 1.0
LIVENESS_EVERY_POLLS = 5
# A graceful Kodi shutdown (settings save, add-on teardown) is short; an
# unreachable deadline is a failure to investigate, never a reason to signal.
QUIT_TIMEOUT_SECONDS = 60
QUIT_TIMEOUT_MAX_SECONDS = 300
# Census refusals that only mean the shutdown has not finished yet: the main
# process is still alive, the sanctioned auxiliary or another in-bundle process
# has not exited, or a process exited between the listing and its identity read.
# Anything else (foreign Kodi, several main processes, a non-portable instance,
# an unreadable listing) is never waited out.
_QUIT_PENDING_CODES = frozenset({
    "test_app_running", "test_app_process_mismatch", "test_app_process_ambiguous",
})


def _kodi_addon_view(client: RpcClient, manifest: Mapping[str, Any]) -> Dict[str, Any]:
    """Kodi's own view of the two add-ons must match the staged versions."""
    view: Dict[str, Any] = {}
    expectations = (
        (DRIVER_ID, manifest["driver"]["addon_version"]),
        (BUILD_MANAGER_ID, manifest["build_manager"]["addon_version"]),
    )
    for addon_id, expected_version in expectations:
        try:
            result = client.call(
                "Addons.GetAddonDetails", {"addonid": addon_id, "properties": ["enabled", "version"]}
            )
        except HelperError as exc:
            if exc.code == "rpc_error":
                raise HelperError("addon_not_visible_to_kodi", addon_id=addon_id) from None
            raise
        addon = result.get("addon") if isinstance(result, dict) else None
        if not isinstance(addon, dict):
            raise HelperError("addon_not_visible_to_kodi", addon_id=addon_id)
        enabled, version = addon.get("enabled"), addon.get("version")
        if not isinstance(enabled, bool) or not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
            raise HelperError("addon_view_mismatch", addon_id=addon_id)
        view[addon_id] = {"enabled": enabled, "version": version}
        if not enabled or version != expected_version:
            raise HelperError("addon_view_mismatch", addon_id=addon_id)
    return view


def _platform_invocation_snapshot(target: TestAppTarget, manifest: Mapping[str, Any], *, fixture_addons=False) -> tuple:
    """Independent host witness for one diagnostic execution window.

    Content restoration cannot restore ctime. Directory change metadata also
    witnesses transient extra modules and rename/restore activity. This detects
    modified invocations; it does not prevent code from executing before refusal.
    Unrelated ancestors outside the target contribute path identity only.
    """
    descriptors = []
    directories = []
    files = []

    def identity(info, directory=False, full=True):
        fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_ctime_ns", "st_mtime_ns")
        values = tuple(getattr(info, field) for field in fields)
        if any(type(value) is not int for value in values) or values[0] < 0 or any(
            values[index] <= 0 for index in (1, 2, 4, 5)
        ) or values[3] < 0:
            raise ValueError("identity unavailable")
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise ValueError("source type")
        # Whole-second ctime is insufficient evidence for this bounded watch.
        if full and info.st_ctime_ns % 1_000_000_000 == 0:
            raise ValueError("ctime resolution unavailable")
        return values if full else values[:3]

    try:
        driver = target.addon_dir(DRIVER_ID)
        if not target.contains(driver) or not hasattr(os, "O_DIRECTORY"):
            raise ValueError("source path")
        expected = {entry["path"]: entry["sha256"] for entry in manifest["driver"]["files"]}
        if len(manifest["driver"]["files"]) != len(DRIVER_FILES) or set(expected) != set(DRIVER_FILES):
            raise ValueError("source set")
        flags = _read_flags() | os.O_DIRECTORY
        fd = os.open("/", flags)
        descriptors.append(fd)
        directories.append((fd, None, None, False, identity(os.fstat(fd), True, False)))
        current = Path("/")
        for component in driver.parts[1:]:
            parent = fd
            fd = os.open(component, flags, dir_fd=parent)
            descriptors.append(fd)
            current = current / component
            full = target.contains(current) and not (fixture_addons and current == target.addons_dir)
            directories.append((fd, parent, component, full, identity(os.fstat(fd), True, full)))
        for name in sorted(DRIVER_FILES):
            source_fd = os.open(name, _read_flags(), dir_fd=fd)
            descriptors.append(source_fd)
            before = identity(os.fstat(source_fd))
            if before[3] > MAX_BLOB_BYTES:
                raise ValueError("source size")
            chunks = []
            remaining = before[3] + 1
            while remaining:
                chunk = os.read(source_fd, min(remaining, 65536))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            if len(data) != before[3] or sha256_hex(data) != expected[name]:
                raise ValueError("source bytes")
            files.append((source_fd, name, before))
        # The product is a fixed sibling under the already pinned addons parent.
        # Observe only its public top-level inventory, never private/profile data
        # or an unrestricted recursive tree. Existing Git/tree checks bind bytes.
        addons_fd = directories[-1][1]
        product = target.addon_dir(BUILD_MANAGER_ID)
        if product.parent != driver.parent:
            raise ValueError("product path")
        product_fd = os.open(BUILD_MANAGER_ID, flags, dir_fd=addons_fd)
        descriptors.append(product_fd)
        product_identity = identity(os.fstat(product_fd), True)
        directories.append((product_fd, addons_fd, BUILD_MANAGER_ID, True, product_identity))
        product_files = manifest["build_manager"]["files"]
        if not 0 < len(product_files) <= MAX_CANDIDATE_FILES:
            raise ValueError("product size")
        top = {}
        for entry in product_files:
            name, separator, _ = entry["path"].partition("/")
            top[name] = (bool(separator), None if separator else entry["size"])

        def product_inventory():
            names = []
            with os.scandir(product_fd) as listing:
                for entry in listing:
                    names.append(entry.name)
                    if len(names) > MAX_CANDIDATE_FILES + 1:
                        raise ValueError("product entry count")
            if set(names) - set(top) - {"__pycache__"} or set(top) - set(names):
                raise ValueError("product entry set")
            inventory = []
            total_size = 0
            for name in sorted(names):
                directory, expected_size = top.get(name, (True, None))
                observed = identity(os.stat(name, dir_fd=product_fd, follow_symlinks=False), directory)
                total_size += observed[3]
                if observed[3] > MAX_FILE_BYTES or total_size > MAX_CANDIDATE_BYTES or (
                    expected_size is not None and observed[3] != expected_size
                ):
                    raise ValueError("product entry size")
                inventory.append((name, observed))
            return tuple(inventory)

        product_entries = product_inventory()
        if product_inventory() != product_entries:
            raise ValueError("product inventory moved")
        # Recheck open objects and their links through pinned parent descriptors:
        # a replacement while collecting the witness must also fail closed.
        for source_fd, name, before in files:
            if identity(os.fstat(source_fd)) != before or identity(
                os.stat(name, dir_fd=fd, follow_symlinks=False)
            ) != before:
                raise ValueError("source moved")
        for directory_fd, parent, name, full, before in directories:
            if identity(os.fstat(directory_fd), True, full) != before or (parent is not None and
                identity(os.stat(name, dir_fd=parent, follow_symlinks=False), True, full) != before):
                raise ValueError("directory moved")
        return (tuple(entry[4] for entry in directories), tuple((name, before) for _, name, before in files),
                product_entries)
    except (OSError, FsProblem, AttributeError, TypeError, ValueError, KeyError):
        raise HelperError("platform_source_unverifiable") from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _af3_invocation_snapshot(target, manifest):
    """Keep source-window protection while allowing only the 17 fixture roots.

    Publishing necessarily changes the addons directory timestamps. Its inode
    and all protected product/driver identities remain bound; every nonfixture
    entry and its metadata must remain unchanged. The ordinary platform witness
    retains its original stricter behavior.
    """
    source = _platform_invocation_snapshot(target, manifest, fixture_addons=True)
    target.require_chain(target.addons_dir)
    fd = os.open(target.addons_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        entries = []
        for name in sorted(os.listdir(fd)):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if name in _adapter._AF3_PACKAGES:
                if not stat.S_ISDIR(info.st_mode): raise HelperError("platform_source_unverifiable")
                continue
            entries.append((name, info.st_dev, info.st_ino, info.st_mode,
                            info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        target.require_chain(target.addons_dir)
        fresh = os.stat(target.addons_dir, follow_symlinks=False)
        if (fresh.st_dev, fresh.st_ino) != (os.fstat(fd).st_dev, os.fstat(fd).st_ino):
            raise HelperError("platform_source_unverifiable")
        return source, tuple(entries)
    finally:
        os.close(fd)


def run_adapter(
    services: "Services",
    *,
    mode: str,
    manifest: Mapping[str, Any],
    manifest_sha256: str,
    rpc: Mapping[str, Any],
    git_repo: Optional[Path],
    timeout: float,
    rpc_transport: str = "http",
    require_authenticated: bool = False,
    _zip_source: Optional[Af3ZipSource] = None,
    _expected_pid: Optional[int] = None,
) -> Dict[str, Any]:
    """Invoke one BM-023A adapter mode and report its fresh, allowlisted result."""
    if mode not in ADAPTER_MODES:
        raise HelperError("argument_invalid")
    if type(require_authenticated) is not bool:
        raise HelperError("argument_invalid")
    if _zip_source is not None and (
        mode != "platform_check" or git_repo is not None or rpc_transport != "http"
        or not require_authenticated or _expected_pid is None or manifest != _zip_source.manifest
        or manifest_sha256 != _zip_source.manifest_sha256
    ):
        raise HelperError("argument_invalid")
    if _zip_source is None:
        if mode == "platform_check" and git_repo is None:
            raise HelperError("argument_invalid")
    if mode == _adapter.XBMC_METADATA_MODE and git_repo is None:
        raise HelperError("argument_invalid")
    if rpc_transport not in ("http", "tcp") or (rpc_transport == "tcp" and (mode != "platform_check" or "username" in rpc)):
        raise HelperError("argument_invalid")
    if mode in ("af3_fixture", "af3_fixture_verify", "auto_keep") and git_repo is None:
        raise HelperError("argument_invalid")
    if mode == "auto_keep" and (rpc_transport != "http" or git_repo is None
            or rpc.get("host") != "127.0.0.1" or type(rpc.get("port")) is not int
            or rpc["port"] != 8080 or rpc.get("username") != "kodi"):
        raise HelperError("argument_invalid")
    target = services.target
    identity = identify(services, require="running")
    if _zip_source is not None and identity.pid != _expected_pid:
        raise HelperError("listener_pid_mismatch", port=8080)
    verification = (_zip_source.verify(services) if _zip_source else
                    verify_installed(services, manifest, git_repo=git_repo))
    if not verification["installed_equals_manifest"] or (
        git_repo is not None and not verification["installed_equals_candidate"]
    ):
        raise HelperError("installed_tree_mismatch")
    host = rpc.get("host", DEFAULT_RPC_HOST) if rpc_transport == "tcp" else validate_loopback_host(rpc.get("host", DEFAULT_RPC_HOST))
    if rpc_transport == "tcp":
        if host != "127.0.0.1" or type(rpc.get("port", 9090)) is not int or rpc.get("port", 9090) != 9090:
            raise HelperError("tcp_endpoint_refused")
        rpc = {**rpc, "port": 9090}
    if "port" not in rpc:
        raise HelperError("rpc_port_invalid")
    port = validate_port(rpc["port"])
    username = rpc.get("username", DEFAULT_RPC_USERNAME)
    if identity.pid is None:
        raise HelperError("test_app_not_running")
    platform_binding = None
    if mode in ("platform_check", "af3_fixture", "af3_fixture_verify", "auto_keep", _adapter.XBMC_METADATA_MODE):
        config_path = target.addon_dir(DRIVER_ID) / "adapter_config.py"
        target.require_chain(config_path.parent)
        try:
            platform_binding = _parse_adapter_config(read_regular_file(config_path, MAX_BLOB_BYTES).data)["PLATFORM_SOURCE_BINDING"]
            document = json.loads(platform_binding)
            if not isinstance(document, dict): raise ValueError("binding record")
            pin = document.get("manifest_sha256")
            if pin != "" and (not isinstance(pin, str) or not _HEX64.fullmatch(pin)):
                raise ValueError("binding manifest")
            expected_binding = _adapter.platform_source_binding(
                {e["path"]: e["sha256"] for e in manifest["build_manager"]["files"]},
                {e["path"]: e["sha256"] for e in manifest["driver"]["files"]
                    if e["path"] in _adapter._PLATFORM_ADAPTER_FILES},
                manifest["candidate"]["commit"], pin)
            if platform_binding != expected_binding: raise ValueError("binding identity")
        except (KeyError, ValueError, SyntaxError, FsProblem):
            raise HelperError("driver_config_mismatch") from None
    observe_result(target)  # an unsafe result path fails closed before any RPC
    client = (TcpRpcClient(services, identity.pid, host, port, platform_check=True)
              if rpc_transport == "tcp" else RpcClient(services, identity.pid, host, port, username))
    if client.call("JSONRPC.Ping", {}) != "pong":
        raise HelperError("rpc_response_invalid")
    if mode in (*_adapter.AF3_FIXTURE_MODES, "auto_keep") and not client.authenticated:
        raise HelperError("rpc_auth_failed")
    if require_authenticated and not client.authenticated:
        raise HelperError("rpc_auth_failed")
    if rpc_transport == "tcp" and mode == "platform_check":
        _require_platform_build(client.call("Application.GetProperties", {"properties": ["version"]}))
    addon_view = _kodi_addon_view(client, manifest)
    before = observe_result(target)
    invoked_ns = services.clock.time_ns()
    invoked_utc = iso_utc_from_ns(invoked_ns)
    platform_witness = (_platform_invocation_snapshot(target, manifest)
        if mode in ("platform_check", "auto_keep", _adapter.XBMC_METADATA_MODE) else None)
    fixture_witness = _af3_invocation_snapshot(target, manifest) if mode in _adapter.AF3_FIXTURE_MODES else None
    accepted = client.call("Addons.ExecuteAddon", {"addonid": DRIVER_ID, "params": mode, "wait": False})
    if accepted != "OK":
        raise HelperError("rpc_execute_rejected")
    deadline = services.clock.monotonic() + timeout
    polls = 0
    last_verdict = "absent"
    while True:
        observation = observe_result(target)
        last_verdict = judge_freshness(
            observation, before.identity(), invoked_ns, services.clock.time_ns()
        )
        if last_verdict == "future":
            raise HelperError("result_from_future")
        if last_verdict == "fresh":
            break
        if services.clock.monotonic() >= deadline:
            raise HelperError(
                "result_stale" if last_verdict == "stale" else "result_not_produced",
                last_observation=last_verdict,
            )
        polls += 1
        if polls % LIVENESS_EVERY_POLLS == 0 and not services.pid_alive(identity.pid):
            raise HelperError("kodi_exited_before_result", last_observation=last_verdict)
        services.clock.sleep(POLL_INTERVAL_SECONDS)
    if observation.read is None:  # unreachable: "fresh" implies a readable file
        raise HelperError("result_not_produced")
    try:
        raw = json.loads(observation.read.data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HelperError("result_malformed", reason="json") from None
    projected, withheld = project_adapter_result(mode, raw)
    if mode in ("platform_check", "af3_fixture", "af3_fixture_verify", "auto_keep") and projected.get("platform_check", {}).get("source") is not None:
        diagnostic_source = projected["platform_check"]["source"]
        expected_source = {"candidate_commit": manifest["candidate"]["commit"],
            "product_sha256": _adapter._platform_digest({e["path"]: e["sha256"] for e in manifest["build_manager"]["files"]}),
            "adapter_sha256": _adapter._platform_digest({e["path"]: e["sha256"] for e in manifest["driver"]["files"]
                if e["path"] in _adapter._PLATFORM_ADAPTER_FILES}),
            "binding_sha256": sha256_hex(platform_binding.encode("ascii"))}
        if projected["platform_check"]["manifest_sha256"] != (document["manifest_sha256"] or None):
            raise HelperError("result_malformed", reason="platform_manifest_identity")
        if diagnostic_source != expected_source:
            raise HelperError("result_malformed", reason="platform_source_identity")
    if mode == _adapter.XBMC_METADATA_MODE and (projected.get("xbmc_metadata_observation") or {}).get("source") is not None:
        expected_source = {"candidate_commit": manifest["candidate"]["commit"],
            "product_sha256": _adapter._platform_digest({e["path"]: e["sha256"] for e in manifest["build_manager"]["files"]}),
            "adapter_sha256": _adapter._platform_digest({e["path"]: e["sha256"] for e in manifest["driver"]["files"]
                if e["path"] in _adapter._PLATFORM_ADAPTER_FILES}),
            "binding_sha256": sha256_hex(platform_binding.encode("ascii"))}
        if projected["xbmc_metadata_observation"]["source"] != expected_source:
            raise HelperError("result_malformed", reason="xbmc_metadata_source_identity")
    after_identity = identify(services, require="running")
    if after_identity.pid != identity.pid:
        raise HelperError("listener_pid_mismatch", port=port)
    after = after_identity.report()["process"]
    # The run (or Kodi's updater) must not have altered the staged candidate.
    final = (_zip_source.verify(services) if _zip_source else
             verify_installed(services, manifest, git_repo=git_repo))
    if mode in ("platform_check", "auto_keep", _adapter.XBMC_METADATA_MODE) and _platform_invocation_snapshot(target, manifest) != platform_witness:
        raise HelperError("platform_source_changed")
    if mode in _adapter.AF3_FIXTURE_MODES and _af3_invocation_snapshot(target, manifest) != fixture_witness:
        raise HelperError("platform_source_changed")
    post_run = {
        "installed_equals_manifest": final["installed_equals_manifest"],
        "problems": {
            addon_id: report.get("problems", []) for addon_id, report in sorted(final["trees"].items())
        },
    }
    return {
        "adapter_ok": projected["ok"],
        "command": "run",
        "freshness": {
            "changed_since_before": before.identity() != observation.identity(),
            "preexisting_result": before.state == "ok",
            "result_mtime_utc": iso_utc_from_ns(observation.read.st_mtime_ns),
            "result_sha256": observation.sha256,
            "result_size": observation.read.st_size,
            "verdict": last_verdict,
        },
        "identity": identity.report(),
        "invocation": {
            "authenticated": client.authenticated,
            **({"rpc_transport": "tcp", "authentication": "local_pid_bound_no_http_basic"}
               if rpc_transport == "tcp" else {}),
            "invoked_utc": invoked_utc,
            "listener_pid_verified": True,
            "mode": mode,
            "rpc_host": host,
            "rpc_port": port,
            "rpc_requests": client.requests_sent,
            "test_app_pid": identity.pid,
        },
        "kodi_addon_view": addon_view,
        "manifest_sha256": manifest_sha256,
        "ok": bool(projected["ok"] and final["installed_equals_manifest"]),
        "post_run_verification": post_run,
        "process_after": after,
        "result": projected,
        "result_withheld": withheld,
        "stage_verification": verification,
    }


_AF3_HEALTH_SOURCE = "ecc1ee15a72fe375629108d5341768938378f473"
_AF3_HEALTH_STAGE_SHA = "529851628778a71c82077e517871881cbbb16f478af6766093a89118eb29d8e5"
_AF3_HEALTH_AUDIT = PROJECT / ".qualification-evidence/item8-a11-af3-package-audit-20261103"
_AF3_HEALTH_AUDIT_SHA = "6654e02f0c3da67667d6944bc4501105e953d773257b5910fb9550bfe4a3bd21"
_AF3_HEALTH_JOURNAL_SHA = "576aeb430b5d86fcdacb1c6be837ecf2f1d57c9653b4f5e800814c327d252344"


_AF3_ZIP_COMMIT = "dcdae7bcf69df9cac5e078c7fb086ded518cdc0d"
# Historical release (dcdae7b bytes), the build installed during the failed native run.
_AF3_ZIP_HISTORICAL_SHA = "07a53b6d72025376436fc9a78be08a34ae63bc5d7d17f91e0ed7535497abc050"
_AF3_ZIP_HISTORICAL_TREE = "4c004f2c672830a4879e4fb93b3a3c68072d2ef548057bcd725b8833437628c8"
# Active release: the historical release plus exactly one product delta, skin.py
# (commit 13aa8f2, bool skin-setting write acknowledgement). Built by the guarded
# offline release workflow; evidence in af3-config-fix-package-13aa8f23b584.
_AF3_ZIP_PATH = PROJECT / ".qualification-evidence/af3-config-fix-package-13aa8f23b584/script.build.manager-0.1.0.zip"
_AF3_ZIP_SHA = "6774786b2e4ece2a738349558242d3e9fca257284e9a8742ddf2a97d99bd792e"
_AF3_ZIP_TREE = "ae2cf5ecdc6b86309dc105ff5ff61e34fda2b4407ae978b4c49ffd784edab777"
_AF3_ZIP_DELTAS = {
    "resources/lib/skin.py": (
        "0a4f21905169a37488292e653571fe84b022182475e58bccafbc5055b96ca601",
        36759,
        "c1a8b9f418e7dc77430cc176a5990855ec960cd9",
    ),
}
_AF3_ZIP_STAGE = PROJECT / (
    ".qualification-evidence/a15-journal-present-stage-20261120T182140Z/"
    "stage-20261120T182335Z-dcdae7bcf69d/stage_manifest.json"
)
_AF3_ZIP_STAGE_SHA = "ab3339edc083deb1517406c666f99872ae52ced381e7b778f439f10728c668a6"
_AF3_ZIP_PRIOR_DRIVER_TREE = "da73b03e894a49e89a0f38448c92f158c76fe59ec64bff3b1e57e3d2c56f40e4"
_AF3_ZIP_EXCLUDED = "resources/config/packages/bm022-fixture/package.json"


@dataclass(frozen=True)
class Af3ZipSource:
    manifest: Dict[str, Any]
    git_binding: Dict[str, Any]

    @property
    def manifest_sha256(self):
        return sha256_hex(manifest_bytes(self.manifest))

    def verify(self, services):
        result = verify_installed(services, self.manifest, git_repo=None)
        if not result["installed_equals_manifest"]:
            raise HelperError("installed_tree_mismatch")
        return {**result, "git_binding": self.git_binding}

    def receipt(self):
        return {
            "zip_sha256": _AF3_ZIP_SHA,
            "zip_product_tree_sha256": self.manifest["build_manager"]["tree_sha256"],
            "adapter_tree_sha256": self.manifest["driver"]["tree_sha256"],
            "adapter_file_sha256": {entry["path"]: entry["sha256"]
                                    for entry in self.manifest["driver"]["files"]},
            "baseline_stage_manifest_sha256": _AF3_ZIP_STAGE_SHA,
            "projection_sha256": self.manifest_sha256,
        }


def _af3_zip_projection(release, stage):
    """Project the one authenticated ZIP, explicitly accounting for its two deltas."""
    original = {entry["path"]: entry for entry in stage["build_manager"]["files"]}
    files = []
    seen = set()
    prefix = BUILD_MANAGER_ID + "/"
    with zipfile.ZipFile(io.BytesIO(release)) as archive:
        for member in archive.infolist():
            name = member.filename.removeprefix(prefix)
            if (not member.filename.startswith(prefix) or not _manifest_path_ok(name)
                    or member.is_dir() or name in seen or name not in original
                    or member.file_size > MAX_BLOB_BYTES):
                raise ValueError("ZIP member")
            seen.add(name)
            data = archive.read(member)
            entry = dict(original[name])
            digest = sha256_hex(data)
            if name == "addon.xml":
                if parse_addon_xml(data) != (BUILD_MANAGER_ID, "0.1.0"):
                    raise ValueError("ZIP descriptor")
                # The transformed bytes are bound to the ZIP, not a Git blob.
                entry.pop("git_blob")
                entry.update(sha256=digest, size=len(data))
            elif name in _AF3_ZIP_DELTAS:
                # One explicitly pinned product delta, bound by bytes and Git blob.
                pinned_sha, pinned_size, pinned_blob = _AF3_ZIP_DELTAS[name]
                if (digest != pinned_sha or len(data) != pinned_size
                        or git_object_id(b"blob", data, stage["candidate"]["object_format"]) != pinned_blob):
                    raise ValueError("ZIP delta")
                entry.update(sha256=digest, size=len(data), git_blob=pinned_blob)
            elif (digest != entry["sha256"] or len(data) != entry["size"]
                  or git_object_id(b"blob", data, stage["candidate"]["object_format"]) != entry["git_blob"]):
                raise ValueError("ZIP source")
            files.append(entry)
    files.sort(key=lambda entry: entry["path"])
    digest = tree_digest((e["path"], e["sha256"], e["size"]) for e in files)
    if len(files) != 88 or set(original) - seen != {_AF3_ZIP_EXCLUDED} or digest != _AF3_ZIP_TREE:
        raise ValueError("ZIP projection")
    return {**stage["build_manager"], "files": files, "file_count": len(files),
            "total_bytes": sum(e["size"] for e in files), "tree_sha256": digest}


def _af3_zip_config(raw, stage, product, *, prepare):
    """Replace or reverse one generated assignment, proving all other bytes."""
    driver_hashes = {e["path"]: e["sha256"] for e in stage["driver"]["files"]
                     if e["path"] in _adapter._PLATFORM_ADAPTER_FILES}
    config_row = next(e for e in stage["driver"]["files"] if e["path"] == "adapter_config.py")

    def assignment(tree):
        binding = _adapter.platform_source_binding(
            {e["path"]: e["sha256"] for e in tree["files"]}, driver_hashes,
            _AF3_ZIP_COMMIT, _adapter._AF3_MANIFEST_SHA)
        return f"PLATFORM_SOURCE_BINDING = {binding!r}\n".encode("ascii")

    old, new = assignment(stage["build_manager"]), assignment(product)
    current, replacement = (old, new) if prepare else (new, old)
    if not raw.endswith(current) or raw.count(current) != 1:
        raise ValueError("binding assignment")
    transformed = raw[:-len(current)] + replacement
    baseline = raw if prepare else transformed
    if sha256_hex(baseline) != config_row["sha256"] or len(baseline) != config_row["size"]:
        raise ValueError("adapter configuration identity")
    return transformed if prepare else raw


def load_af3_zip_source(services, repo, *, prepare):
    """Authenticate release and original Git stage, then bind the exact five adapter files."""
    try:
        stage_raw = _adapter._platform_read(_AF3_ZIP_STAGE, MAX_MANIFEST_BYTES)
        if sha256_hex(stage_raw) != _AF3_ZIP_STAGE_SHA:
            raise ValueError("stage seal")
        stage = validate_manifest(parse_json_strict(stage_raw))
        if (stage["candidate"]["commit"] != _AF3_ZIP_COMMIT
                or stage["driver"]["tree_sha256"] != _AF3_ZIP_PRIOR_DRIVER_TREE):
            raise ValueError("stage identity")
        git_binding = verify_git_binding(services, stage, repo)
        if not git_binding["ok"]:
            raise ValueError("stage Git identity")
        release = _adapter._platform_read(_AF3_ZIP_PATH, 2 << 20)
        if sha256_hex(release) != _AF3_ZIP_SHA:
            raise ValueError("ZIP seal")
        product = _af3_zip_projection(release, stage)
    except (OSError, ValueError, zipfile.BadZipFile, ET.ParseError):
        raise HelperError("af3_health_refused", reason="zip_source_binding") from None

    driver_root = services.target.addon_dir(DRIVER_ID)
    try:
        config = _adapter._platform_read(driver_root / "adapter_config.py", MAX_BLOB_BYTES)
        config = _af3_zip_config(config, stage, product, prepare=prepare)
    except (OSError, ValueError):
        raise HelperError("driver_config_mismatch") from None

    driver = dict(stage["driver"])
    driver["files"] = [
        {**entry, "sha256": sha256_hex(config), "size": len(config)}
        if entry["path"] == "adapter_config.py" else entry for entry in driver["files"]
    ]
    driver["total_bytes"] = sum(e["size"] for e in driver["files"])
    driver["tree_sha256"] = tree_digest((e["path"], e["sha256"], e["size"]) for e in driver["files"])
    source = Af3ZipSource({**stage, "build_manager": product, "driver": driver}, git_binding)
    services.target.require_chain(driver_root)
    expected_driver = stage["driver"] if prepare else driver
    if not verify_tree_dir(driver_root, expected_driver, stage["candidate"]["object_format"])["ok"]:
        raise HelperError("installed_tree_mismatch")
    return source, config


def prepare_af3_zip(services, repo, output):
    """Publish a private isolated adapter ZIP. This command has no RPC or install path."""
    path = check_cli_path(output, services)
    if path.suffix != ".zip":
        raise HelperError("argument_invalid")
    source, config = load_af3_zip_source(services, repo, prepare=True)
    git = GitSource(repo, services.git_exe, services.git_runner)
    identity = git.resolve_commit(_AF3_ZIP_COMMIT)
    rows = source.manifest["driver"]["files"]
    blobs = git.read_blobs(identity, [e["source_git_blob"] for e in rows if not e["generated"]])
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as archive:
        for row in rows:
            data = config if row["generated"] else blobs[row["source_git_blob"]]
            if sha256_hex(data) != row["sha256"] or len(data) != row["size"]:
                raise HelperError("driver_source_mismatch")
            item = zipfile.ZipInfo(DRIVER_ID + "/" + row["path"])
            item.create_system = 3
            item.external_attr = 0o100600 << 16
            archive.writestr(item, data)
    raw = bundle.getvalue()
    write_new_file_atomic(path, raw, 0o600)
    return {"ok": True, "command": "af3-prepare-zip", **source.receipt(),
            "adapter_zip_sha256": sha256_hex(raw), "native_health": "unverified"}


def _af3_health_audit():
    """Authenticate sealed historical evidence; never execute its scripts."""
    try:
        seal = _adapter._platform_read(_AF3_HEALTH_AUDIT / "SHA256SUMS", 16384)
        if hashlib.sha256(seal).hexdigest() != _AF3_HEALTH_AUDIT_SHA:
            raise ValueError("audit seal")
        seen = set()
        total = 0
        for line in seal.decode("ascii").splitlines():
            digest, name = line.split("  ", 1)
            if not _HEX64.fullmatch(digest) or Path(name).name != name or name in (".", "..") or name in seen:
                raise ValueError("audit member")
            seen.add(name)
            data = _adapter._platform_read(_AF3_HEALTH_AUDIT / name, 32 << 20)
            total += len(data)
            if total > 64 << 20 or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("audit member identity")
        if len(seen) != 18:
            raise ValueError("audit inventory")
    except (ValueError, OSError):
        raise HelperError("af3_health_refused", reason="historical_audit") from None
    return {"status": "HISTORICAL_VERIFIED", "audit_seal_sha256": _AF3_HEALTH_AUDIT_SHA,
            "fresh_runtime_measurement": False, "original_files": 4497, "original_directories": 254}


def run_af3_health(services, *, manifest, manifest_sha256, git_repo, rpc, _zip_source=None, _expected_pid=None):
    """Observe this existing set. Never complete its failed provisioning attempt.

    Host health reads plus the existing source-only platform diagnostic. The
    latter writes its ordinary result witness; no new in-Kodi mode is added.
    """
    if _zip_source is None:
        if (git_repo is None or manifest["candidate"]["commit"] != _AF3_HEALTH_SOURCE
                or manifest_sha256 != _AF3_HEALTH_STAGE_SHA):
            raise HelperError("argument_invalid")
    elif (git_repo is not None or manifest != _zip_source.manifest
          or manifest_sha256 != _zip_source.manifest_sha256):
        raise HelperError("argument_invalid")

    def verify_source():
        if _zip_source is not None:
            return _zip_source.verify(services)
        return verify_installed(services, manifest, git_repo=git_repo)
    address = validate_loopback_host(rpc.get("host", DEFAULT_RPC_HOST))
    if (address != "127.0.0.1" or type(rpc.get("port")) is not int or rpc["port"] != 8080
            or rpc.get("username", DEFAULT_RPC_USERNAME) != "kodi"):
        raise HelperError("argument_invalid")
    rpc = {"host": address, "port": 8080, "username": "kodi"}
    historical = _af3_health_audit()
    target = services.target
    identity = identify(services, require="running")
    if _zip_source is not None and (_expected_pid is None or identity.pid != _expected_pid):
        raise HelperError("listener_pid_mismatch", port=8080)
    verified = verify_source()
    if not verified["installed_equals_manifest"] or (
        _zip_source is None and not verified["installed_equals_candidate"]
    ):
        raise HelperError("installed_tree_mismatch")
    journal_path = target.userdata_dir / "bm-af3-fixture-v1.jsonl"
    def journal():
        try:
            raw = _adapter._platform_read(journal_path, 16384)
            if hashlib.sha256(raw).hexdigest() != _AF3_HEALTH_JOURNAL_SHA:
                raise ValueError("journal identity")
            return raw
        except (ValueError, OSError):
            raise HelperError("af3_health_refused", reason="failed_journal_identity") from None
    original_journal = journal()
    witness = _platform_invocation_snapshot(target, manifest)
    # Fresh platform/ABI/PIL authority cannot be replaced by the historical
    # package audit or ordinary JSON-RPC inventory. Reuse the reviewed check.
    platform = run_adapter(services, mode="platform_check", manifest=manifest,
        manifest_sha256=manifest_sha256, rpc=rpc, git_repo=git_repo, timeout=300,
        require_authenticated=True, **({"_zip_source": _zip_source, "_expected_pid": identity.pid} if _zip_source else {}))
    if (not platform["ok"] or not platform["invocation"]["authenticated"]
            or platform["invocation"]["test_app_pid"] != identity.pid
            or platform["result"].get("platform_check", {}).get("overall") != "requirements_verified"
            or platform["result"]["platform_check"]["manifest_sha256"] != _adapter._AF3_MANIFEST_SHA):
        raise HelperError("af3_health_refused", reason="native_platform")
    client = RpcClient(services, identity.pid, address, 8080, "kodi")
    if client.call("JSONRPC.Ping", {}) != "pong":
        raise HelperError("rpc_response_invalid")
    if not client.authenticated:
        raise HelperError("rpc_auth_failed")
    def settings():
        values = {}
        for key in ("lookandfeel.skin", "general.addonupdates"):
            row = client.call("Settings.GetSettingValue", {"setting": key})
            if not isinstance(row, dict) or set(row) != {"value"}:
                raise HelperError("rpc_response_invalid")
            values[key] = row["value"]
        if (values["lookandfeel.skin"] != "skin.estuary"
                or type(values["general.addonupdates"]) is not int or values["general.addonupdates"] != 2):
            raise HelperError("af3_health_refused", reason="runtime_settings")
        return values
    before_settings = settings()
    build = _require_platform_build(client.call("Application.GetProperties", {"properties": ["version"]}))
    if build["tag"] != "stable":
        raise HelperError("platform_build_mismatch")
    packages = {}
    for aid, (version, _, _) in _adapter._AF3_PACKAGES.items():
        result = client.call("Addons.GetAddonDetails", {"addonid": aid, "properties": ["version", "enabled", "broken"]})
        row = result.get("addon") if isinstance(result, dict) else None
        if (not isinstance(row, dict) or row.get("addonid") != aid or not isinstance(row.get("version"), str)
                or type(row.get("enabled")) is not bool or type(row.get("broken")) is not bool):
            raise HelperError("rpc_response_invalid")
        if row["version"] != version or row["enabled"] is not True or row["broken"] is not False:
            raise HelperError("addon_view_mismatch", addon_id=aid)
        packages[aid] = {"version": version, "enabled": True, "broken": False}
    if settings() != before_settings or journal() != original_journal:
        raise HelperError("af3_health_refused", reason="state_changed")
    final_identity = identify(services, require="running")
    final = verify_source()
    if final_identity.pid != identity.pid:
        raise HelperError("listener_pid_mismatch", port=8080)
    if not final["installed_equals_manifest"] or (
        _zip_source is None and not final["installed_equals_candidate"]
    ) or _platform_invocation_snapshot(target, manifest) != witness:
        raise HelperError("platform_source_changed")
    return {"ok": True, "command": "af3-health-zip" if _zip_source else "af3-health",
        "candidate_commit": manifest["candidate"]["commit"],
        **({"zip_binding": _zip_source.receipt()} if _zip_source else {}),
        "manifest_sha256": manifest_sha256, "authenticated": True, "listener_pid_verified": True,
        "identity": final_identity.report(), "git_binding": final["git_binding"],
        "original_package_source_integrity": historical,
        "native_registration_health": {"status": "PASS", "packages": packages},
        "platform_check": platform["result"]["platform_check"], "settings": before_settings,
        "executable_cache_extras": {"trust": "UNVERIFIED", "provenance": "UNVERIFIED",
            "fresh_runtime_measurement": False, "historical_pyc_files": 76, "historical_cache_directories": 13},
        "original_provisioning": {"status": "FAIL", "completion": "INCOMPLETE", "journal_unchanged": True,
            "journal_sha256": _AF3_HEALTH_JOURNAL_SHA, "records": 35, "complete_records": 0},
        "qualification": "not_qualified", "full_profile_preservation": "UNVERIFIED",
        "auto_keep_authorized": False,
        "inspection_rpc_requests": client.requests_sent,
        "platform_diagnostic": {"freshness": platform["freshness"], "invocation": platform["invocation"]}}


def run_quit(
    services: "Services", *, rpc: Mapping[str, Any], timeout: float,
) -> Dict[str, Any]:
    """Quit the one verified Test.app gracefully and prove that it stopped.

    Only ``Application.Quit`` is sent, so Kodi runs its normal shutdown and
    persists global settings. There is deliberately no signal, no escalation
    and no external process control: if Kodi refuses or does not exit before
    the deadline the command fails closed and leaves the process alone. A
    forced termination is an external emergency action and is never graceful
    qualification evidence.
    """
    identity = identify(services, require="running")
    host = validate_loopback_host(rpc.get("host", DEFAULT_RPC_HOST))
    if "port" not in rpc:
        raise HelperError("rpc_port_invalid")
    port = validate_port(rpc["port"])
    username = rpc.get("username", DEFAULT_RPC_USERNAME)
    if identity.pid is None:
        raise HelperError("test_app_not_running")
    client = RpcClient(services, identity.pid, host, port, username)
    if client.call("JSONRPC.Ping", {}) != "pong":
        raise HelperError("rpc_response_invalid")
    try:
        accepted = client.call("Application.Quit", {})
    except HelperError as exc:
        if exc.code == "rpc_error":
            raise HelperError("kodi_quit_rejected", **exc.detail) from None
        raise
    if accepted != "OK":
        raise HelperError("kodi_quit_rejected")
    deadline = services.clock.monotonic() + timeout
    polls = 0
    while True:
        try:
            after = identify(services, require="not_running")
            break
        except HelperError as exc:
            if exc.code not in _QUIT_PENDING_CODES:
                raise
            pending = exc.code
        if services.clock.monotonic() >= deadline:
            raise HelperError("kodi_quit_timeout", last_observation=pending, polls=polls)
        polls += 1
        services.clock.sleep(POLL_INTERVAL_SECONDS)
    return {
        "command": "quit",
        "graceful": True,
        "identity_after": after.report(),
        "identity_before": identity.report(),
        "invocation": {
            "authenticated": client.authenticated,
            "listener_pid_verified": True,
            "method": "Application.Quit",
            "rpc_host": host,
            "rpc_port": port,
            "rpc_requests": client.requests_sent,
            "test_app_pid": identity.pid,
        },
        "ok": True,
        "shutdown": {
            "accepted": True,
            "exited": True,
            "forced_termination": False,
            "polls": polls,
        },
    }


# ---------------------------------------------------------------------------
# snapshot: read-only, secret-blind census of the portable data
# ---------------------------------------------------------------------------

# Explicit denylist of private raw data. Matching is lexical and case-insensitive
# because APFS is; nothing under these locations is ever opened or stat'ed.
DENIED_ADDON_DATA_IDS = frozenset({"plugin.video.redlight"})
DENIED_BM_SUBDIRS = frozenset({"private_overlays"})
BM_DATA_READ_FILES = frozenset({
    "frozen_install_transaction.json",
    "frozen_install_transaction.lock",
    "restart_transaction.json",
    "restart_transaction.lock",
    RESULT_FILENAME,
})
_ADDONS_DB_RE = re.compile(r"Addons[0-9]{1,4}\.db")
_SKIN_RE = re.compile(r"[A-Za-z0-9_.\-]{1,100}")
_POLICY_BY_VALUE = {"0": "AUTOMATIC", "1": "NOTIFY_ONLY", "2": "NEVER_CHECK"}


class ReadGuard:
    """Every snapshot read passes through here: denylist first, then allowlist."""

    def __init__(self, target: TestAppTarget) -> None:
        self._target = target
        self.refused = 0

    def _denied(self, path: Path) -> bool:
        folded = _folded_abspath(path)
        base = _folded_abspath(self._target.addon_data_dir) + os.sep
        if not folded.startswith(base):
            return False
        parts = folded[len(base):].split(os.sep)
        if parts[0] in {item.casefold() for item in DENIED_ADDON_DATA_IDS}:
            return True
        return (
            parts[0] == BUILD_MANAGER_ID.casefold()
            and len(parts) > 1
            and parts[1] in {item.casefold() for item in DENIED_BM_SUBDIRS}
        )

    def _allowed(self, path: Path) -> bool:
        target = self._target
        normalized = Path(os.path.normpath(os.path.abspath(os.fspath(path))))
        parent, name = normalized.parent, normalized.name
        if parent.parent == target.addons_dir and name == "addon.xml":
            return _ADDON_ID_RE.fullmatch(parent.name) is not None
        if normalized == target.userdata_dir / "guisettings.xml":
            return True
        if parent == target.userdata_dir / "Database":
            return _ADDONS_DB_RE.fullmatch(name) is not None
        if normalized in (target.build_library_registry, target.build_library_selection):
            return True
        return parent == target.bm_data_dir and name in BM_DATA_READ_FILES

    def require(self, path: Path) -> Path:
        if self._denied(path):
            self.refused += 1
            raise HelperError("private_path_denied")
        if not self._allowed(path):
            self.refused += 1
            raise HelperError("read_not_allowlisted")
        try:
            self._target.require_chain(Path(os.path.abspath(os.fspath(path))).parent)
        except HelperError:
            self.refused += 1
            raise
        return path


def extract_settings(data: bytes, wanted: Iterable[str]) -> Dict[str, Optional[str]]:
    """Return only the wanted ``<setting id=...>`` values from guisettings.xml.

    The document is parsed in a streaming fashion and every other setting
    (which may include credentials) is discarded unread; DTDs are refused.
    """
    if len(data) > MAX_XML_BYTES or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("unsafe xml")
    wanted_ids = set(wanted)
    counts: Dict[str, int] = {}
    values: Dict[str, Optional[str]] = {}
    for _event, element in ET.iterparse(io.BytesIO(data), events=("end",)):
        if element.tag == "setting":
            setting_id = element.get("id")
            if setting_id in wanted_ids:
                counts[setting_id] = counts.get(setting_id, 0) + 1
                values[setting_id] = (element.text or "").strip()
        element.clear()
    return {key: (values.get(key) if counts.get(key) == 1 else None) for key in wanted_ids}


def read_guisettings(target: TestAppTarget, guard: ReadGuard) -> Dict[str, Any]:
    path = guard.require(target.userdata_dir / "guisettings.xml")
    report: Dict[str, Any] = {
        "active_skin": None, "present": False, "readable": False,
        "source": "guisettings.xml", "updater_policy": None,
    }
    try:
        raw = read_regular_file(path, MAX_XML_BYTES)
    except FsProblem as exc:
        report["present"] = exc.kind != "absent"
        return report
    report["present"] = True
    try:
        values = extract_settings(raw.data, ("general.addonupdates", "lookandfeel.skin"))
    except (ET.ParseError, ValueError):
        return report
    report["readable"] = True
    report["updater_policy"] = _POLICY_BY_VALUE.get(values.get("general.addonupdates") or "")
    skin = values.get("lookandfeel.skin")
    report["active_skin"] = skin if skin is not None and _SKIN_RE.fullmatch(skin) else None
    return report


def read_enabled_map(target: TestAppTarget, guard: ReadGuard) -> Optional[Dict[str, bool]]:
    """Enabled flags from Kodi's add-on database, opened read-only/immutable."""
    database_dir = target.userdata_dir / "Database"
    try:
        lstat_real_dir(database_dir)
        names = [entry.name for entry in os.scandir(database_dir) if _ADDONS_DB_RE.fullmatch(entry.name)]
    except (FsProblem, OSError):
        return None
    if not names:
        return None
    newest = max(names, key=lambda name: int(name[6:-3]))
    path = guard.require(database_dir / newest)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        uri = "file:" + urllib.parse.quote(os.fspath(path)) + "?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            connection.execute("PRAGMA query_only = 1")
            rows = connection.execute("SELECT addonID, enabled FROM installed LIMIT 10000").fetchall()
        finally:
            connection.close()
    except (sqlite3.Error, OSError):
        return None
    return {str(addon_id): bool(enabled) for addon_id, enabled in rows if isinstance(addon_id, str)}


# Opt-in API only: normal snapshots deliberately do not invoke these witnesses.
_PUBLIC_WITNESS_SETTINGS = frozenset({"general.addonupdates", "lookandfeel.skin"})
_PUBLIC_WITNESS_CONTAINERS = frozenset({
    "audio", "defaultaudiosettings", "defaultgamesettings", "defaultvideosettings",
    "general", "mymusic", "myvideos", "resolutions", "viewstates",
})
_WITNESS_SCHEMA = "bm-public-preservation-v1"


def _witness_read(target: TestAppTarget, guard: ReadGuard, path: Path, limit: int) -> bytes:
    """Read through pinned no-follow directory descriptors, never SQLite source writes.

    Reject sidecars rather than silently omitting committed WAL records. Callers
    must separately establish a stopped, quiescent target for live admission.
    """
    guard.require(path)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parent.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        if path.suffix == ".db":
            names = [n for n in os.listdir(fd) if _ADDONS_DB_RE.fullmatch(n)]
            if not names or max(names, key=lambda n: int(n[6:-3])) != "Addons33.db":
                raise ValueError("unsupported database generation")
            for suffix in ("-wal", "-shm", "-journal"):
                try:
                    os.stat(path.name + suffix, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise ValueError("sidecar present")
        source = os.open(path.name, _read_flags(), dir_fd=fd)
        try:
            before = os.fstat(source)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
                raise ValueError("unsupported file")
            chunks = []
            total = 0
            while total <= limit:
                chunk = os.read(source, min(65536, limit + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            after = os.fstat(source)
            linked = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            stable = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            if (stable(before) != stable(after) or total != before.st_size
                    or (linked.st_dev, linked.st_ino) != (before.st_dev, before.st_ino)):
                raise ValueError("unstable file")
            return b"".join(chunks)
        finally:
            os.close(source)
    finally:
        os.close(fd)


def public_database_witness(target: TestAppTarget, guard: ReadGuard) -> Dict[str, Any]:
    """Bounded Addons33 installed identity/enabled projection; all other fields UNKNOWN.

    A disposable copy avoids SQLite opening source paths or creating sidecars.
    No SQL, diagnostics, arbitrary row contents or byte hashes are emitted.
    """
    report: Dict[str, Any] = {
        "source": "Addons33.db", "scope": "installed.addonID,enabled",
        "status": "UNKNOWN", "integrity": "UNKNOWN", "schema": "UNKNOWN",
        "other_fields": "UNKNOWN", "entries": [], "count": 0,
    }
    projection = report
    scratch = copy_path = None
    raw_copy = "NOT_CREATED"
    temporary_cleanup = "NOT_CREATED"
    finalization_failed = False
    try:
        raw = _witness_read(target, guard, target.userdata_dir / "Database" / "Addons33.db", 32 << 20)
        # Keep ownership until explicit cleanup has completed; do not return
        # an optimistic projection through a context manager's failing exit.
        scratch = tempfile.TemporaryDirectory(prefix="bm-public-witness-")
        copy_path = Path(scratch.name) / "database.db"
        raw_copy = "MAY_REMAIN"
        with copy_path.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
        projection = _project_public_database(copy_path, report)
    except (HelperError, FsProblem, OSError, ValueError, sqlite3.Error):
        pass
    finally:
        if copy_path is not None:
            # Also remove partial copies after open/write/query/close failures.
            # At most two attempts, restricted to this task-owned exact file.
            for _attempt in range(2):
                try:
                    copy_path.unlink(missing_ok=True)
                    raw_copy = "REMOVED"
                    break
                except OSError:
                    finalization_failed = True
        if scratch is not None:
            try:
                scratch.cleanup()
                temporary_cleanup = "COMPLETE"
                raw_copy = "REMOVED"
            except OSError:
                temporary_cleanup = "FAILED"
                finalization_failed = True
    if finalization_failed:
        return {**report, "temporary_cleanup": temporary_cleanup,
                "raw_copy": raw_copy, "live_admission": "PROHIBITED"}
    # KNOWN is publishable only after connection close AND copy cleanup.
    return projection


def _project_public_database(path: Path, report: Dict[str, Any]) -> Dict[str, Any]:
    """Borrow a private copy; its caller must remove it before publishing KNOWN.

    Keep it linked through queries and close: native proxy discovery can make
    immutable reads of an already-unlinked copy fail on this macOS runtime.
    Both owning callers gate publication on their subsequent cleanup.
    """
    candidate = dict(report)
    try:
        uri = "file:" + urllib.parse.quote(os.fspath(path)) + "?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            connection.execute("PRAGMA query_only = 1")
            connection.execute("PRAGMA trusted_schema = OFF")
            budget = [0]
            def bounded() -> int:
                budget[0] += 1
                return int(budget[0] > 20000)
            connection.set_progress_handler(bounded, 1000)
            if connection.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
                return candidate
            candidate["integrity"] = "READABLE_AND_VALID"
            columns = connection.execute("PRAGMA table_info(installed)").fetchall()
            expected = [("id", "INTEGER"), ("addonID", "TEXT"), ("enabled", "BOOLEAN"),
                        ("installDate", "TEXT"), ("lastUpdated", "TEXT"), ("lastUsed", "TEXT"),
                        ("origin", "TEXT"), ("disabledReason", "INTEGER")]
            kind = connection.execute(
                "SELECT type FROM sqlite_master WHERE name = 'installed' LIMIT 2").fetchall()
            if kind != [("table",)] or [(r[1], r[2].upper()) for r in columns] != expected:
                return candidate
            candidate["schema"] = "Addons33-installed-v1"
            rows = connection.execute("SELECT addonID, enabled FROM installed LIMIT 10001").fetchall()
            entries = {}
            if len(rows) > 10000:
                return candidate
            for addon_id, enabled in rows:
                if (not isinstance(addon_id, str) or not _ADDON_ID_RE.fullmatch(addon_id)
                        or addon_id in entries or type(enabled) is not int or enabled not in (0, 1)):
                    return candidate
                entries[addon_id] = bool(enabled)
            candidate.update(status="KNOWN", count=len(entries), entries=[
                {"id": key, "enabled": entries[key]} for key in sorted(entries)])
        finally:
            connection.close()
    except (HelperError, FsProblem, OSError, ValueError, sqlite3.Error):
        return dict(report)
    return candidate


def public_settings_witness(target: TestAppTarget, guard: ReadGuard,
                            sentinels: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Only two approved public settings; sentinel expectations are never emitted.

    Sentinels use those same keys, not an expansion of the XML/path allowlist.
    Missing, duplicate, nested or invalid values cannot become a known witness.
    """
    report: Dict[str, Any] = {"source": "guisettings.xml", "scope": sorted(_PUBLIC_WITNESS_SETTINGS),
                              "status": "UNKNOWN", "settings": {}, "sentinels": {}}
    try:
        expected = dict(sentinels or {})
        if set(expected) - _PUBLIC_WITNESS_SETTINGS:
            return report
        raw = _witness_read(target, guard, target.userdata_dir / "guisettings.xml", MAX_XML_BYTES)
        # Require UTF-8 before the existing DTD/entity check (also rejects UTF-16 tricks).
        raw.decode("utf-8")
        if b"\x00" in raw:
            return report
        values = extract_settings(raw, _PUBLIC_WITNESS_SETTINGS)
        root = ET.fromstring(raw)
        if root.tag != "settings":
            return report
        containers = set()
        for child in root:
            if child.tag == "setting":
                if list(child):
                    return report
            elif child.tag not in _PUBLIC_WITNESS_CONTAINERS or child.tag in containers:
                return report
            else:
                containers.add(child.tag)
        # Container values remain outside the witness. Traverse structure only;
        # reject settings below the root and bound depth without recursion.
        pending = [(child, 1) for child in root]
        while pending:
            element, depth = pending.pop()
            if depth > 4 or (element.tag == "setting" and depth != 1):
                return report
            pending.extend((child, depth + 1) for child in element)
        for key in _PUBLIC_WITNESS_SETTINGS:
            if sum(e.get("id") == key for e in root) != 1:
                return report
        policy = _POLICY_BY_VALUE.get(values["general.addonupdates"])
        skin = values["lookandfeel.skin"]
        if policy is None or skin not in ("skin.estuary", "skin.arctic.fuse.3"):
            return report
        report.update(status="KNOWN", settings={"updater_policy": policy, "active_skin": skin},
                      sentinels={key: values[key] == expected[key] for key in sorted(expected)})
    except (HelperError, FsProblem, OSError, ValueError, ET.ParseError):
        pass
    return report


def public_preservation_witness(target: TestAppTarget,
                                sentinels: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Explicit opt-in, read-only API. Does not establish process quiescence.

    This scope cannot prove preservation of arbitrary settings/records. Textures,
    skin/keyboard settings, credentials and private overlays remain UNKNOWN.
    """
    guard = ReadGuard(target)
    return {"schema": _WITNESS_SCHEMA,
            "database": public_database_witness(target, guard),
            "settings": public_settings_witness(target, guard, sentinels),
            "uncovered": "UNKNOWN"}


def compare_public_preservation(before: Mapping[str, Any], after: Mapping[str, Any]) -> Dict[str, Any]:
    """Compare witnesses from this API; PRESERVED applies only to named scope.

    Never classifies cache/maintenance changes; that needs independent controls.
    """
    def known(section: Any, key: str) -> bool:
        if not isinstance(section, dict) or section.get("status") != "KNOWN":
            return False
        if key == "database":
            entries = section.get("entries")
            return (section.get("schema") == "Addons33-installed-v1"
                    and section.get("integrity") == "READABLE_AND_VALID"
                    and isinstance(entries, list) and len(entries) <= 10000
                    and section.get("count") == len(entries)
                    and all(isinstance(e, dict) and isinstance(e.get("id"), str)
                            and _ADDON_ID_RE.fullmatch(e["id"]) and type(e.get("enabled")) is bool
                            for e in entries)
                    and len({e["id"] for e in entries}) == len(entries))
        values, sentinels = section.get("settings"), section.get("sentinels")
        return (isinstance(values, dict) and set(values) == {"updater_policy", "active_skin"}
                and values["updater_policy"] in _POLICY_BY_VALUE.values()
                and values["active_skin"] in ("skin.estuary", "skin.arctic.fuse.3")
                and isinstance(sentinels, dict) and not set(sentinels) - _PUBLIC_WITNESS_SETTINGS
                and all(type(v) is bool for v in sentinels.values()))

    results = {}
    for key in ("database", "settings"):
        left, right = before.get(key, {}), after.get(key, {})
        if (before.get("schema") != _WITNESS_SCHEMA or after.get("schema") != _WITNESS_SCHEMA
                or not known(left, key) or not known(right, key)):
            results[key] = "UNKNOWN"
        else:
            if key == "database":
                equal = ({e["id"]: e["enabled"] for e in left["entries"]}
                         == {e["id"]: e["enabled"] for e in right["entries"]})
            else:
                equal = (left["settings"] == right["settings"]
                         and left["sentinels"] == right["sentinels"]
                         and all(right["sentinels"].values()))
            results[key] = "PRESERVED" if equal else "CHANGED_OR_MISSING"
    overall = ("CHANGED_OR_MISSING" if "CHANGED_OR_MISSING" in results.values() else
               "UNKNOWN" if "UNKNOWN" in results.values() else "PRESERVED")
    return {"schema": _WITNESS_SCHEMA, "scope_result": overall, "comparisons": results,
            "uncovered": "UNKNOWN", "maintenance_attribution": "UNKNOWN"}


def census_addons(target: TestAppTarget, guard: ReadGuard) -> Dict[str, Any]:
    """Installed add-on ids and versions (public metadata from addon.xml only)."""
    entries: List[Dict[str, Any]] = []
    skipped_names = skipped_nondir = unreadable = id_mismatch = 0
    try:
        listing = sorted(os.scandir(target.addons_dir), key=lambda entry: entry.name)
    except OSError:
        raise HelperError("layout_missing") from None
    enabled_map = read_enabled_map(target, guard)
    for entry in listing:
        if entry.name in ("packages", "temp") or entry.name.startswith("."):
            continue
        if not _ADDON_ID_RE.fullmatch(entry.name):
            skipped_names += 1
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            unreadable += 1
            continue
        if not stat.S_ISDIR(info.st_mode):
            skipped_nondir += 1
            continue
        try:
            raw = read_regular_file(guard.require(target.addons_dir / entry.name / "addon.xml"), MAX_XML_BYTES)
            addon_id, version = parse_addon_xml(raw.data)
        except (FsProblem, ET.ParseError, ValueError):
            unreadable += 1
            continue
        if addon_id != entry.name:
            id_mismatch += 1
            continue
        entries.append({
            "enabled": None if enabled_map is None else enabled_map.get(addon_id),
            "id": addon_id,
            "version": version,
        })
    return {
        "count": len(entries),
        "enabled_state_source": "addons_db" if enabled_map is not None else "unavailable",
        "entries": entries,
        "id_mismatch": id_mismatch,
        "skipped_invalid_names": skipped_names,
        "skipped_non_directories": skipped_nondir,
        "unreadable_addon_xml": unreadable,
    }


def _load_frozen_record(value: Any) -> SimpleNamespace:
    if not isinstance(value, dict):
        raise ValueError("record")
    policy = value.get("original_update_policy")
    holds = value.get("activation_hold_ids")
    records = value.get("resolution_records")
    return SimpleNamespace(
        phase=value.get("phase"),
        lifecycle_stage=value.get("lifecycle_stage"),
        lifecycle_restart_count=value.get("lifecycle_restart_count"),
        status_code=value.get("status_code"),
        activation_hold_ids=tuple(holds) if isinstance(holds, list) else (),
        activation_hold_released=value.get("activation_hold_released"),
        updater_guard_required=value.get("updater_guard_required"),
        private_overlay_required=value.get("private_overlay_required"),
        original_update_policy=SimpleNamespace(
            name=_POLICY_BY_VALUE.get(str(policy)) if isinstance(policy, int) and not isinstance(policy, bool) else None
        ),
        resolution_records=tuple(records) if isinstance(records, list) else None,
        restart_transaction_id=value.get("restart_transaction_id"),
    )


def _load_restart_record(value: Any) -> SimpleNamespace:
    if not isinstance(value, dict):
        raise ValueError("record")
    return SimpleNamespace(
        phase=value.get("phase"),
        restart_attempt_count=value.get("restart_attempt_count"),
        status_code=value.get("status_code"),
        transaction_id=value.get("transaction_id"),
    )


def _file_size(path: Path) -> Optional[int]:
    try:
        info = os.lstat(os.fspath(path))
    except OSError:
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def census_transactions(target: TestAppTarget, guard: ReadGuard) -> Dict[str, Any]:
    """Frozen/restart transaction state via the product's bounded status reader."""
    directory = target.bm_data_dir
    paths = {name: guard.require(directory / name) for name in sorted(BM_DATA_READ_FILES - {RESULT_FILENAME})}
    status = _adapter.read_adapter_status(
        paths["frozen_install_transaction.json"],
        paths["frozen_install_transaction.lock"],
        paths["restart_transaction.json"],
        paths["restart_transaction.lock"],
        _load_frozen_record,
        _load_restart_record,
    )
    status.pop("adapter_version", None)  # describes this helper's checkout, not the install
    status["sizes"] = {
        "frozen_lock_file": _file_size(paths["frozen_install_transaction.lock"]),
        "frozen_transaction_file": _file_size(paths["frozen_install_transaction.json"]),
        "restart_lock_file": _file_size(paths["restart_transaction.lock"]),
        "restart_transaction_file": _file_size(paths["restart_transaction.json"]),
    }
    return status


def census_result_file(target: TestAppTarget, guard: ReadGuard) -> Dict[str, Any]:
    guard.require(target.result_path)
    observation = observe_result(target)
    if observation.state != "ok" or observation.read is None:
        return {"present": observation.state == "unreadable"}
    report: Dict[str, Any] = {
        "mtime_utc": iso_utc_from_ns(observation.read.st_mtime_ns),
        "present": True,
        "sha256": observation.sha256,
        "size": observation.read.st_size,
    }
    try:
        raw = json.loads(observation.read.data.decode("utf-8"))
        mode = raw.get("adapter_mode") if isinstance(raw, dict) else None
        if mode not in ADAPTER_MODES:
            raise HelperError("result_malformed", reason="mode")
        projected, withheld = project_adapter_result(mode, raw)
        report["projection"] = projected
        report["withheld"] = withheld
    except (ValueError, UnicodeDecodeError):
        report["projection_error"] = "result_malformed"
    except HelperError as exc:
        report["projection_error"] = exc.code
    return report


# Public v1 state only; deliberately independent of the product import graph.
MAX_LIBRARY_STATE_BYTES = 1024 * 1024
_LIBRARY_ENTRY_RE = re.compile(r"[0-9a-f]{64}")
_LIBRARY_PROFILE_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")


def _library_read_at(fd: int, name: str) -> Optional[bytes]:
    """Read a bounded regular leaf relative to a pinned, no-follow directory."""
    try:
        before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_LIBRARY_STATE_BYTES:
        raise ValueError()
    leaf = os.open(name, _read_flags(), dir_fd=fd)
    try:
        opened = os.fstat(leaf)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError()
        chunks = []
        total = 0
        while True:
            chunk = os.read(leaf, min(65536, MAX_LIBRARY_STATE_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_LIBRARY_STATE_BYTES:
                raise ValueError()
        after = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                opened.st_dev, opened.st_ino, total, opened.st_mtime_ns):
            raise ValueError()
        return b"".join(chunks)
    finally:
        os.close(leaf)


def census_build_library(target: TestAppTarget, guard: ReadGuard) -> Dict[str, Any]:
    registry = {"file_present": False, "sha256": None, "size": None,
                "entry_count": 0, "entry_ids": []}
    selection = {"file_present": False, "selected": False, "sha256": None,
                 "size": None, "entry_id": None, "device_profile_id": None}
    result = {"root_present": False, "registry": registry, "selection": selection}
    fd = None
    try:
        # Pin every ancestor, so replacement cannot redirect reads to a decoy.
        fd = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in target.build_library_dir.parts[1:]:
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except FileNotFoundError:
                target.require_chain(target.build_library_dir)
                return result
            os.close(fd)
            fd = child
        result["root_present"] = True
        registry_raw = _library_read_at(fd, guard.require(target.build_library_registry).name)
        selection_raw = _library_read_at(fd, guard.require(target.build_library_selection).name)
        target.require_chain(target.build_library_dir)
        current = os.lstat(target.build_library_dir)
        pinned = os.fstat(fd)
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise ValueError()
        entries = {}
        for projection, raw in ((registry, registry_raw), (selection, selection_raw)):
            if raw is not None:
                projection.update(file_present=True, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
        if registry_raw is not None:
            raw = parse_json_strict(registry_raw)
            if not isinstance(raw, dict) or set(raw) != {"schema_version", "entries"} or type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
                raise ValueError()
            entries = raw["entries"]
            if not isinstance(entries, dict):
                raise ValueError()
            for key, metadata in entries.items():
                if not _LIBRARY_ENTRY_RE.fullmatch(key) or not isinstance(metadata, dict) or set(metadata) != {"build_id", "build_version", "display_name", "device_profiles"}:
                    raise ValueError()
                if any(not isinstance(metadata[k], str) for k in ("build_id", "build_version", "display_name")) or not isinstance(metadata["device_profiles"], list) or any(not isinstance(p, str) for p in metadata["device_profiles"]):
                    raise ValueError()
            registry.update(entry_count=len(entries), entry_ids=sorted(entries))
        if selection_raw is not None:
            raw = parse_json_strict(selection_raw)
            if raw is not None:
                if not isinstance(raw, dict) or set(raw) != {"schema_version", "entry_id", "device_profile_id"} or type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
                    raise ValueError()
                key, profile = raw["entry_id"], raw["device_profile_id"]
                if not isinstance(key, str) or not _LIBRARY_ENTRY_RE.fullmatch(key) or not isinstance(profile, str) or key not in entries or profile not in entries[key]["device_profiles"]:
                    raise ValueError()
                # A narrow identifier grammar excludes paths and arbitrary text.
                projected = profile if _LIBRARY_PROFILE_RE.fullmatch(profile) else "<unsafe:" + hashlib.sha256(profile.encode("utf-8", "surrogatepass")).hexdigest()[:12] + ">"
                selection.update(selected=True, entry_id=key, device_profile_id=projected)
        return result
    except (OSError, ValueError, TypeError, RecursionError, HelperError, FsProblem):
        raise HelperError("build_library_state_invalid") from None
    finally:
        if fd is not None:
            os.close(fd)


def run_snapshot(
    services: "Services",
    *,
    manifest: Optional[Mapping[str, Any]],
    manifest_sha256: Optional[str],
    git_repo: Optional[Path],
    library_baseline: bool = False,
) -> Dict[str, Any]:
    """One sanitized census; touches only allowlisted portable-data locations."""
    target = services.target
    identity = identify(services, require="not_running") if library_baseline else identify(services)
    if not (identity.bundle.portable_data_present and identity.bundle.addons_dir_present
            and identity.bundle.userdata_dir_present):
        raise HelperError("layout_missing")
    guard = ReadGuard(target)
    addons = census_addons(target, guard)
    versions = {entry["id"]: entry["version"] for entry in addons["entries"]}
    payload: Dict[str, Any] = {
        "adapter_result_file": census_result_file(target, guard),
        "build_manager": {
            "installed": BUILD_MANAGER_ID in versions, "version": versions.get(BUILD_MANAGER_ID),
        },
        "command": "snapshot",
        "driver": {"installed": DRIVER_ID in versions, "version": versions.get(DRIVER_ID)},
        "identity": identity.report(),
        "installed_addons": addons,
        "ok": True,
        "private_data": {
            "denied_addon_data_ids": sorted(DENIED_ADDON_DATA_IDS),
            "denylist_enforced": True,
        },
        "settings": read_guisettings(target, guard),
        "stage_manifest": None,
        "transactions": census_transactions(target, guard),
    }
    if manifest is not None:
        payload["stage_manifest"] = {
            "build_manager_version": manifest["build_manager"]["addon_version"],
            "candidate_commit": manifest["candidate"]["commit"],
            "configuration_fingerprint": manifest["configuration_fingerprint"],
            "created_utc": manifest["created_utc"],
            "driver_adapter_version": manifest["driver"]["adapter_version"],
            "driver_tree_sha256": manifest["driver"]["tree_sha256"],
            "manifest_sha256": manifest_sha256,
        }
        payload["stage_verification"] = verify_installed(services, manifest, git_repo=git_repo)
    if library_baseline:
        first = census_build_library(target, guard)
        second = census_build_library(target, guard)
        if first != second:
            raise HelperError("build_library_state_changed")
        # Each census closes its own descriptors. Re-prove stopped immediately
        # before returning; external host writers are excluded by contract.
        identify(services, require="not_running")
        payload["build_library"] = second
    return payload


# ---------------------------------------------------------------------------
# Services (injectable for tests) and the command line
# ---------------------------------------------------------------------------

def default_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


@dataclass
class Services:
    """Everything with side effects, so the unit tests can substitute fakes."""

    target: TestAppTarget
    process_lister: Any
    listener_lookup: Callable[[int], Set[int]]
    pid_alive: Callable[[int], bool]
    clock: Any
    password_prompt: Callable[[str], str]
    transport: Any
    git_exe: Optional[str]
    git_runner: Callable[..., Any]
    build_runner: Callable[..., Any]
    python_exe: str
    tmp_root: Optional[Path]
    repo_default: Path
    stdout: Any
    secrets: SecretRegistry

    @classmethod
    def production(cls) -> "Services":
        """The only production wiring: the hard-coded authorized target."""
        return cls(
            target=TestAppTarget.authorized(),
            process_lister=PsProcessLister(),
            listener_lookup=lsof_listener_pids,
            pid_alive=default_pid_alive,
            clock=SystemClock(),
            password_prompt=interactive_password_prompt,
            transport=HttpTransport(),
            git_exe=find_git(),
            git_runner=subprocess.run,
            build_runner=subprocess.run,
            python_exe=sys.executable,
            tmp_root=Path("/private/tmp"),
            repo_default=PROJECT,
            stdout=sys.stdout,
            secrets=SecretRegistry(),
        )


class _Parser(argparse.ArgumentParser):
    """Never echoes user input; usage errors become a fixed error code."""

    def error(self, message: str) -> NoReturn:
        raise HelperError("argument_invalid")


def _add_output(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", help="also write the JSON here (never overwrites)")


def _add_rpc_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", help="machine-local JSON config (rpc section)")
    parser.add_argument("--rpc-host", help="loopback IP literal (default 127.0.0.1)")
    parser.add_argument("--rpc-port", type=int)
    parser.add_argument("--rpc-user", help="web interface user name (never the password)")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=HELPER_NAME, description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    identify_parser = commands.add_parser("identify", help="read-only Test.app identity")
    _add_output(identify_parser)

    stage_parser = commands.add_parser("stage", help="install an exact Git-pinned candidate")
    stage_parser.add_argument("--candidate", required=True, help="full commit id (40 or 64 hex)")
    stage_parser.add_argument("--config", required=True, help="machine-local JSON config")
    stage_parser.add_argument("--evidence-dir", help="existing directory for the manifest and backups")
    stage_parser.add_argument("--repo", help="repository holding the candidate (default: this checkout)")
    stage_parser.add_argument("--create-addons-dir", action="store_true",
                              help="create the empty add-ons directory of a freshly bootstrapped profile")
    stage_parser.add_argument("--dry-run", action="store_true", help="build and report; change nothing")
    _add_output(stage_parser)

    verify_parser = commands.add_parser("verify", help="prove installed trees equal the manifest")
    verify_parser.add_argument("--manifest", required=True)
    verify_parser.add_argument("--repo")
    verify_parser.add_argument("--no-git-binding", action="store_true", help="weaker: skip the Git check")
    _add_output(verify_parser)

    run_parser = commands.add_parser("run", help="trigger the BM-023A adapter over loopback RPC")
    run_parser.add_argument("mode", choices=ADAPTER_MODES)
    run_parser.add_argument("--manifest", required=True)
    _add_rpc_arguments(run_parser)
    run_parser.add_argument("--rpc-transport", choices=("http", "tcp"), default="http",
                            help="TCP is fixed to 127.0.0.1:9090 and platform_check only")
    run_parser.add_argument("--timeout", type=float, help="seconds to wait for the fresh result")
    run_parser.add_argument("--repo")
    run_parser.add_argument("--no-git-binding", action="store_true", help="weaker: skip the Git check")
    _add_output(run_parser)

    for command in ("platform-preflight", "platform-adapter-state"):
        control = commands.add_parser(command, help="Git-bound local PID-bound TCP diagnostic control")
        control.add_argument("--manifest", required=True)
        control.add_argument("--repo")
        control.add_argument("--rpc-transport", choices=("tcp",), required=True)
        control.add_argument("--rpc-host", default="127.0.0.1")
        control.add_argument("--rpc-port", type=int, default=9090)
        if command == "platform-adapter-state":
            control.add_argument("--expected-enabled", choices=("true", "false"), required=True)
            control.add_argument("--enabled", choices=("true", "false"), required=True)
        _add_output(control)

    health = commands.add_parser("af3-health", help="read-only native health of the pinned existing AF3 set")
    health.add_argument("--manifest", required=True)
    health.add_argument("--repo")
    _add_rpc_arguments(health)
    health.add_argument("--rpc-transport", choices=("http",), default="http")
    _add_output(health)

    zip_health = commands.add_parser("af3-health-zip", help="native health of the pinned AF3 release ZIP")
    zip_health.add_argument("--repo")
    _add_rpc_arguments(zip_health)
    _add_output(zip_health)
    prepare_zip = commands.add_parser("af3-prepare-zip", help="generate an isolated ZIP-bound adapter candidate")
    prepare_zip.add_argument("--repo")
    prepare_zip.add_argument("--candidate-zip", required=True)
    _add_output(prepare_zip)

    verify_zip = commands.add_parser("af3-verify-zip", help="verify the stopped ZIP and adapter installation")
    verify_zip.add_argument("--repo")
    _add_output(verify_zip)

    quit_parser = commands.add_parser("quit", help="gracefully quit the Test.app over loopback RPC")
    _add_rpc_arguments(quit_parser)
    quit_parser.add_argument("--timeout", type=float, help="seconds to wait for the process to exit")
    _add_output(quit_parser)

    snapshot_parser = commands.add_parser("snapshot", help="read-only secret-blind census")
    snapshot_parser.add_argument("--library-baseline", action="store_true",
                                 help="include public library baseline; requires stopped Test.app and no host writer")
    snapshot_parser.add_argument("--manifest")
    snapshot_parser.add_argument("--repo")
    snapshot_parser.add_argument("--no-git-binding", action="store_true", help="weaker: skip the Git check")
    _add_output(snapshot_parser)
    return parser


_USAGE_CODES = frozenset({
    "argument_invalid", "argument_path_invalid", "argument_path_forbidden",
    "argument_path_inside_test_app", "argument_path_symlink", "argument_path_not_found",
    "config_unreadable", "config_unsafe_permissions", "config_invalid",
    "config_credential_field", "config_missing_section", "output_exists",
    "evidence_dir_invalid", "rpc_config_invalid", "rpc_host_not_loopback", "rpc_port_invalid",
})


def _error_payload(command: Optional[str], error: HelperError) -> Dict[str, Any]:
    return {
        "command": command,
        "error": {"code": error.code, "detail": error.detail},
        "ok": False,
    }


def _finalize(payload: Dict[str, Any]) -> Dict[str, Any]:
    payload = dict(payload)
    payload["schema"] = OUTPUT_SCHEMA
    payload["tool"] = tool_identity()
    return payload


def _validated_output(args: argparse.Namespace, services: Services) -> Optional[Path]:
    raw = getattr(args, "output", None)
    if raw is None:
        return None
    path = check_cli_path(raw, services)
    try:
        lstat_real_dir(path.parent)
    except FsProblem:
        raise HelperError("argument_path_not_found") from None
    try:
        os.lstat(os.fspath(path))
    except FileNotFoundError:
        return path
    except OSError:
        raise HelperError("output_exists") from None
    raise HelperError("output_exists")


def _git_repo(args: argparse.Namespace, services: Services) -> Optional[Path]:
    if getattr(args, "no_git_binding", False):
        return None
    return check_cli_path(args.repo or services.repo_default, services)


def _merge_rpc(config_rpc: Mapping[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    rpc = dict(config_rpc)
    if args.rpc_host is not None:
        rpc["host"] = validate_loopback_host(args.rpc_host)
    if args.rpc_port is not None:
        rpc["port"] = validate_port(args.rpc_port)
    if args.rpc_user is not None:
        if not _USERNAME_RE.fullmatch(args.rpc_user):
            raise HelperError("rpc_config_invalid")
        rpc["username"] = args.rpc_user
    return rpc


def _dispatch(args: argparse.Namespace, services: Services) -> Tuple[Dict[str, Any], int]:
    command = args.command
    if command == "identify":
        identity = identify(services)
        return {"command": "identify", "ok": True, **identity.report()}, EXIT_OK
    if command == "stage":
        config = load_config(Path(args.config), services)
        repo = check_cli_path(args.repo or services.repo_default, services)
        evidence = check_cli_path(args.evidence_dir, services) if args.evidence_dir else None
        payload = run_stage(
            services,
            candidate_id=args.candidate,
            config=config,
            repo=repo,
            evidence_dir=evidence,
            dry_run=args.dry_run,
            create_addons_dir=args.create_addons_dir,
        )
        return payload, EXIT_OK
    if command == "verify":
        manifest, manifest_sha = load_manifest(args.manifest, services)
        git_repo = _git_repo(args, services)
        identity = identify(services)
        verification = verify_installed(services, manifest, git_repo=git_repo)
        ok = verification["installed_equals_manifest"] and (
            git_repo is None or verification["installed_equals_candidate"]
        )
        payload = {
            "candidate_commit": manifest["candidate"]["commit"],
            "command": "verify",
            "identity": identity.report(),
            "manifest_sha256": manifest_sha,
            "ok": ok,
            **verification,
        }
        return payload, EXIT_OK if ok else EXIT_FAILED
    if command == "run":
        manifest, manifest_sha = load_manifest(args.manifest, services)
        config_rpc: Dict[str, Any] = {}
        if args.config:
            config_rpc = load_config(Path(args.config), services)["rpc"]
        rpc = _merge_rpc(config_rpc, args)
        timeout = args.timeout if args.timeout is not None else DEFAULT_TIMEOUTS[args.mode]
        if not 1 <= timeout <= 7200:
            raise HelperError("argument_invalid")
        payload = run_adapter(
            services,
            mode=args.mode,
            manifest=manifest,
            manifest_sha256=manifest_sha,
            rpc=rpc,
            git_repo=_git_repo(args, services),
            timeout=timeout,
            rpc_transport=args.rpc_transport,
        )
        if not payload["adapter_ok"]:
            return payload, EXIT_ADAPTER_FAILED
        return payload, EXIT_OK if payload["ok"] else EXIT_FAILED
    if command in ("af3-prepare-zip", "af3-verify-zip", "af3-health-zip"):
        repo = _git_repo(args, services)
        if command == "af3-prepare-zip":
            return prepare_af3_zip(services, repo, args.candidate_zip), EXIT_OK
        running = command == "af3-health-zip"
        identity = identify(services, require="running" if running else "not_running")
        source, _ = load_af3_zip_source(services, repo, prepare=False)
        if not running:
            source.verify(services)
            if identify(services, require="not_running") != identity:
                raise HelperError("platform_source_changed")
            return {"ok": True, "command": command, **source.receipt(),
                    "identity": identity.report(), "native_health": "unverified"}, EXIT_OK
        config_rpc = load_config(Path(args.config), services)["rpc"] if args.config else {}
        return run_af3_health(services, manifest=source.manifest,
            manifest_sha256=source.manifest_sha256, git_repo=None,
            rpc=_merge_rpc(config_rpc, args), _zip_source=source,
            _expected_pid=identity.pid), EXIT_OK
    if command == "af3-health":
        manifest, manifest_sha = load_manifest(args.manifest, services)
        config_rpc = load_config(Path(args.config), services)["rpc"] if args.config else {}
        return run_af3_health(services, manifest=manifest, manifest_sha256=manifest_sha,
            git_repo=_git_repo(args, services), rpc=_merge_rpc(config_rpc, args)), EXIT_OK
    if command in ("platform-preflight", "platform-adapter-state"):
        manifest, _ = load_manifest(args.manifest, services)
        return run_platform_control(services, manifest=manifest, git_repo=_git_repo(args, services),
            host=args.rpc_host, port=args.rpc_port,
            enabled=(args.enabled == "true") if command == "platform-adapter-state" else None,
            expected_enabled=(args.expected_enabled == "true") if command == "platform-adapter-state" else None), EXIT_OK
    if command == "quit":
        config_rpc = {}
        if args.config:
            config_rpc = load_config(Path(args.config), services)["rpc"]
        rpc = _merge_rpc(config_rpc, args)
        timeout = args.timeout if args.timeout is not None else QUIT_TIMEOUT_SECONDS
        if not 1 <= timeout <= QUIT_TIMEOUT_MAX_SECONDS:
            raise HelperError("argument_invalid")
        return run_quit(services, rpc=rpc, timeout=timeout), EXIT_OK
    if command == "snapshot":
        manifest = manifest_sha = None
        if args.manifest:
            manifest, manifest_sha = load_manifest(args.manifest, services)
        payload = run_snapshot(
            services,
            manifest=manifest,
            manifest_sha256=manifest_sha,
            git_repo=_git_repo(args, services) if manifest is not None else None,
            library_baseline=args.library_baseline,
        )
        return payload, EXIT_OK
    raise HelperError("argument_invalid")


def main(argv: Optional[Sequence[str]] = None, *, services: Optional[Services] = None) -> int:
    """Run one command; always prints one JSON document and returns an exit code."""
    active = services
    output_path: Optional[Path] = None
    command: Optional[str] = None
    try:
        args = build_parser().parse_args(argv)
        command = args.command
        if active is None:
            active = Services.production()
        output_path = _validated_output(args, active)
        payload, code = _dispatch(args, active)
    except HelperError as exc:
        payload = _error_payload(command, exc)
        code = EXIT_USAGE if exc.code in _USAGE_CODES else EXIT_FAILED
    except KeyboardInterrupt:
        payload, code = _error_payload(command, HelperError("interrupted")), EXIT_INTERRUPTED
    except Exception as exc:  # never leak exception text
        payload = _error_payload(command, HelperError("unexpected_error", exception_type=type(exc).__name__))
        code = EXIT_FAILED
    payload = _finalize(payload)
    text = canonical_json(payload)
    if active is not None and active.secrets.leaks(text):
        payload = _finalize(_error_payload(command, HelperError("output_blocked_secret_detected")))
        text, code, output_path = canonical_json(payload), EXIT_FAILED, None
    if output_path is not None:
        try:
            write_new_file_atomic(output_path, text.encode("ascii"), 0o600)
        except HelperError as exc:
            payload["output_write_error"] = exc.code
            text, code = canonical_json(payload), EXIT_FAILED
    stream = active.stdout if active is not None else sys.stdout
    stream.write(text)
    stream.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
