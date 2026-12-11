"""Build transfer: self-contained export/import packages for builds in the Build Library (0.1.7).

A package is one deterministic ZIP: ``bm-package.json`` (identity plus the size and SHA-256 of every other member),
``build/`` (the validated PUBLIC build definition, configuration packages and skin assets, laid out exactly like the
inputs ``BuildLibrary.register`` takes) and ``artifacts/<sha256>.zip`` (every exact add-on package the build refers
to). Nothing private can be in it: it is made only from the already validated public bundle and the content-addressed
artifact store, never from the private overlay store, settings or credentials.

Import never trusts a package. It is copied to a local file inside an operation-private directory held by descriptor,
the ZIP's own end record and central directory are bounded BEFORE ``zipfile`` sees it (ZIP64 is refused), every member
is bounded and hash-checked, configuration is held in memory and add-on packages go only to descriptor-anchored
staging files, the whole build is proven valid in memory, every artifact record is bound to the frozen manifest, and
only then are artifacts stored and the build registered, in that order. Nothing is installed, selected or applied.

Export (D-052 remaining corrections, then Eric's network-export decision; docs/BUILD_TRANSFER_VFS.md): a local folder
that can prove it gets descriptor-held, ``O_EXCL``, probed no-replace publication (``local_publish``). Everything else,
above all direct ``smb://``/``nfs://`` through Kodi VFS, which has no exclusive create and no no-replace rename, is
exported by the best-effort publisher with 128-bit random names, existence checks (the final name again immediately
before the rename), full verification and no deletion at all. The residual race that remains for network destinations is an accepted
product risk, not an open review item.

Resource bounds: aggregate limits are enforced from declared sizes before any artifact is buffered, and at most one
artifact (itself capped) is held in memory at a time, in both directions.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import io
import json
import os
import re
import secrets
import stat
import unicodedata
import zipfile
import zlib
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Tuple

from resources.lib.artifacts import ArtifactStore, ArtifactError, validate_addon_zip
from resources.lib.build_library import BUNDLE_LIMIT, FILE_LIMIT, BuildLibrary, LibraryConflict, LibraryError
from resources.lib.frozen import FrozenBuildManifest
from resources.lib.local_capture import LOCAL_CAPTURE_SOURCES
from resources.lib.local_publish import LocalFolder, PublishedButUnverified, PublishFailed, PublishUnsupported
from resources.lib.transfer_work import OwnedWork, WorkError
from resources.lib.zip_guard import ZipMetadataError, inspect_zip

FORMAT = "script.build.manager/build-package"
FORMAT_VERSION = 1
MANIFEST_NAME = "bm-package.json"
SUFFIX = ".buildmanager.zip"
PARTIAL_SUFFIX = ".partial"

MAX_PACKAGE_BYTES = 1536 * 1024 * 1024
MAX_MEMBERS = 4000
MAX_MEMBER_BYTES = 256 * 1024 * 1024
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024       # the ceiling validate_addon_zip itself enforces for one add-on package
MAX_IDENTICAL_SCAN = 25
MAX_TOTAL_BYTES = 2048 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_DIRECTORY_BYTES = 2 * 1024 * 1024        # central-directory bytes a package may declare (4000 members need ~0.5 MiB)
MAX_CONFIG_MEMBER_BYTES = FILE_LIMIT         # build definition / configuration members are held in memory
MAX_DEPTH = 8
MAX_RATIO = 500
CHUNK = 1024 * 1024

_SHA = re.compile(r"[0-9a-f]{64}")
_RECORD_KEYS = frozenset({"sha256", "size", "addon_id", "version", "filename", "source"})
_SEGMENT_BAD = re.compile(r"[\\:/\x00-\x1f\x7f]")


class TransferError(Exception):
    """A transfer refusal. ``code`` is one of a fixed vocabulary; the message never carries paths or content."""

    CODES = frozenset({
        "not_found", "incomplete_build", "invalid_package", "conflict", "destination_missing",
        "destination_unavailable", "write_failed", "read_failed", "too_large", "internal",
    })

    def __init__(self, code):
        if code not in self.CODES:
            code = "internal"
        super().__init__(code)
        self.code = code


# ---- names -------------------------------------------------------------------------------------------------------

def _slug(text, fallback, limit):
    out, last = [], ""
    for ch in unicodedata.normalize("NFC", str(text)):
        keep = ch if (ch.isalnum() or ch in "._+~ ") else "-"
        if keep in ("-", " ") and last in ("-", " "):
            continue
        out.append(keep)
        last = keep
    value = "".join(out).strip("-. ")[:limit].strip("-. ")
    return value or fallback


def package_filename(name, version):
    """Readable, filesystem-safe ``<build name> <version>.buildmanager.zip``."""
    return f"{_slug(name, 'Build', 60)} {_slug(version, '0', 32)}{SUFFIX}"


# ---- owned temporary storage ------------------------------------------------------------------------------------------

@contextmanager
def _work(tmp_root, prefix):
    """One operation's private, descriptor-anchored directory (``transfer_work.OwnedWork``); refusals are ``internal``.

    ``tmp_root`` must be an absolute path to a real directory (a link is refused). Nothing but what this operation
    created is ever removed, and anything not provably its own is preserved; there is no sweep of other directories."""
    owned = OwnedWork(tmp_root, prefix)
    try:
        entered = owned.__enter__()
    except WorkError:
        raise TransferError("internal") from None
    try:
        yield entered
    except WorkError:
        raise TransferError("internal") from None
    finally:
        owned.cleanup()


# ---- file system abstraction ---------------------------------------------------------------------------------------

class TransferFs:
    """What transfer needs from a folder, local or remote. Paths are plain strings; Kodi VFS in production.

    The write contract is deliberately the weakest one Kodi VFS really provides (docs/BUILD_TRANSFER_VFS.md):
    ``write_owned`` creates OR silently truncates, ``rename`` may replace an existing destination, nothing is atomic
    across calls and a partially written file is visible to others. Callers therefore only write names they chose
    with a fresh 128-bit random token, and nothing is ever deleted through it. Where a stronger primitive exists (a local folder)
    ``export_publisher`` returns it; otherwise it returns the best-effort VFS publisher."""

    def join(self, folder, name):
        return folder.rstrip("/") + "/" + name

    def isdir(self, path): raise NotImplementedError
    def exists(self, path): raise NotImplementedError
    def listdir(self, path): raise NotImplementedError          # -> (directories, files)
    def size(self, path): raise NotImplementedError             # -> int or None when unknown
    def read_chunks(self, path): raise NotImplementedError      # iterator of bytes
    def write_owned(self, path, chunks): raise NotImplementedError   # create-or-truncate ``path``; raises OSError
    def rename(self, source, destination): raise NotImplementedError  # -> bool; may replace ``destination``
    def export_publisher(self, folder): raise NotImplementedError   # -> context manager with ``publish``


_UNAVAILABLE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ESTALE, errno.ETIMEDOUT, errno.EHOSTDOWN, errno.ENETDOWN,
                          errno.ENETUNREACH, errno.ENXIO, errno.ELOOP, errno.ENAMETOOLONG})


class _LocalUnsupported(Exception):
    """Internal signal: this local folder cannot prove exclusive publication; the best-effort publisher is used."""


class LocalPublisher:
    """Exclusive, no-replace export into one local folder (``local_publish``), with transfer error codes.

    ``with publisher:`` opens the folder by descriptor and PROVES, with throw-away files, that publication in that
    folder cannot replace an existing name; a folder that cannot prove it raises ``_LocalUnsupported`` (the caller falls
    back to the best-effort publisher; nothing has been written but the probe's own throw-away files)."""

    def __init__(self, path):
        self.path, self._folder = path, None

    def __enter__(self):
        folder = LocalFolder(self.path)
        try:
            folder.__enter__()
        except PublishUnsupported:
            raise _LocalUnsupported() from None
        except OSError as exc:
            raise TransferError("destination_unavailable" if exc.errno in _UNAVAILABLE else "write_failed") from None
        self._folder = folder
        return self

    def __exit__(self, *_exc):
        if self._folder is not None:
            self._folder.__exit__(None, None, None)
            self._folder = None
        return False

    def publish(self, stem, source, digest, size):
        try:
            return self._folder.publish(stem, SUFFIX, source, digest, size)
        except (PublishFailed, PublishedButUnverified, OSError):
            raise TransferError("write_failed") from None


def _chunks_of(source, digest, size):
    """Stream the measured local package; a stream that is not exactly what was measured aborts the upload."""
    source.seek(0)
    hasher, total = hashlib.sha256(), 0
    for chunk in iter(lambda: source.read(CHUNK), b""):
        hasher.update(chunk)
        total += len(chunk)
        yield chunk
    if (hasher.hexdigest(), total) != (digest, size):
        raise OSError("local package changed after it was measured")


class BestEffortPublisher:
    """Export through whatever the file system object offers (Kodi VFS: ``smb://``, ``nfs://``, ``special://`` and
    local folders that cannot prove exclusivity).

    ACCEPTED RESIDUAL RISK (Eric's decision, D-052 network export): the VFS has no exclusive create and no no-replace
    rename, so a check cannot be made race-proof; another actor that creates exactly the 128-bit-random name this export
    chose, in the instant between its last existence check and its write or rename, could be overwritten. Everything else
    stays mandatory: names carry fresh 128-bit random tokens; the staging name is checked before it is written and the
    final name is checked again IMMEDIATELY before the rename (an occupied name is never used: another is drawn); existing
    names are never intentionally replaced; the staging name is excluded from import discovery; size and SHA-256 are
    verified after the write and again after publication; a published file that no longer verifies is left alone;
    failure is reported.

    NOTHING IS EVER DELETED here. A staging file created through the VFS (a truncating create) cannot be proved to be
    this export's own, and an incomplete ``.partial`` file left behind is harmless (never listed, never imported) while
    deleting another writer's file is not; a successful rename leaves nothing to clean up."""

    ATTEMPTS = 5

    def __init__(self, fs, folder):
        self.fs, self.folder = fs, folder

    def __enter__(self):
        try:
            if not self.fs.isdir(self.folder):
                raise TransferError("destination_unavailable")
        except TransferError:
            raise
        except Exception:
            raise TransferError("destination_unavailable") from None
        return self

    def __exit__(self, *_exc):
        return False

    def _exists(self, path):
        try:
            return self.fs.exists(path)
        except Exception:
            raise TransferError("destination_unavailable") from None

    def _free_name(self, stem, suffix):
        """A fresh 128-bit-token name that does not exist right now (best effort), or ``conflict``."""
        for _attempt in range(self.ATTEMPTS):
            name = f"{stem} ({secrets.token_hex(16)}){suffix}"
            if not self._exists(self.fs.join(self.folder, name)):
                return name
        raise TransferError("conflict")

    def publish(self, stem, source, digest, size):
        fs = self.fs
        staging = self.fs.join(self.folder, self._free_name(stem, SUFFIX + PARTIAL_SUFFIX))
        try:
            fs.write_owned(staging, _chunks_of(source, digest, size))
            if _fs_sha(fs, staging) != (digest, size):
                raise OSError("verification failed")
        except Exception:
            raise TransferError("write_failed") from None                   # the staging file is left as it is
        for _attempt in range(self.ATTEMPTS):
            name = f"{stem} ({secrets.token_hex(16)}){SUFFIX}"
            final = fs.join(self.folder, name)
            if self._exists(final):                                         # re-checked immediately before the rename
                continue
            try:
                renamed = fs.rename(staging, final)
            except Exception:
                raise TransferError("write_failed") from None
            if not renamed:
                if self._is_ours(final, digest, size):                      # an unclear rename is settled by looking
                    renamed = True
                elif self._exists(final):                                   # occupied after all: use another name
                    continue
                else:
                    raise TransferError("write_failed")
            try:
                if _fs_sha(fs, final) != (digest, size):
                    raise OSError("verification failed")
            except Exception:
                raise TransferError("write_failed") from None               # left alone: it may no longer be our file
            return name
        raise TransferError("conflict")

    def _is_ours(self, path, digest, size):
        try:
            return self.fs.exists(path) and _fs_sha(self.fs, path) == (digest, size)
        except Exception:
            return False


class _Choosing:
    """A local folder gets the strong publisher where the folder can prove it, the best-effort one where it cannot."""

    def __init__(self, fs, folder, local):
        self.fs, self.folder, self.local, self._active = fs, folder, local, None

    def __enter__(self):
        try:
            self._active = LocalPublisher(self.local).__enter__()
        except _LocalUnsupported:
            self._active = BestEffortPublisher(self.fs, self.folder).__enter__()
        return self

    def __exit__(self, *_exc):
        if self._active is not None:
            self._active.__exit__(None, None, None)
            self._active = None
        return False

    def publish(self, stem, source, digest, size):
        return self._active.publish(stem, source, digest, size)


def _local_target(folder, vfs=None):
    """``("local", path)`` for a plain absolute path (or ``special://`` that translates to one), ``("network", None)``
    for anything only Kodi's VFS can reach (``smb://``, ``nfs://``, any other URL, an untranslatable ``special://``),
    ``("invalid", None)`` for a relative path."""
    text = folder.strip()
    if text.lower().startswith("special://"):
        try:
            translated = vfs.translatePath(text) if vfs is not None else ""
        except Exception:
            translated = ""
        if isinstance(translated, str) and "://" not in translated and os.path.isabs(translated):
            return "local", translated
        return "network", None
    if "://" in text:
        return "network", None
    return ("local", text) if os.path.isabs(text) else ("invalid", None)


def choose_publisher(fs, folder, vfs=None):
    """The publisher for ``folder``: network URLs get the best-effort VFS publisher (accepted risk, see
    ``BestEffortPublisher``); local folders get exclusive no-replace publication when they can prove it."""
    kind, local = _local_target(folder, vfs)
    if kind == "network":
        return BestEffortPublisher(fs, folder)
    if kind == "local":
        return _Choosing(fs, folder, local)
    raise TransferError("destination_unavailable")


class XbmcVfsFs(TransferFs):
    """Production adapter over ``xbmcvfs``: ``special://``, ``smb://``, ``nfs://`` and plain local paths alike.

    Only what Kodi really offers is used: ``File(path, "w")`` (which truncates an existing file, never fails
    exclusively, and does not raise when the open itself fails: a failed open shows as a failed write and is caught
    by the caller's read-back), ``rename``. Nothing is ever deleted through the VFS."""

    def __init__(self, vfs=None):
        if vfs is None:
            import xbmcvfs as vfs
        self.vfs = vfs

    def isdir(self, path):
        return bool(self.vfs.exists(path.rstrip("/") + "/"))

    def exists(self, path):
        return bool(self.vfs.exists(path))

    def listdir(self, path):
        directories, files = self.vfs.listdir(path.rstrip("/") + "/")
        return list(directories), list(files)

    def size(self, path):
        try:
            value = self.vfs.Stat(path).st_size()
            return int(value) if value is not None else None
        except Exception:
            return None

    def read_chunks(self, path):
        handle = self.vfs.File(path, "r")
        try:
            while True:
                chunk = handle.readBytes(CHUNK)
                if not chunk:
                    return
                yield bytes(chunk)
        finally:
            handle.close()

    def write_owned(self, path, chunks):
        handle = self.vfs.File(path, "w")
        ok = True
        try:
            for chunk in chunks:
                ok = handle.write(bytearray(chunk)) is not False and ok
        finally:
            handle.close()
        if not ok:
            raise OSError("write failed")

    def rename(self, source, destination):
        return bool(self.vfs.rename(source, destination))

    def export_publisher(self, folder):
        return choose_publisher(self, folder, self.vfs)


class LocalFs(TransferFs):
    """Plain operating-system paths, read and written with real primitives: used by the tests and wherever Kodi's VFS
    is not needed. Writes follow the same weak contract as the VFS (truncating create, replacing rename)."""

    def isdir(self, path):
        return os.path.isdir(path)

    def exists(self, path):
        return os.path.lexists(path)

    def listdir(self, path):
        directories, files = [], []
        for name in os.listdir(path):
            (directories if os.path.isdir(os.path.join(path, name)) else files).append(name)
        return directories, files

    def size(self, path):
        try:
            return os.stat(path).st_size
        except OSError:
            return None

    def read_chunks(self, path):
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(CHUNK), b""):
                yield chunk

    def write_owned(self, path, chunks):
        with open(path, "wb") as stream:
            for chunk in chunks:
                stream.write(chunk)

    def rename(self, source, destination):
        try:
            os.rename(source, destination)
            return True
        except OSError:
            return False

    def export_publisher(self, folder):
        return choose_publisher(self, folder)


