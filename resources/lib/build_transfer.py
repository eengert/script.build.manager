"""Build transfer: self-contained export/import packages for builds in the Build Library (0.1.7).

A package is one deterministic ZIP: ``bm-package.json`` (identity plus the size and SHA-256 of every other member),
``build/`` (the validated PUBLIC build definition, configuration packages and skin assets, laid out exactly like the
inputs ``BuildLibrary.register`` takes) and ``artifacts/<sha256>.zip`` (every exact add-on package the build refers
to). Nothing private can be in it: it is made only from the already validated public bundle and the content-addressed
artifact store, never from the private overlay store, settings or credentials.

Import never trusts a package. It is copied to a local temporary file, every member is bounded and hash-checked,
extraction goes only to a fresh owned staging directory, a scratch library proves the whole build validates, and only
then are artifacts stored and the build registered, in that order. Nothing is installed, selected or applied.
Remote folders (local, SMB, NFS) are reached only through an injected file-system object (Kodi VFS in production).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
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
MAX_TOTAL_BYTES = 2048 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_DEPTH = 8
MAX_RATIO = 500
CHUNK = 1024 * 1024

_SHA = re.compile(r"[0-9a-f]{64}")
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


# ---- file system abstraction ---------------------------------------------------------------------------------------

class TransferFs:
    """What transfer needs from a folder, local or remote. Paths are plain strings; Kodi VFS in production."""

    def join(self, folder, name):
        return folder.rstrip("/") + "/" + name

    def isdir(self, path): raise NotImplementedError
    def exists(self, path): raise NotImplementedError
    def listdir(self, path): raise NotImplementedError          # -> (directories, files)
    def size(self, path): raise NotImplementedError             # -> int or None when unknown
    def read_chunks(self, path): raise NotImplementedError      # iterator of bytes
    def write_new(self, path, chunks): raise NotImplementedError    # creates; never replaces; raises OSError
    def rename(self, source, destination): raise NotImplementedError  # -> bool
    def delete(self, path): raise NotImplementedError           # -> bool


class XbmcVfsFs(TransferFs):
    """Production adapter over ``xbmcvfs``: special://, smb://, nfs:// and plain local paths alike."""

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

    def write_new(self, path, chunks):
        if self.vfs.exists(path):
            raise FileExistsError("destination exists")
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


def write_package(library: BuildLibrary, store: ArtifactStore, entry_id: str, out_path: str):
    """Write the export package for one registered build to ``out_path`` (a new local file).

    Returns ``(display_name, version, local_copy_count)``. Raises ``TransferError`` (``not_found``, ``incomplete_build``,
    ``too_large``). The result is deterministic: the same build and artifacts give identical bytes."""
    try:
        bundle = library.public_bundle(entry_id)
        manifest = bundle["manifest"]
        frozen = FrozenBuildManifest.from_dict(bundle["frozen"])
    except Exception:
        raise TransferError("not_found") from None
    members = {}
    artifacts = {}
    for node in frozen.addons:
        meta = node.artifact
        if meta is None:
            if node.system or node.platform_provided or node.is_absent_optional_dependency:
                continue
            raise TransferError("incomplete_build")
        try:
            data = store.read_bytes(meta.sha256)                       # verifies the digest on read
            validate_addon_zip(data, expected_addon_id=node.addon_id, expected_version=node.version)
            stored = store.get_metadata(meta.sha256)
        except Exception:
            raise TransferError("incomplete_build") from None
        if (stored.sha256, stored.size, stored.addon_id, stored.version, stored.filename) != (
                meta.sha256, meta.size, node.addon_id, node.version, meta.filename) or len(data) != meta.size:
            raise TransferError("incomplete_build")
        artifacts[meta.sha256] = (data, meta)
    entries = {
        "build/manifest.json": _canonical(manifest),
        "build/frozen.json": _canonical(bundle["frozen"]),
    }
    for pid, material in sorted(bundle["packages"].items()):
        entries[f"build/packages/{pid}/package.json"] = _canonical(material["descriptor"])
        for name, encoded in sorted(material["sources"].items()):
            entries[f"build/packages/{pid}/{name}"] = base64.b64decode(encoded, validate=True)
    for sha, (data, _meta) in sorted(artifacts.items()):
        entries[f"artifacts/{sha}.zip"] = data
    index = {
        "format": FORMAT, "format_version": FORMAT_VERSION, "entry_key": entry_id,
        "build": {"id": manifest["build"]["id"], "version": manifest["build"]["version"],
                  "name": manifest["build"]["name"]},
        "members": {name: {"size": len(data), "sha256": _sha(data)} for name, data in sorted(entries.items())},
        "artifacts": [{"sha256": sha, "size": meta.size, "addon_id": meta.addon_id, "version": meta.version,
                       "filename": meta.filename, "source": meta.source} for sha, (_d, meta) in sorted(artifacts.items())],
    }
    total = sum(len(d) for d in entries.values())
    if total > MAX_TOTAL_BYTES or len(entries) + 1 > MAX_MEMBERS:
        raise TransferError("too_large")
    try:
        with zipfile.ZipFile(out_path, "x") as archive:
            _add(archive, MANIFEST_NAME, _canonical(index))
            for name, data in sorted(entries.items()):
                _add(archive, name, data, compress=not name.startswith("artifacts/"))
    except OSError:
        raise TransferError("write_failed") from None
    if os.path.getsize(out_path) > MAX_PACKAGE_BYTES:
        os.unlink(out_path)
        raise TransferError("too_large")
    local_copies = sum(1 for _d, meta in artifacts.values() if meta.source in LOCAL_CAPTURE_SOURCES)
    return manifest["build"]["name"], manifest["build"]["version"], local_copies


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


