"""One transfer operation's private working directory, anchored by directory descriptors (D-052 remaining corrections).

Every step of creation, use and cleanup goes through descriptors, never through a path string that something else could
re-point between two calls:

* the temporary root is opened once (a link in the final component is refused) and that descriptor is the anchor;
* the working directory is created with ``mkdir`` relative to the root descriptor (exclusive by construction: an
  existing name fails) and opened relative to it without following links, and its identity (device, inode, owner,
  emptiness) is checked before anything is placed in it;
* sub-directories and files are created and opened only relative to descriptors, with ``O_EXCL | O_NOFOLLOW`` for files;
  each created entry's identity is recorded;
* cleanup removes exactly the entries this object created, and only while each is still the very same inode, walking
  with descriptors. Anything it cannot prove is its own (a replaced entry, a foreign file dropped in, a name that now
  points elsewhere) is **preserved**; a directory that is not empty is never forced.

Nothing here deletes by path, lists the root, sweeps, or follows a link. Residual, inherent to POSIX: ``unlink`` and
``rmdir`` take a name, so a hostile actor that can write inside the directories involved could swap an entry between
the identity check and the removal; for files that is limited to this operation's own 0700 directory, and ``rmdir``
only ever removes an empty directory.

Platforms without descriptor-relative file operations (no ``dir_fd`` support) fail closed: nothing is created.
"""
from __future__ import annotations

import os
import secrets
import stat

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_NEW_FILE = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
_OLD_FILE = os.O_RDONLY | os.O_NOFOLLOW


class WorkError(Exception):
    """The working directory cannot be created or used safely. Never carries a path."""


def _supported():
    needed = (os.open, os.mkdir, os.stat, os.unlink, os.rmdir)
    return all(fn in os.supports_dir_fd for fn in needed) and os.listdir in os.supports_fd


_SUPPORTED = _supported()            # a fact about the platform, decided once


def _identity(info):
    return (info.st_dev, info.st_ino)