# ---- export ------------------------------------------------------------------------------------------------------

def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


_FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def _deflated_size(data):
    """Bytes ``zipfile`` would store for ``data`` deflated (same compressor and level, so the figure is exact)."""
    compressor = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    return len(compressor.compress(data)) + len(compressor.flush())


def _add(archive, name, data, *, compress=True):
    """Add one member, deterministically. A member that deflates beyond the importer's ratio limit (a valid but
    extremely compressible asset, for example a mostly blank keymap) is STORED instead: the same ``MAX_RATIO`` rule the
    importer applies to the finished archive (``_plan``) is applied here, to every member including the index."""
    info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    if compress and len(data) > max(1, _deflated_size(data)) * MAX_RATIO:
        compress = False
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    archive.writestr(info, data)


def _artifact_filename(node):
    return f"{node.addon_id}-{node.version}.zip"


def _bound_artifact(node):
    """True when the node's artifact record is internally consistent and within bounds (identity-bound fields)."""
    meta = node.artifact
    return (meta is not None and isinstance(meta.sha256, str) and _SHA.fullmatch(meta.sha256) is not None
            and type(meta.size) is int and 0 < meta.size <= MAX_ARTIFACT_BYTES
            and meta.addon_id == node.addon_id and meta.version == node.version
            and meta.filename == _artifact_filename(node) and isinstance(meta.source, str))