def _local_chunks(path):
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            yield chunk


@dataclass(frozen=True)
class ExportResult:
    filename: str
    path: str
    status: str                 # "written" or "identical"
    name: str
    version: str
    local_copies: int = 0       # add-ons packaged from installed files rather than original packages


def export_build(library, store, entry_id, folder, fs: TransferFs, tmp_root) -> ExportResult:
    """Export one build into ``folder``. Never replaces an existing file; an identical earlier export is reported as
    such; a different file of the same name gets the next free " (n)" name. The copy is written under a ``.partial``
    name, read back and compared, and only then renamed, so an interrupted transfer never leaves a package behind."""
    if not isinstance(folder, str) or not folder.strip():
        raise TransferError("destination_missing")
    try:
        if not fs.isdir(folder):
            raise TransferError("destination_unavailable")
    except TransferError:
        raise
    except Exception:
        raise TransferError("destination_unavailable") from None
    work = tempfile.mkdtemp(prefix="bm-export-", dir=os.fspath(tmp_root))
    try:
        local = os.path.join(work, "package.zip")
        name, version, local_copies = write_package(library, store, entry_id, local)
        digest, size = _file_sha(local), os.path.getsize(local)
        base = package_filename(name, version)
        stem = base[:-len(SUFFIX)]
        candidate, number = base, 1
        while True:
            target = fs.join(folder, candidate)
            try:
                present = fs.exists(target)
            except Exception:
                raise TransferError("destination_unavailable") from None
            if not present:
                break
            try:
                if _fs_sha(fs, target) == (digest, size):
                    return ExportResult(candidate, target, "identical", name, version, local_copies)
            except Exception:
                pass
            number += 1
            if number > 99:
                raise TransferError("conflict")
            candidate = f"{stem} ({number}){SUFFIX}"
        partial = target + PARTIAL_SUFFIX
        try:
            if fs.exists(partial):
                raise TransferError("conflict")        # somebody else's transfer is in progress: never touch it
            fs.write_new(partial, _local_chunks(local))
            if _fs_sha(fs, partial) != (digest, size):
                raise OSError("verification failed")
            if fs.exists(target) or not fs.rename(partial, target):
                raise OSError("publish failed")
            if _fs_sha(fs, target) != (digest, size):
                try:
                    fs.delete(target)
                except Exception:
                    pass
                raise OSError("final verification failed")
        except TransferError:
            raise
        except Exception:
            try:
                fs.delete(partial)
            except Exception:
                pass
            raise TransferError("write_failed") from None
        return ExportResult(candidate, target, "written", name, version, local_copies)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def list_packages(folder, fs: TransferFs):
    """File names in ``folder`` that look like finished packages (never ``.partial``), sorted."""
    try:
        _dirs, files = fs.listdir(folder)
    except Exception:
        raise TransferError("destination_unavailable") from None
    names = []
    for item in files:
        text = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
        text = text.rstrip("/").rsplit("/", 1)[-1]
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
    if not isinstance(index["artifacts"], list):
        raise TransferError("invalid_package")


