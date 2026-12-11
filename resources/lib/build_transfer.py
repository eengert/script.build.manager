"""Build transfer: self-contained export/import packages for builds in the Build Library (0.1.7).

A package is one deterministic ZIP: ``bm-package.json`` (identity plus the size and SHA-256 of every other member),
``build/`` (the validated PUBLIC build definition, configuration packages and skin assets, laid out exactly like the
inputs ``BuildLibrary.register`` takes) and ``artifacts/<sha256>.zip`` (every exact add-on package the build refers
to). Nothing private can be in it: it is made only from the already validated public bundle and the content-addressed
artifact store, never from the private overlay store, settings or credentials.

Import never trusts a package. It is copied to a local temporary file, every member is bounded and hash-checked,
extraction goes only to a fresh owned staging directory, a scratch library proves the whole build validates, every
artifact record is bound to the frozen manifest, and only then are artifacts stored and the build registered, in that
order. Nothing is installed, selected or applied.

Destination folders (local, SMB, NFS) are reached only through an injected file-system object (Kodi VFS in production).
Kodi's VFS offers no exclusive create and no no-replace rename (docs/BUILD_TRANSFER_VFS.md), so nothing here ever
relies on either: every name this module writes carries a fresh unguessable token, hence is owned by construction, and
only names that carry the operation's own token are ever replaced-onto or deleted.

Resource bounds: aggregate limits are enforced from declared sizes before any artifact is buffered, and at most one
artifact (itself capped) is held in memory at a time, in both directions.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Tuple

from resources.lib.artifacts import ArtifactStore, ArtifactError, validate_addon_zip
from resources.lib.build_library import BuildLibrary, LibraryConflict, LibraryError
from resources.lib.frozen import FrozenBuildManifest
from resources.lib.local_capture import LOCAL_CAPTURE_SOURCES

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

class _OwnedWork:
    """One operation's private working directory, and nothing else.

    ``tmp_root`` must be a real directory (never a link). The directory is created fresh with ``mkdtemp`` and its
    identity is recorded; on exit it is removed only if it is still exactly that directory, directly inside
    ``tmp_root``. Nothing else under ``tmp_root`` (another operation's directory, leftovers of a crashed run) is ever
    listed, swept or removed."""

    def __init__(self, tmp_root, prefix):
        self.root, self.prefix, self.path, self._identity = os.fspath(tmp_root), prefix, None, None

    def __enter__(self):
        try:
            info = os.lstat(self.root)
        except OSError:
            raise TransferError("internal") from None
        if not os.path.isabs(self.root) or not stat.S_ISDIR(info.st_mode):      # lstat: a link is refused here
            raise TransferError("internal")
        try:
            path = tempfile.mkdtemp(prefix=self.prefix, dir=self.root)
            made = os.lstat(path)
        except OSError:
            raise TransferError("internal") from None
        self.path, self._identity = path, (made.st_dev, made.st_ino)
        if not stat.S_ISDIR(made.st_mode) or os.path.dirname(path) != self.root.rstrip("/"):
            self._remove()
            raise TransferError("internal")
        return path

    def __exit__(self, *_exc):
        self._remove()
        return False

    def _remove(self):
        if self.path is None:
            return
        try:
            info = os.lstat(self.path)
        except OSError:
            return
        if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == self._identity:
            shutil.rmtree(self.path, ignore_errors=True)
        # else: whatever is there now is not the directory this operation made; it is left untouched


# ---- file system abstraction ---------------------------------------------------------------------------------------

class TransferFs:
    """What transfer needs from a folder, local or remote. Paths are plain strings; Kodi VFS in production.

    The contract is deliberately the weakest one Kodi VFS really provides (docs/BUILD_TRANSFER_VFS.md): ``write_owned``
    creates OR silently truncates, ``rename`` may replace an existing destination, nothing is atomic across calls and
    a partially written file is visible to others. Callers therefore only ever pass names they own by construction."""

    def join(self, folder, name):
        return folder.rstrip("/") + "/" + name

    def isdir(self, path): raise NotImplementedError
    def exists(self, path): raise NotImplementedError
    def listdir(self, path): raise NotImplementedError          # -> (directories, files)
    def size(self, path): raise NotImplementedError             # -> int or None when unknown
    def read_chunks(self, path): raise NotImplementedError      # iterator of bytes
    def write_owned(self, path, chunks): raise NotImplementedError   # create-or-truncate ``path``; raises OSError
    def rename(self, source, destination): raise NotImplementedError  # -> bool; may replace ``destination``
    def delete(self, path): raise NotImplementedError           # -> bool


class XbmcVfsFs(TransferFs):
    """Production adapter over ``xbmcvfs``: special://, smb://, nfs:// and plain local paths alike.

    Only what Kodi really offers is used: ``File(path, "w")`` (which truncates an existing file, never fails
    exclusively, and does not raise when the open itself fails: a failed open shows as a failed write and is caught
    by the caller's read-back), ``rename`` and ``delete``."""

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

    def delete(self, path):
        return bool(self.vfs.delete(path))


# ---- export ------------------------------------------------------------------------------------------------------

def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


_FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def _add(archive, name, data, *, compress=True):
    info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    info.external_attr = (stat.S_IFREG | 0o644) << 16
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


def write_package(library: BuildLibrary, store: ArtifactStore, entry_id: str, out_path: str) -> PackageInfo:
    """Write the export package for one registered build to ``out_path`` (a new local file).

    Raises ``TransferError`` (``not_found``, ``incomplete_build``, ``too_large``, ``write_failed``). Deterministic: the
    same build and artifacts give identical bytes.

    One validated snapshot: the build is read once (key verified, fully validated) and everything exported is taken
    from that object. Artifact metadata is bound and aggregate limits are enforced from declared sizes BEFORE any
    artifact is read; artifacts are then streamed one at a time (each read, digest-verified, validated, written, dropped)."""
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
    try:
        with zipfile.ZipFile(out_path, "x") as archive:
            _add(archive, MANIFEST_NAME, _canonical(index))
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
    digest, size = _file_sha(out_path), os.path.getsize(out_path)
    if size > MAX_PACKAGE_BYTES:
        raise TransferError("too_large")
    return PackageInfo(identity[2], identity[1], local_copies, digest, size)


def _file_sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fs_sha(fs, path):
    digest, total = hashlib.sha256(), 0
    for chunk in fs.read_chunks(path):
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def _verified_local_chunks(path, digest, size):
    """Stream the measured local package; a file that is not exactly what was measured aborts the upload."""
    hasher, total = hashlib.sha256(), 0
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            hasher.update(chunk)
            total += len(chunk)
            yield chunk
    if (hasher.hexdigest(), total) != (digest, size):
        raise OSError("local package changed after it was measured")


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


class _Unverified(Exception):
    """The published file is not what was verified immediately before it was published."""


def _find_identical(fs, folder, stem, digest, size):
    """An earlier export of exactly these bytes in ``folder`` (read-only), or None."""
    try:
        _dirs, files = fs.listdir(folder)
    except Exception:
        return None
    pattern = re.compile(re.escape(stem) + r" \([0-9a-f]{12}\)" + re.escape(SUFFIX))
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
    """Export one build into ``folder``; never touches a file this call did not create.

    Kodi VFS has no exclusive create and no no-replace rename, so check-then-write and check-then-rename cannot be
    made safe. Instead both names this call writes (``<stem> (<token>).buildmanager.zip.partial`` and its final name)
    carry a fresh random 48-bit token: nobody else can have chosen them, so creating, replacing-onto and deleting them
    is safe by construction. An identical earlier export is found by a read-only scan and reported as such. The copy
    is written under the ``.partial`` name, read back and compared, then renamed; a package never appears half
    written. A published file that no longer matches what was verified is never deleted (it may not be ours any more)."""
    if not isinstance(folder, str) or not folder.strip():
        raise TransferError("destination_missing")
    try:
        if not fs.isdir(folder):
            raise TransferError("destination_unavailable")
    except TransferError:
        raise
    except Exception:
        raise TransferError("destination_unavailable") from None
    with _OwnedWork(tmp_root, "bm-export-") as work:
        local = os.path.join(work, "package.zip")
        package = write_package(library, store, entry_id, local)
        stem = package_filename(package.name, package.version)[:-len(SUFFIX)]
        earlier = _find_identical(fs, folder, stem, package.sha256, package.size)
        if earlier is not None:
            return ExportResult(earlier[0], earlier[1], "identical", package.name, package.version,
                                package.local_copies)
        for _attempt in range(5):
            candidate = f"{stem} ({secrets.token_hex(6)}){SUFFIX}"
            final = fs.join(folder, candidate)
            partial = final + PARTIAL_SUFFIX
            try:
                taken = fs.exists(final) or fs.exists(partial)
            except Exception:
                raise TransferError("destination_unavailable") from None
            if not taken:
                break
        else:
            raise TransferError("conflict")
        published = False
        try:
            fs.write_owned(partial, _verified_local_chunks(local, package.sha256, package.size))
            if _fs_sha(fs, partial) != (package.sha256, package.size):
                raise OSError("verification failed")
            renamed = fs.rename(partial, final)
            if not renamed and not _is_ours(fs, final, package):        # an unclear rename is settled by looking
                raise OSError("publish failed")
            published = True
            if _fs_sha(fs, final) != (package.sha256, package.size):
                raise _Unverified()
        except _Unverified:
            raise TransferError("write_failed") from None               # left alone: it may no longer be our file
        except Exception:
            if not published:
                _discard(fs, partial)
            raise TransferError("write_failed") from None
        _discard(fs, partial)                                           # a rename that reported failure but worked
        return ExportResult(candidate, final, "written", package.name, package.version, package.local_copies)


def _is_ours(fs, path, package):
    try:
        return fs.exists(path) and _fs_sha(fs, path) == (package.sha256, package.size)
    except Exception:
        return False


def _discard(fs, partial):
    """Remove this operation's own staging name (it carries this operation's token), if it is still there."""
    try:
        if fs.exists(partial):
            fs.delete(partial)
    except Exception:
        pass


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


def _fetch_local(fs, path, tmp_dir):
    """Copy a package to a local temp file, bounded; a read that ends early is a failed transfer."""
    declared = None
    try:
        declared = fs.size(path)
    except Exception:
        declared = None
    if declared is not None and declared > MAX_PACKAGE_BYTES:
        raise TransferError("too_large")
    target = os.path.join(tmp_dir, "package.zip")
    total = 0
    try:
        with open(target, "xb") as out:
            for chunk in fs.read_chunks(path):
                total += len(chunk)
                if total > MAX_PACKAGE_BYTES:
                    raise TransferError("too_large")
                out.write(chunk)
    except TransferError:
        raise
    except Exception:
        raise TransferError("read_failed") from None
    if total == 0 or (declared is not None and declared != total):
        raise TransferError("read_failed")
    return target


@dataclass
class _Staged:
    root: str
    index: dict
    manifest_path: str
    frozen_path: str
    packages_root: str
    artifacts: list           # (sha, path)


def _stage(package_path, work):
    """Validate the ZIP structurally and by hash, then extract it into a fresh staging directory."""
    try:
        archive = zipfile.ZipFile(package_path)
    except (zipfile.BadZipFile, OSError, ValueError):
        raise TransferError("invalid_package") from None
    with archive:
        infos = archive.infolist()
        if not 0 < len(infos) <= MAX_MEMBERS:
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
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise TransferError("too_large")
            plan.append((info, parts))
        index_info = next((i for i, p in plan if p == (MANIFEST_NAME,)), None)
        if index_info is None or index_info.file_size > MAX_MANIFEST_BYTES:
            raise TransferError("invalid_package")
        try:
            index = json.loads(archive.read(index_info), object_pairs_hook=_no_duplicates)
        except (ValueError, zipfile.BadZipFile):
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
        root = os.path.join(work, "staged")
        os.mkdir(root, 0o700)
        artifacts = []
        for info, parts in plan:
            if parts == (MANIFEST_NAME,):
                continue
            expected = members[info.filename]
            destination = os.path.join(root, *parts)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            digest, size = hashlib.sha256(), 0
            try:
                with archive.open(info) as source, open(destination, "xb") as out:
                    for chunk in iter(lambda: source.read(CHUNK), b""):
                        size += len(chunk)
                        if size > expected["size"]:
                            raise TransferError("invalid_package")
                        digest.update(chunk)
                        out.write(chunk)
            except TransferError:
                raise
            except (zipfile.BadZipFile, OSError, zlib.error):
                raise TransferError("invalid_package") from None
            if size != expected["size"] or digest.hexdigest() != expected["sha256"]:
                raise TransferError("invalid_package")
            if parts[0] == "artifacts":
                if parts[1][:-4] != expected["sha256"]:
                    raise TransferError("invalid_package")
                artifacts.append((parts[1][:-4], destination))
    build = os.path.join(root, "build")
    if not os.path.isfile(os.path.join(build, "manifest.json")) or not os.path.isfile(os.path.join(build, "frozen.json")):
        raise TransferError("invalid_package")
    packages = os.path.join(build, "packages")
    os.makedirs(packages, exist_ok=True)
    return _Staged(root, index, os.path.join(build, "manifest.json"), os.path.join(build, "frozen.json"),
                   packages, artifacts)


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


def _read_artifact(path, node):
    """One staged artifact, bounded, exactly the size and digest the frozen manifest promises, and a valid package."""
    meta = node.artifact
    try:
        with open(path, "rb") as stream:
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

    Order: bounded local copy -> structural/hash staging -> scratch-library validation -> metadata binding ->
    every artifact validated (one at a time) -> conflict check -> artifacts stored (one at a time) -> the validated
    bundle registered. Nothing in the real store or library is touched before every check has passed. A kill or error
    after storage is recovered by simply importing again: artifact storage and registration are idempotent."""
    with _OwnedWork(tmp_root, "bm-import-") as work:
        local = _fetch_local(fs, path, work)
        try:
            staged = _stage(local, work)
        except TransferError:
            raise
        except Exception:
            raise TransferError("invalid_package") from None
        # The whole build must validate in a scratch library before the real one or the real store is touched.
        scratch = BuildLibrary(os.path.join(work, "scratch-library"))
        try:
            entry = scratch.register(staged.manifest_path, staged.frozen_path, staged.packages_root)
            bundle = scratch.public_bundle(entry.entry_id)          # the one validated snapshot used from here on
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
        staged_files = {os.path.relpath(os.path.join(d, f), staged.packages_root).replace(os.sep, "/")
                        for d, _dirs, files in os.walk(staged.packages_root) for f in files}
        if staged_files != expected_files:
            raise TransferError("invalid_package")             # nothing unreferenced may ride along
        wanted = _bind_artifacts(frozen, index)
        if wanted.keys() != {sha for sha, _ in staged.artifacts}:
            raise TransferError("invalid_package")
        for sha, artifact_path in staged.artifacts:             # validate everything first, one artifact at a time
            data = _read_artifact(artifact_path, wanted[sha])
            del data
        listing = library.list_builds()
        already = entry.entry_id in {e.entry_id for e in listing}
        if not already and any((e.build_id, e.build_version) == (entry.build_id, entry.build_version) for e in listing):
            raise TransferError("conflict")                      # before anything is stored: a refusal changes nothing
        for sha, artifact_path in staged.artifacts:              # content-addressed, immutable, idempotent
            node = wanted[sha]
            data = _read_artifact(artifact_path, node)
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
    """Production wiring: the active profile's library and artifact store, Kodi VFS, the configured transfer folder.

    No startup sweep: leftovers of a crashed operation are inert files under ``transfer-tmp`` that nothing reads, and
    deleting directories this process did not create could destroy another running operation's working data."""
    from resources.lib.build_library import default_build_library
    from resources.lib.frozen_install import default_frozen_install_root
    root = Path(default_frozen_install_root())
    tmp_root = root / "transfer-tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    return TransferService(default_build_library(), ArtifactStore(root / "frozen-artifacts"), XbmcVfsFs(),
                           lambda: addon.getSetting("build_transfer_folder"), tmp_root)