def _may_lack_artifact(node):
    return bool(node.system or node.platform_provided or node.is_absent_optional_dependency)


@dataclass(frozen=True)
class PackageInfo:
    name: str
    version: str
    local_copies: int
    sha256: str
    size: int


def write_package(library: BuildLibrary, store: ArtifactStore, entry_id: str, out) -> PackageInfo:
    """Write the export package for one registered build to ``out``: a new local path, or an open, empty, seekable
    binary stream (the descriptor-anchored working file in production; the caller keeps ownership of a stream).

    Raises ``TransferError`` (``not_found``, ``incomplete_build``, ``too_large``, ``write_failed``). Deterministic: the
    same build and artifacts give identical bytes.

    One validated snapshot: the build is read once (key verified, fully validated) and everything exported is taken
    from that object. Artifact metadata is bound and aggregate limits are enforced from declared sizes BEFORE any
    artifact is read; artifacts are then streamed one at a time (each read, digest-verified, validated, written, dropped)."""
    if isinstance(out, (str, os.PathLike)):
        try:
            stream = open(out, "x+b")
        except OSError:
            raise TransferError("write_failed") from None
        with stream:
            return write_package(library, store, entry_id, stream)
    try:
        bundle = library.public_bundle(entry_id)
        if _sha(_canonical(bundle)) != entry_id:                    # the snapshot itself, not the file it came from
            raise ValueError("snapshot does not match its key")
        manifest = bundle["manifest"]
        frozen = FrozenBuildManifest.from_dict(bundle["frozen"])
        identity = (manifest["build"]["id"], manifest["build"]["version"], manifest["build"]["name"])
    except Exception:
        raise TransferError("not_found") from None
    planned, local_copies = {}, 0
    for node in frozen.addons:
        meta = node.artifact
        if meta is None:
            if _may_lack_artifact(node):
                continue
            raise TransferError("incomplete_build")
        if not _bound_artifact(node) or meta.sha256 in planned:
            raise TransferError("incomplete_build")
        try:
            stored = store.get_metadata(meta.sha256)
            on_disk = os.stat(store.artifact_path(meta.sha256)).st_size
        except Exception:
            raise TransferError("incomplete_build") from None
        if (stored.sha256, stored.size, stored.addon_id, stored.version, stored.filename) != (
                meta.sha256, meta.size, node.addon_id, node.version, meta.filename) or on_disk != meta.size:
            raise TransferError("incomplete_build")
        planned[meta.sha256] = (node, meta)
        if meta.source in LOCAL_CAPTURE_SOURCES:
            local_copies += 1
    entries = {
        "build/manifest.json": _canonical(manifest),
        "build/frozen.json": _canonical(bundle["frozen"]),
    }
    try:
        for pid, material in sorted(bundle["packages"].items()):
            entries[f"build/packages/{pid}/package.json"] = _canonical(material["descriptor"])
            for name, encoded in sorted(material["sources"].items()):
                entries[f"build/packages/{pid}/{name}"] = base64.b64decode(encoded, validate=True)
    except Exception:
        raise TransferError("not_found") from None
    configuration_bytes = sum(len(d) for d in entries.values())
    artifact_bytes = sum(meta.size for _n, meta in planned.values())
    if (configuration_bytes + artifact_bytes > MAX_TOTAL_BYTES or len(entries) + len(planned) + 1 > MAX_MEMBERS
            or artifact_bytes > MAX_PACKAGE_BYTES):
        raise TransferError("too_large")                            # nothing has been buffered yet
    if configuration_bytes > BUNDLE_LIMIT or any(len(d) > MAX_CONFIG_MEMBER_BYTES for d in entries.values()):
        raise TransferError("too_large")                            # the importer holds configuration in memory
    members = {name: {"size": len(data), "sha256": _sha(data)} for name, data in entries.items()}
    for sha, (_node, meta) in planned.items():
        members[f"artifacts/{sha}.zip"] = {"size": meta.size, "sha256": sha}
    index = {
        "format": FORMAT, "format_version": FORMAT_VERSION, "entry_key": entry_id,
        "build": {"id": identity[0], "version": identity[1], "name": identity[2]},
        "members": dict(sorted(members.items())),
        "artifacts": [{"sha256": sha, "size": meta.size, "addon_id": meta.addon_id, "version": meta.version,
                       "filename": meta.filename, "source": meta.source} for sha, (_n, meta) in sorted(planned.items())],
    }
    index_bytes = _canonical(index)
    if len(index_bytes) > MAX_MANIFEST_BYTES:
        raise TransferError("too_large")                            # the importer refuses a larger index
    try:
        with zipfile.ZipFile(out, "w") as archive:
            _add(archive, MANIFEST_NAME, index_bytes)
            for name, data in sorted(entries.items()):
                _add(archive, name, data)
            for sha, (node, meta) in sorted(planned.items()):
                data = store.read_bytes(sha)                        # verifies the digest on read
                try:
                    if len(data) != meta.size:
                        raise TransferError("incomplete_build")
                    validate_addon_zip(data, expected_addon_id=node.addon_id, expected_version=node.version)
                    _add(archive, f"artifacts/{sha}.zip", data, compress=False)
                finally:
                    del data                                        # one artifact in memory at a time
    except TransferError:
        raise
    except ArtifactError:
        raise TransferError("incomplete_build") from None
    except OSError:
        raise TransferError("write_failed") from None
    try:
        digest, size = _stream_sha(out)
    except OSError:
        raise TransferError("write_failed") from None
    if size > MAX_PACKAGE_BYTES:
        raise TransferError("too_large")
    _validate_package(out)                                          # the importer's own bounds, before anything is published
    return PackageInfo(identity[2], identity[1], local_copies, digest, size)


