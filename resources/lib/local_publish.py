"""Exclusive, no-replace publication of one file into a local folder (D-052 remaining corrections).

"Local" means anything the operating system presents as a directory: internal and external disks and shares the OS
itself mounted (SMB/NFS volumes under ``/Volumes``, ``/mnt``, ``/storage``...). It does NOT include ``smb://`` or
``nfs://`` URLs reached through Kodi's VFS: ``xbmcvfs`` offers no exclusive create and no no-replace rename (see
docs/BUILD_TRANSFER_VFS.md), so those are exported by ``build_transfer.BestEffortPublisher`` under the accepted risk.

What is guaranteed here, and how:

* the folder is opened once and held by descriptor; every later operation is relative to that descriptor, so the path
  string can be re-pointed (a swapped directory, a new link) without redirecting a single write;
* the staging file is created with ``O_CREAT | O_EXCL | O_NOFOLLOW``: the call itself fails if anything already has
  that name, so a created file is provably this operation's, whatever other actors do;
* the file is published by an operation that refuses to replace an existing name: ``link`` (EEXIST), or, where links do
  not exist, the kernel's no-replace rename (``RENAME_EXCL`` on macOS, ``RENAME_NOREPLACE`` on Linux). A name somebody
  else holds is therefore never replaced, truncated or deleted; another name is tried;
* the capability is not assumed. Before any export work a probe uses throw-away files to prove, in that very folder,
  that the chosen operation publishes a new name and refuses an existing one. A folder that cannot prove it (FAT/exFAT
  volumes, some network mounts) raises ``PublishUnsupported``; ``build_transfer`` then exports there with the
  best-effort publisher instead (accepted risk), so no destination is refused;
* the content is verified through the descriptor it was written with, the published name is checked to be that same
  inode, and nothing that cannot be proved to be this operation's own is ever removed.

Residual, inherent to POSIX and documented rather than hidden: ``unlink`` and rename take names, so an actor with write
access to the folder can swap an entry between a check and the following call. The checks make that visible (the
export fails and the entry is left alone); no primitive closes it.
"""
from __future__ import annotations

import errno
import hashlib
import os
import secrets
import stat
import sys

CHUNK = 1024 * 1024
_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
_CREATE = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
_UNSUPPORTED = {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EINVAL, errno.ENOSYS}   # "this folder cannot"



class PublishUnsupported(Exception):
    """This folder cannot make the no-replace guarantee."""


class PublishFailed(OSError):
    """Writing or verifying failed. Whatever this operation created and could still prove its own was removed."""


class PublishedButUnverified(Exception):
    """The final name exists but is not provably this operation's file any more. It is left exactly as found."""


def _supported():
    needed = (os.open, os.stat, os.unlink)
    return sys.platform != "win32" and all(fn in os.supports_dir_fd for fn in needed) and hasattr(os, "O_NOFOLLOW")


_LINK_OK = os.link in os.supports_dir_fd and os.link in os.supports_follow_symlinks


_SUPPORTED = _supported()            # a fact about the platform, decided once


def _identity(info):
    return (info.st_dev, info.st_ino)


# ---- the two no-replace publication operations ---------------------------------------------------------------------