@dataclass(frozen=True)
class ImportResult:
    status: str                 # "imported" or "already_present"
    entry_id: str
    name: str
    version: str


def import_package(path, fs: TransferFs, library: BuildLibrary, store: ArtifactStore, tmp_root) -> ImportResult:
    """Validate a package completely, then store its artifacts and register its build. Never installs or selects."""
    work = tempfile.mkdtemp(prefix="bm-import-", dir=os.fspath(tmp_root))
    try:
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
        except LibraryError:
            raise TransferError("invalid_package") from None
        index = staged.index
        if (entry.entry_id != index["entry_key"] or entry.build_id != index["build"]["id"]
                or entry.build_version != index["build"]["version"] or entry.display_name != index["build"]["name"]):
            raise TransferError("invalid_package")
        bundle = scratch.public_bundle(entry.entry_id)
        frozen = FrozenBuildManifest.from_dict(bundle["frozen"])
        wanted = {}
        for node in frozen.addons:
            if node.artifact is not None:
                wanted[node.artifact.sha256] = node
        expected_files = set()
        for pid, material in bundle["packages"].items():
            expected_files.add(f"{pid}/package.json")
            expected_files.update(f"{pid}/{name}" for name in material["sources"])
        staged_files = {os.path.relpath(os.path.join(d, f), staged.packages_root).replace(os.sep, "/")
                        for d, _dirs, files in os.walk(staged.packages_root) for f in files}
        if staged_files != expected_files:
            raise TransferError("invalid_package")             # nothing unreferenced may ride along
        listed = {item["sha256"] for item in index["artifacts"] if isinstance(item, dict)}
        staged_hashes = {sha for sha, _ in staged.artifacts}
        if set(wanted) != staged_hashes or listed != staged_hashes:
            raise TransferError("invalid_package")
        verified = []
        for sha, artifact_path in staged.artifacts:
            node = wanted[sha]
            with open(artifact_path, "rb") as stream:
                data = stream.read()
            try:
                validate_addon_zip(data, expected_addon_id=node.addon_id, expected_version=node.version,
                                   source=node.artifact.source)
            except ArtifactError:
                raise TransferError("invalid_package") from None
            meta = node.artifact
            if _sha(data) != sha or len(data) != meta.size or meta.addon_id != node.addon_id or meta.version != node.version:
                raise TransferError("invalid_package")
            verified.append((data, node))
        listing = library.list_builds()
        already = entry.entry_id in {e.entry_id for e in listing}
        if not already and any((e.build_id, e.build_version) == (entry.build_id, entry.build_version) for e in listing):
            raise TransferError("conflict")                      # before anything is stored: a refusal changes nothing
        for data, node in verified:                              # content-addressed, immutable, idempotent
            try:
                stored = store.import_zip(data, expected_addon_id=node.addon_id, expected_version=node.version,
                                          source=node.artifact.source)
            except ArtifactError:
                raise TransferError("write_failed") from None
            if (stored.sha256, stored.size, stored.addon_id, stored.version) != (
                    node.artifact.sha256, node.artifact.size, node.addon_id, node.version):
                raise TransferError("invalid_package")
        try:
            registered = library.register(staged.manifest_path, staged.frozen_path, staged.packages_root)
        except LibraryConflict:
            raise TransferError("conflict") from None
        except LibraryError:
            raise TransferError("write_failed") from None
        if registered.entry_id != entry.entry_id:
            raise TransferError("invalid_package")
        return ImportResult("already_present" if already else "imported", registered.entry_id,
                            registered.display_name, registered.build_version)
    finally:
        shutil.rmtree(work, ignore_errors=True)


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
    """Production wiring: the active profile's library and artifact store, Kodi VFS, the configured transfer folder."""
    from resources.lib.build_library import default_build_library
    from resources.lib.frozen_install import default_frozen_install_root
    root = Path(default_frozen_install_root())
    tmp_root = root / "transfer-tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    for leftover in tmp_root.iterdir():                          # an earlier crashed transfer; nothing here is evidence
        if leftover.name.startswith(("bm-export-", "bm-import-")):
            shutil.rmtree(leftover, ignore_errors=True)
    return TransferService(default_build_library(), ArtifactStore(root / "frozen-artifacts"), XbmcVfsFs(),
                           lambda: addon.getSetting("build_transfer_folder"), tmp_root)