def _stream_sha(stream):
    """SHA-256 and size of everything in ``stream`` (read from the start); the position is left at the end."""
    stream.flush()
    stream.seek(0)
    digest, total = hashlib.sha256(), 0
    for chunk in iter(lambda: stream.read(CHUNK), b""):
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def _fs_sha(fs, path):
    digest, total = hashlib.sha256(), 0
    for chunk in fs.read_chunks(path):
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


@dataclass(frozen=True)
class ExportResult:
    filename: str
    path: str
    status: str                 # "written" or "identical"
    name: str
    version: str
    local_copies: int = 0       # add-ons packaged from installed files rather than original packages


def _listed_name(item):
    text = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
    return text.rstrip("/").rsplit("/", 1)[-1]


def _find_identical(fs, folder, stem, digest, size):
    """An earlier export of exactly these bytes in ``folder`` (read-only), or None."""
    try:
        _dirs, files = fs.listdir(folder)
    except Exception:
        return None
    pattern = re.compile(re.escape(stem) + r" \([0-9a-f]{32}\)" + re.escape(SUFFIX))
    names = sorted({_listed_name(item) for item in files if pattern.fullmatch(_listed_name(item))})
    for name in names[:MAX_IDENTICAL_SCAN]:
        path = fs.join(folder, name)
        try:
            declared = fs.size(path)
            if declared is not None and declared != size:
                continue
            if _fs_sha(fs, path) == (digest, size):
                return name, path
        except Exception:
            continue
    return None