def _link_noreplace(fd, source, target):
    if not _LINK_OK:
        raise PublishUnsupported("link")
    try:
        os.link(source, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in _UNSUPPORTED:
            raise PublishUnsupported("link") from None
        raise


def _rename_noreplace(fd, source, target):
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
        rename, flag = libc.renameatx_np, 4                       # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename, flag = libc.renameat2, 1                          # RENAME_NOREPLACE
    else:
        raise PublishUnsupported("rename")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(fd, os.fsencode(source), fd, os.fsencode(target), flag):
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise FileExistsError(code, os.strerror(code))
        if code in _UNSUPPORTED:
            raise PublishUnsupported("rename")
        raise OSError(code, os.strerror(code))


# name -> (operation, leaves_source_behind)
MECHANISMS = (("link", _link_noreplace, True), ("rename", _rename_noreplace, False))


class LocalFolder:
    """A local folder held open by descriptor, used as ``with LocalFolder(path) as folder:``."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self.fd = None
        self.mechanism = None            # (name, operation, leaves_source_behind) once probed

    def __enter__(self):
        if not _SUPPORTED or not os.path.isabs(self.path):
            raise PublishUnsupported("platform")
        try:
            self.fd = os.open(self.path, _FOLDER)
            if not stat.S_ISDIR(os.fstat(self.fd).st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "not a directory")
        except BaseException:
            self._close()
            raise
        try:
            self.mechanism = self._probe()
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, *_exc):
        self._close()
        return False

    def _close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    # -- owned-name helpers ---------------------------------------------------------------------------------------
    def _create(self, name):
        """Exclusively create ``name``: ``(descriptor, identity)``. EEXIST means somebody else holds the name."""
        fd = os.open(name, _CREATE, 0o666, dir_fd=self.fd)
        return fd, _identity(os.fstat(fd))

    def _remove_if_ours(self, name, identity):
        """Unlink ``name`` only if it is still the very file this operation created; otherwise leave it."""
        try:
            info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and _identity(info) == identity:
                os.unlink(name, dir_fd=self.fd)
        except OSError:
            pass

    def _sync(self):
        try:
            os.fsync(self.fd)
        except OSError:
            pass

    # -- the probe ------------------------------------------------------------------------------------------------
    def _probe(self):
        """Prove, with throw-away files, that an operation publishes a new name and refuses an existing one."""
        for mechanism in MECHANISMS:
            if self._probe_one(mechanism):
                return mechanism
        raise PublishUnsupported("no no-replace publication works in this folder")

    def _probe_one(self, mechanism):
        """True only if ``mechanism`` publishes a free name and refuses a held one. A folder that cannot even create
        a file (permissions, read-only, full) raises its ``OSError`` instead: that is not a capability answer."""
        _name, operation, leaves_source = mechanism
        made = []                                   # (name, identity) of every throw-away file this probe created
        try:
            tag = secrets.token_hex(8)
            first, second, target = (f".bm-probe-{tag}-{i}" for i in "abt")
            for name in (first, second):
                descriptor, identity = self._create(name)
                os.close(descriptor)
                made.append((name, identity))
            identities = dict(made)
            try:
                operation(self.fd, first, target)                       # a free name: must succeed
            except Exception as exc:
                if self._transient(exc):
                    raise
                return False                                            # unsupported, or the platform lacks the means
            made.append((target, identities[first]))
            try:
                operation(self.fd, second, target)                      # a held name: must be refused
            except FileExistsError:
                pass
            except Exception as exc:
                if self._transient(exc):
                    raise
                return False
            else:                                                       # it replaced: the mechanism is unsafe
                made = [(n, i) for n, i in made if n not in (second, target)] + [(target, identities[second])]
                return False
            try:
                return _identity(os.stat(target, dir_fd=self.fd, follow_symlinks=False)) == identities[first]
            except OSError:
                return False
        finally:
            for name, identity in made:
                self._remove_if_ours(name, identity)

    @staticmethod
    def _transient(exc):
        """An I/O failure (not "this folder cannot do that"): the export fails rather than silently downgrading."""
        return isinstance(exc, OSError) and not isinstance(exc, FileExistsError) and exc.errno not in _UNSUPPORTED

    # -- publication ----------------------------------------------------------------------------------------------
    def publish(self, stem, suffix, source, digest, size):
        """Write ``source`` (a seekable binary stream holding exactly ``size`` bytes with SHA-256 ``digest``) into this
        folder under a name nobody else holds, and return that name. Never replaces, truncates or deletes anything
        this call did not create. ``PublishFailed`` leaves nothing of ours behind; ``PublishedButUnverified`` leaves the
        final name alone."""
        name, operation, leaves_source = self.mechanism
        partial, descriptor, identity = None, None, None
        for _attempt in range(8):
            candidate = f"{stem} ({secrets.token_hex(16)}){suffix}.partial"
            try:
                descriptor, identity = self._create(candidate)
                partial = candidate
                break
            except FileExistsError:
                continue
            except OSError as exc:
                raise PublishFailed(exc.errno, "cannot create the staging file") from None
        if partial is None:
            raise PublishFailed(errno.EEXIST, "no free staging name")
        published = False
        try:
            self._write_verified(descriptor, source, digest, size)
            self._require_name(partial, identity)
            for _attempt in range(8):
                final = f"{stem} ({secrets.token_hex(16)}){suffix}"
                try:
                    operation(self.fd, partial, final)
                except FileExistsError:
                    continue                                    # somebody holds that name: never touch it, try another
                except PublishUnsupported:
                    raise PublishFailed(errno.ENOTSUP, "publication is not supported") from None
                published = True
                break
            else:
                raise PublishFailed(errno.EEXIST, "no free final name")
            try:
                if _identity(os.stat(final, dir_fd=self.fd, follow_symlinks=False)) != identity:
                    raise PublishedButUnverified()
            except OSError:
                raise PublishedButUnverified() from None
            if leaves_source:
                self._remove_if_ours(partial, identity)
            self._sync()
            return final
        except PublishedButUnverified:
            raise
        except BaseException:
            if not published or leaves_source:
                self._remove_if_ours(partial, identity)
            raise
        finally:
            os.close(descriptor)

    def _require_name(self, name, identity):
        try:
            current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except OSError:
            raise PublishFailed(errno.ENOENT, "staging file vanished") from None
        if _identity(current) != identity:
            raise PublishFailed(errno.ESTALE, "staging name no longer ours") from None

    @staticmethod
    def _write_verified(descriptor, source, digest, size):
        source.seek(0)
        hasher, total = hashlib.sha256(), 0
        try:
            for chunk in iter(lambda: source.read(CHUNK), b""):
                hasher.update(chunk)
                total += len(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[os.write(descriptor, view):]
            os.fsync(descriptor)
        except OSError as exc:
            raise PublishFailed(exc.errno, "write failed") from None
        if (hasher.hexdigest(), total) != (digest, size):
            raise PublishFailed(errno.EIO, "the local package changed after it was measured")
        try:                                                    # read back through the descriptor that wrote it
            if os.fstat(descriptor).st_size != size:
                raise PublishFailed(errno.EIO, "size mismatch after write")
            os.lseek(descriptor, 0, os.SEEK_SET)
            back, count = hashlib.sha256(), 0
            while True:
                chunk = os.read(descriptor, CHUNK)
                if not chunk:
                    break
                back.update(chunk)
                count += len(chunk)
        except OSError as exc:
            raise PublishFailed(exc.errno, "read-back failed") from None
        if (back.hexdigest(), count) != (digest, size):
            raise PublishFailed(errno.EIO, "read-back verification failed")