class OwnedWork:
    """``with OwnedWork(tmp_root, "bm-import-") as work:`` then ``work.create_file(("a", "b.bin"))`` and friends.

    Relative names are tuples of plain single components (no separators, no ``.``/``..``, no NUL)."""

    def __init__(self, tmp_root, prefix):
        self._root_path, self._prefix = os.fspath(tmp_root), prefix
        self._root_fd = self._fd = None
        self._name = self._identity = None
        self._dirs = {}              # relative tuple -> identity of a directory this object created
        self._files = {}             # relative tuple -> identity of a file this object created

    # -- lifecycle ------------------------------------------------------------------------------------------------
    def __enter__(self):
        if not _SUPPORTED or not os.path.isabs(self._root_path):
            raise WorkError("unsupported")
        try:
            self._root_fd = os.open(self._root_path, _DIR)             # a link in the final component is refused
            if not stat.S_ISDIR(os.fstat(self._root_fd).st_mode):
                raise WorkError("root")
            for _attempt in range(16):
                name = self._prefix + secrets.token_hex(8)
                try:
                    os.mkdir(name, 0o700, dir_fd=self._root_fd)         # exclusive: an existing name fails
                except FileExistsError:
                    continue
                self._name = name
                break
            else:
                raise WorkError("exists")
            self._fd = os.open(self._name, _DIR, dir_fd=self._root_fd)
            held = os.fstat(self._fd)
            named = os.stat(self._name, dir_fd=self._root_fd, follow_symlinks=False)
            if (_identity(held) != _identity(named) or not stat.S_ISDIR(held.st_mode) or held.st_uid != os.getuid()
                    or os.listdir(self._fd)):
                # Not provably the directory just created: leave it exactly as found and refuse to work in it.
                self._name = None
                raise WorkError("identity")
            self._identity = _identity(held)
        except WorkError:
            self._close()
            raise
        except OSError:
            self._close()
            raise WorkError("create") from None
        return self

    def __exit__(self, *_exc):
        self.cleanup()
        return False

    def _close(self):
        for attr in ("_fd", "_root_fd"):
            fd = getattr(self, attr)
            setattr(self, attr, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    # -- anchored creation and use --------------------------------------------------------------------------------
    @staticmethod
    def _check(parts):
        if (not isinstance(parts, tuple) or not parts or any(
                not isinstance(p, str) or p in ("", ".", "..") or "/" in p or "\x00" in p for p in parts)):
            raise WorkError("name")

    def _open_dir(self, parts, create):
        """A descriptor for the directory ``parts`` under the working directory, walked without following links.
        Directories this object did not create (or whose identity changed) are refused."""
        current = os.dup(self._fd)
        try:
            walked = ()
            for part in parts:
                walked += (part,)
                if create and walked not in self._dirs:
                    try:
                        os.mkdir(part, 0o700, dir_fd=current)
                    except FileExistsError:
                        raise WorkError("exists") from None
                    child = os.open(part, _DIR, dir_fd=current)
                    held = os.fstat(child)
                    named = os.stat(part, dir_fd=current, follow_symlinks=False)
                    if _identity(held) != _identity(named) or held.st_uid != os.getuid() or os.listdir(child):
                        os.close(child)
                        raise WorkError("identity")
                    self._dirs[walked] = _identity(held)
                else:
                    child = os.open(part, _DIR, dir_fd=current)
                    if walked in self._dirs and _identity(os.fstat(child)) != self._dirs[walked]:
                        os.close(child)
                        raise WorkError("identity")
                os.close(current)
                current = child
            return current
        except BaseException:
            os.close(current)
            raise

    def create_file(self, parts, mode="w+b"):
        """Exclusively create a new file and return it open (read/write). The inode is recorded as this object's."""
        self._check(parts)
        try:
            directory = self._open_dir(parts[:-1], create=True)
            try:
                fd = os.open(parts[-1], _NEW_FILE, 0o600, dir_fd=directory)
            finally:
                os.close(directory)
            self._files[parts] = _identity(os.fstat(fd))
            return os.fdopen(fd, mode)
        except WorkError:
            raise
        except OSError:
            raise WorkError("create") from None

    def open_file(self, parts):
        """Open one file this object created, for reading; refused if it is no longer that very inode."""
        self._check(parts)
        if parts not in self._files:
            raise WorkError("unknown")
        try:
            directory = self._open_dir(parts[:-1], create=False)
            try:
                fd = os.open(parts[-1], _OLD_FILE, dir_fd=directory)
            finally:
                os.close(directory)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or _identity(info) != self._files[parts]:
                os.close(fd)
                raise WorkError("identity")
            return os.fdopen(fd, "rb")
        except WorkError:
            raise
        except OSError:
            raise WorkError("open") from None

    # -- cleanup --------------------------------------------------------------------------------------------------
    def cleanup(self):
        """Remove what this object created and can still prove is its own; preserve everything else."""
        if self._fd is None:
            self._close()
            return
        try:
            for parts, identity in sorted(self._files.items(), key=lambda item: -len(item[0])):
                self._remove_file(parts, identity)
            for parts in sorted(self._dirs, key=len, reverse=True):
                self._remove_dir(parts)
            self._remove_root_entry()
        finally:
            self._files.clear()
            self._dirs.clear()
            self._close()

    def _parent(self, parts):
        try:
            return self._open_dir(parts[:-1], create=False)
        except (OSError, WorkError):
            return None

    def _remove_file(self, parts, identity):
        directory = self._parent(parts)
        if directory is None:
            return
        try:
            info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and _identity(info) == identity:
                os.unlink(parts[-1], dir_fd=directory)
        except OSError:
            pass
        finally:
            os.close(directory)

    def _remove_dir(self, parts):
        directory = self._parent(parts)
        if directory is None:
            return
        try:
            info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode) and _identity(info) == self._dirs[parts]:
                os.rmdir(parts[-1], dir_fd=directory)               # an entry that is not ours keeps it in place
        except OSError:
            pass
        finally:
            os.close(directory)

    def _remove_root_entry(self):
        if self._name is None or self._root_fd is None:
            return
        try:
            info = os.stat(self._name, dir_fd=self._root_fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode) and _identity(info) == self._identity:
                os.rmdir(self._name, dir_fd=self._root_fd)
        except OSError:
            pass