def export_build(library, store, entry_id, folder, fs: TransferFs, tmp_root) -> ExportResult:
    """Export one build into ``folder`` (local, SMB or NFS) without intentionally replacing or deleting anything.

    The package is built in an operation-private, descriptor-anchored working file. ``fs.export_publisher`` then picks
    the publication: a local folder that proves, with a probe, that a no-replace operation refuses an existing name gets
    exclusive creation and no-replace publication (``local_publish``: a foreign file is never touched, whatever races);
    every other destination, notably ``smb://`` and ``nfs://`` through Kodi VFS, gets the best-effort publisher with
    its explicitly accepted residual concurrency risk (``BestEffortPublisher``). In both, names carry a fresh 128-bit
    random token, content is verified by size and SHA-256 before and after publication, a staging file is never
    listed as a package, and the best-effort path deletes nothing (the strong local path removes only inodes it
    created). An identical earlier export is found
    by a read-only scan and reported as such."""
    if not isinstance(folder, str) or not folder.strip():
        raise TransferError("destination_missing")
    folder = folder.strip()
    try:
        publisher = fs.export_publisher(folder)
    except TransferError:
        raise
    except Exception:
        raise TransferError("destination_unavailable") from None
    with publisher:
        with _work(tmp_root, "bm-export-") as work:
            with work.create_file(("package.zip",)) as stream:
                package = write_package(library, store, entry_id, stream)
                stem = package_filename(package.name, package.version)[:-len(SUFFIX)]
                earlier = _find_identical(fs, folder, stem, package.sha256, package.size)
                if earlier is not None:
                    return ExportResult(earlier[0], earlier[1], "identical", package.name, package.version,
                                        package.local_copies)
                name = publisher.publish(stem, stream, package.sha256, package.size)
            return ExportResult(name, fs.join(folder, name), "written", package.name, package.version,
                                package.local_copies)


def list_packages(folder, fs: TransferFs):
    """File names in ``folder`` that look like finished packages (never ``.partial``), sorted."""
    try:
        _dirs, files = fs.listdir(folder)
    except Exception:
        raise TransferError("destination_unavailable") from None
    names = []
    for item in files:
        text = _listed_name(item)
        if text.lower().endswith(SUFFIX) and not text.endswith(PARTIAL_SUFFIX) and 0 < len(text) <= 200:
            names.append(text)
    return sorted(set(names), key=lambda n: (n.casefold(), n))


# ---- import ------------------------------------------------------------------------------------------------------

def _safe_member(name):
    if not name or name.startswith("/") or "\\" in name or name.endswith("/"):
        return None
    parts = name.split("/")
    if len(parts) > MAX_DEPTH or any(p in ("", ".", "..") or _SEGMENT_BAD.search(p) for p in parts):
        return None
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in name):
        return None
    return tuple(parts)


def _allowed_location(parts):
    if parts == (MANIFEST_NAME,) or parts in (("build", "manifest.json"), ("build", "frozen.json")):
        return True
    if parts[0] == "build" and len(parts) >= 4 and parts[1] == "packages":
        return True
    return len(parts) == 2 and parts[0] == "artifacts" and re.fullmatch(r"[0-9a-f]{64}\.zip", parts[1]) is not None


def _fetch_local(fs, path, work):
    """Copy a package into an anchored working file, bounded; returns it open for reading from the start.

    A read that ends early is a failed transfer. The returned stream is the very descriptor the bytes were written
    through, so nothing can substitute another file between the copy and the validation."""
    declared = None
    try:
        declared = fs.size(path)
    except Exception:
        declared = None
    if declared is not None and declared > MAX_PACKAGE_BYTES:
        raise TransferError("too_large")
    total = 0
    out = work.create_file(("package.zip",))
    try:
        for chunk in fs.read_chunks(path):
            total += len(chunk)
            if total > MAX_PACKAGE_BYTES:
                raise TransferError("too_large")
            out.write(chunk)
        out.flush()
    except TransferError:
        out.close()
        raise
    except Exception:
        out.close()
        raise TransferError("read_failed") from None
    if total == 0 or (declared is not None and declared != total):
        out.close()
        raise TransferError("read_failed")
    try:
        if os.fstat(out.fileno()).st_size != total:
            raise OSError("short copy")
        out.seek(0)
    except OSError:
        out.close()
        raise TransferError("read_failed") from None
    return out


@dataclass
class _Staged:
    index: dict
    manifest: bytes
    frozen: bytes
    package_files: dict       # "<package id>/<relative name>" -> bytes (held in memory: bounded configuration)
    artifacts: list           # sha256 digests of the add-on packages staged in the working directory


def _plan_archive(archive, summary):
    """Every archive-level rule the importer applies BEFORE it reads any member's content: names, locations, modes,
    compression, the size and ratio limits (``MAX_RATIO``, per member, including the package index), counts and totals,
    and header/index agreement. Returns ``(plan, index)``. Export runs the very same function on the finished local ZIP
    (``_validate_package``), so a package the importer would refuse is never published."""
    infos = archive.infolist()
    if not 0 < len(infos) <= MAX_MEMBERS or len(infos) != summary.entries:
        raise TransferError("invalid_package")
    seen, total, plan = set(), 0, []
    for info in infos:
        parts = _safe_member(info.filename)
        if parts is None or not _allowed_location(parts) or info.is_dir():
            raise TransferError("invalid_package")
        key = unicodedata.normalize("NFC", info.filename).casefold()
        if key in seen:
            raise TransferError("invalid_package")
        seen.add(key)
        mode = stat.S_IFMT(info.external_attr >> 16)
        if mode not in (0, stat.S_IFREG) or info.flag_bits & 1 or info.compress_type not in (
                zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise TransferError("invalid_package")
        if info.file_size > MAX_MEMBER_BYTES or info.file_size > max(1, info.compress_size) * MAX_RATIO:
            raise TransferError("too_large")
        if parts[0] == "artifacts" and info.file_size > MAX_ARTIFACT_BYTES:
            raise TransferError("too_large")
        if parts[0] != "artifacts" and info.file_size > MAX_CONFIG_MEMBER_BYTES:
            raise TransferError("too_large")                # held in memory: bounded like the library's own files
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise TransferError("too_large")
        plan.append((info, parts))
    index_info = next((i for i, p in plan if p == (MANIFEST_NAME,)), None)
    if index_info is None or index_info.file_size > MAX_MANIFEST_BYTES:
        raise TransferError("invalid_package")
    try:
        index = json.loads(archive.read(index_info), object_pairs_hook=_no_duplicates)
    except (ValueError, zipfile.BadZipFile, zlib.error):
        raise TransferError("invalid_package") from None
    _check_index(index)
    members = index["members"]
    names = {i.filename for i, p in plan if p != (MANIFEST_NAME,)}
    if names != set(members):
        raise TransferError("invalid_package")
    declared = sum(item["size"] for item in members.values())
    if declared > MAX_TOTAL_BYTES:
        raise TransferError("too_large")                    # the index's own claim is bounded before extraction
    if any(members[i.filename]["size"] != i.file_size for i, p in plan if p != (MANIFEST_NAME,)):
        raise TransferError("invalid_package")              # header and index must agree before anything is read
    config_total = sum(i.file_size for i, p in plan if p[0] == "build")
    if config_total > BUNDLE_LIMIT:
        raise TransferError("too_large")
    return plan, index


def _validate_package(stream):
    """Validate a finished local package against the import bounds (everything ``_stage`` checks before extracting).

    A failure is a bug or an over-limit build, never something to publish: ``too_large`` stays ``too_large``, anything
    else is ``internal``. Bounded memory: the index is read (at most ``MAX_MANIFEST_BYTES``), no other member is."""
    try:
        summary = inspect_zip(stream, max_entries=MAX_MEMBERS, max_directory_bytes=MAX_DIRECTORY_BYTES)
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            if len(archive.infolist()) != summary.entries:
                raise TransferError("internal")
            _plan_archive(archive, summary)
    except TransferError as exc:
        raise TransferError("too_large" if exc.code == "too_large" else "internal") from None
    except Exception:
        raise TransferError("internal") from None


def _stage(package, work):
    """Validate the ZIP structurally and by hash. Configuration is kept in memory; add-on packages are written only
    to exclusively created, descriptor-anchored staging files.

    The archive's own end record and central directory are bounded BEFORE ``zipfile`` sees it (it would otherwise
    allocate and loop as the archive claims), and ZIP64 is refused."""
    try:
        summary = inspect_zip(package, max_entries=MAX_MEMBERS, max_directory_bytes=MAX_DIRECTORY_BYTES)
    except ZipMetadataError:
        raise TransferError("invalid_package") from None
    try:
        package.seek(0)
        archive = zipfile.ZipFile(package)
    except (zipfile.BadZipFile, OSError, ValueError):
        raise TransferError("invalid_package") from None
    with archive:
        plan, index = _plan_archive(archive, summary)
        members = index["members"]
        manifest = frozen = None
        package_files, artifacts = {}, []
        for info, parts in plan:
            if parts == (MANIFEST_NAME,):
                continue
            expected = members[info.filename]
            is_artifact = parts[0] == "artifacts"
            sink = work.create_file(parts) if is_artifact else io.BytesIO()
            digest, size = hashlib.sha256(), 0
            try:
                with archive.open(info) as source, sink:
                    for chunk in iter(lambda: source.read(CHUNK), b""):
                        size += len(chunk)
                        if size > expected["size"]:
                            raise TransferError("invalid_package")
                        digest.update(chunk)
                        sink.write(chunk)
                    data = None if is_artifact else sink.getvalue()
            except TransferError:
                raise
            except (zipfile.BadZipFile, OSError, zlib.error):
                raise TransferError("invalid_package") from None
            if size != expected["size"] or digest.hexdigest() != expected["sha256"]:
                raise TransferError("invalid_package")
            if is_artifact:
                if parts[1][:-4] != expected["sha256"]:
                    raise TransferError("invalid_package")
                artifacts.append(parts[1][:-4])
            elif parts == ("build", "manifest.json"):
                manifest = data
            elif parts == ("build", "frozen.json"):
                frozen = data
            else:
                package_files["/".join(parts[2:])] = data
    if manifest is None or frozen is None:
        raise TransferError("invalid_package")
    return _Staged(index, manifest, frozen, package_files, artifacts)


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _check_index(index):
    if not isinstance(index, dict) or set(index) != {"format", "format_version", "entry_key", "build", "members", "artifacts"}:
        raise TransferError("invalid_package")
    if index["format"] != FORMAT or type(index["format_version"]) is not int or index["format_version"] != FORMAT_VERSION:
        raise TransferError("invalid_package")
    if not isinstance(index["entry_key"], str) or not _SHA.fullmatch(index["entry_key"]):
        raise TransferError("invalid_package")
    build = index["build"]
    if not isinstance(build, dict) or set(build) != {"id", "version", "name"} or any(
            not isinstance(v, str) or not v for v in build.values()):
        raise TransferError("invalid_package")
    members = index["members"]
    if not isinstance(members, dict) or not members:
        raise TransferError("invalid_package")
    for name, item in members.items():
        parts = _safe_member(name)
        if (parts is None or not _allowed_location(parts) or parts == (MANIFEST_NAME,) or not isinstance(item, dict)
                or set(item) != {"size", "sha256"} or type(item["size"]) is not int or item["size"] < 0
                or not isinstance(item["sha256"], str) or not _SHA.fullmatch(item["sha256"])):
            raise TransferError("invalid_package")
    records = index["artifacts"]
    if not isinstance(records, list) or len(records) > MAX_MEMBERS:
        raise TransferError("invalid_package")
    seen = set()
    for record in records:
        if (not isinstance(record, dict) or set(record) != _RECORD_KEYS
                or not isinstance(record["sha256"], str) or not _SHA.fullmatch(record["sha256"])
                or type(record["size"]) is not int or not 0 < record["size"] <= MAX_ARTIFACT_BYTES
                or any(not isinstance(record[k], str) or not record[k] for k in ("addon_id", "version", "filename"))
                or not isinstance(record["source"], str) or record["sha256"] in seen):
            raise TransferError("invalid_package")
        seen.add(record["sha256"])


@dataclass(frozen=True)
class ImportResult:
    status: str                 # "imported" or "already_present"
    entry_id: str
    name: str
    version: str


def _bind_artifacts(frozen, index):
    """Bind every index record, member and frozen artifact to each other; ``{sha: node}`` or ``invalid_package``.

    Pure: it reads only the validated frozen manifest and the already shape-checked index, and runs before anything
    is written anywhere. Duplicates, contradictions and anything unreferenced are refused."""
    wanted = {}
    for node in frozen.addons:
        meta = node.artifact
        if meta is None:
            if _may_lack_artifact(node):
                continue
            raise TransferError("invalid_package")                  # an add-on the build needs but the package lacks
        if not _bound_artifact(node) or meta.sha256 in wanted:
            raise TransferError("invalid_package")
        wanted[meta.sha256] = node
    records = {record["sha256"]: record for record in index["artifacts"]}
    if set(records) != set(wanted) or len(records) != len(index["artifacts"]):
        raise TransferError("invalid_package")
    for sha, node in wanted.items():
        meta, record = node.artifact, records[sha]
        member = index["members"].get(f"artifacts/{sha}.zip")
        if (record["size"], record["addon_id"], record["version"], record["filename"], record["source"]) != (
                meta.size, node.addon_id, node.version, meta.filename, meta.source):
            raise TransferError("invalid_package")
        if member is None or member["size"] != meta.size or member["sha256"] != sha:
            raise TransferError("invalid_package")
    if {n for n in index["members"] if n.startswith("artifacts/")} != {f"artifacts/{sha}.zip" for sha in wanted}:
        raise TransferError("invalid_package")
    return wanted


def _read_artifact(work, sha, node):
    """One staged artifact, bounded, exactly the size and digest the frozen manifest promises, and a valid package."""
    meta = node.artifact
    try:
        with work.open_file(("artifacts", f"{sha}.zip")) as stream:
            data = stream.read(meta.size)                       # exactly the promised size, never more
            surplus = stream.read(1)
    except OSError:
        raise TransferError("read_failed") from None
    if surplus or len(data) != meta.size or _sha(data) != meta.sha256:
        raise TransferError("invalid_package")
    try:
        validate_addon_zip(data, expected_addon_id=node.addon_id, expected_version=node.version, source=meta.source)
    except ArtifactError:
        raise TransferError("invalid_package") from None
    return data


def import_package(path, fs: TransferFs, library: BuildLibrary, store: ArtifactStore, tmp_root) -> ImportResult:
    """Validate a package completely, then store its artifacts and register its build. Never installs or selects.

    Order: bounded copy into an anchored working file -> bounded ZIP metadata -> structural/hash staging (configuration
    in memory, artifacts in anchored staging files) -> whole-build validation in memory -> metadata binding -> every
    artifact validated (one at a time) -> conflict check -> artifacts stored (one at a time) -> the validated bundle
    registered. Nothing in the real store or library is touched before every check has passed. A kill or error after
    storage is recovered by simply importing again: artifact storage and registration are idempotent. Reading works
    from any folder Kodi's VFS can read (local, SMB, NFS)."""
    with _work(tmp_root, "bm-import-") as work:
        package = _fetch_local(fs, path, work)
        try:
            with package:
                staged = _stage(package, work)
        except TransferError:
            raise
        except WorkError:
            raise
        except Exception:
            raise TransferError("invalid_package") from None
        # The whole build must validate, entirely in memory, before the real library or the real store is touched.
        try:
            bundle = BuildLibrary.assemble_public_bundle(staged.manifest, staged.frozen, staged.package_files.get)
            entry = library.validate_public_bundle(bundle)      # the one validated bundle used from here on
        except LibraryError:
            raise TransferError("invalid_package") from None
        index = staged.index
        if (entry.entry_id != index["entry_key"] or entry.build_id != index["build"]["id"]
                or entry.build_version != index["build"]["version"] or entry.display_name != index["build"]["name"]):
            raise TransferError("invalid_package")
        frozen = FrozenBuildManifest.from_dict(bundle["frozen"])
        expected_files = set()
        for pid, material in bundle["packages"].items():
            expected_files.add(f"{pid}/package.json")
            expected_files.update(f"{pid}/{name}" for name in material["sources"])
        if set(staged.package_files) != expected_files:
            raise TransferError("invalid_package")             # nothing unreferenced may ride along
        wanted = _bind_artifacts(frozen, index)
        if wanted.keys() != set(staged.artifacts):
            raise TransferError("invalid_package")
        for sha in sorted(staged.artifacts):                    # validate everything first, one artifact at a time
            data = _read_artifact(work, sha, wanted[sha])
            del data
        listing = library.list_builds()
        already = entry.entry_id in {e.entry_id for e in listing}
        if not already and any((e.build_id, e.build_version) == (entry.build_id, entry.build_version) for e in listing):
            raise TransferError("conflict")                      # before anything is stored: a refusal changes nothing
        for sha in sorted(staged.artifacts):                     # content-addressed, immutable, idempotent
            node = wanted[sha]
            data = _read_artifact(work, sha, node)
            try:
                stored = store.import_zip(data, expected_addon_id=node.addon_id, expected_version=node.version,
                                          source=node.artifact.source)
            except ArtifactError:
                raise TransferError("write_failed") from None
            finally:
                del data
            if (stored.sha256, stored.size, stored.addon_id, stored.version) != (
                    node.artifact.sha256, node.artifact.size, node.addon_id, node.version):
                raise TransferError("invalid_package")
        registered = _register(library, bundle, entry.entry_id)
        return ImportResult("already_present" if already else "imported", registered.entry_id,
                            registered.display_name, registered.build_version)


_REGISTER_PAUSES = (0.0, 0.2, 0.6)       # seconds before each attempt; the library's writer lock is fail-fast


def _register(library, bundle, entry_id):
    """Register the validated bundle. An ambiguous outcome is settled against the library's own authoritative state,
    never guessed; a failure that provably wrote nothing (for example another actor holding the library's fail-fast
    writer lock) is retried briefly, since registration is idempotent."""
    for pause in _REGISTER_PAUSES:
        if pause:
            time.sleep(pause)
        try:
            registered = library.register_bundle(bundle)
        except LibraryConflict:
            raise TransferError("conflict") from None
        except Exception:
            try:
                found = library.registered_bundle(bundle)         # did the write take effect before it failed?
            except Exception:
                continue                                          # state unreadable right now (e.g. a first
                                                                  # registration still in flight): never guess, retry
            if found is None:
                continue                                          # authoritative state: not registered; try again
            if found.entry_id != entry_id:
                raise TransferError("write_failed") from None
            return found
        if registered.entry_id != entry_id:
            raise TransferError("invalid_package")
        return registered
    raise TransferError("write_failed")


# ---- service used by the native UI -----------------------------------------------------------------------------------

class TransferService:
    """Export/import against one library, one artifact store, one folder setting and one file system."""

    def __init__(self, library, store, fs: TransferFs, folder_provider, tmp_root):
        self.library, self.store, self.fs = library, store, fs
        self._folder, self.tmp_root = folder_provider, tmp_root

    def folder(self):
        value = self._folder()
        return value.strip() if isinstance(value, str) else ""

    def builds(self):
        return self.library.list_builds()

    def export(self, entry_id) -> ExportResult:
        return export_build(self.library, self.store, entry_id, self.folder(), self.fs, self.tmp_root)

    def packages(self):
        folder = self.folder()
        if not folder:
            raise TransferError("destination_missing")
        return list_packages(folder, self.fs)

    def import_named(self, name) -> ImportResult:
        folder = self.folder()
        if not folder:
            raise TransferError("destination_missing")
        if name not in list_packages(folder, self.fs):           # only names the folder really offered
            raise TransferError("not_found")
        return import_package(self.fs.join(folder, name), self.fs, self.library, self.store, self.tmp_root)


def runtime_transfer_service(addon):
    """Production wiring: the active profile's library and artifact store, Kodi VFS (reads, listing, import), the
    configured transfer folder; exports go only through ``local_publish`` (local folders).

    No startup sweep: leftovers of a crashed operation are inert files under ``transfer-tmp`` that nothing reads, and
    deleting directories this process did not create could destroy another running operation's working data."""
    from resources.lib.build_library import default_build_library
    from resources.lib.frozen_install import default_frozen_install_root
    root = Path(default_frozen_install_root())
    tmp_root = root / "transfer-tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    return TransferService(default_build_library(), ArtifactStore(root / "frozen-artifacts"), XbmcVfsFs(),
                           lambda: addon.getSetting("build_transfer_folder"), tmp_root)
