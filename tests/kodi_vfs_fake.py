"""A simulated remote folder whose semantics follow what Kodi's VFS really provides (D-052 correction).

Verified against Kodi 21.x / master sources (see docs/BUILD_TRANSFER_VFS.md). The properties that matter:

* ``xbmcvfs.File(path, "w")`` is ``OpenForWrite(path, overwrite=True)``: an existing file is silently truncated (POSIX
  ``O_TRUNC``, SMB ``smbc_creat``, NFS ``nfs_creat`` in 21.x). There is no exclusive create at the Python level.
* ``xbmcvfs.rename`` is ``CFile::Rename`` -> ``rename(2)`` / ``nfs_rename``: an existing destination is replaced.
* A file is visible (partially written) to other actors while it is being written.
* ``exists`` then act is never atomic.

``hooks`` lets a test run another actor at a precise point between two operations.

Because of those semantics Build Manager never writes through the VFS: the production adapter has no write, rename or
delete, and ``export_publisher`` refuses ``smb://``/``nfs://`` (``destination_unsupported``) and publishes local paths
with real exclusive primitives. This fake keeps its Kodi-faithful ``write_owned``/``rename``/``delete`` only so that a
test can prove they are NEVER invoked (``mutations``).
"""
from resources.lib.build_transfer import LocalPublisher, TransferError, TransferFs, _local_target


class KodiFs(TransferFs):
    def __init__(self, folders=("smb://nas/builds",)):
        self.files = {}
        self.dirs = {f.rstrip("/") for f in folders}
        self.hooks = {}                 # operation name -> callable(fs, *args) run BEFORE the operation executes
        self.after = {}                 # operation name -> callable(fs, result, *args) run after it
        self.ops = []                   # (operation, path[, path2])
        self.writes = []                # every path opened for write
        self.mutations = []             # every write/rename/delete attempted: transfer must never cause any
        self.written_over = []          # paths opened for write while a file already existed there (silent clobber)
        self.fail_after = None
        self.truncate_to = None
        self.corrupt_writes = False
        self.rename_ok = True
        self.lie_size = None
        self.delete_ok = True
        self.fault_at = None            # raise OSError on this (1-based) operation: failure injected between operations
        self.op_count = 0
        self.faults = 0

    # -- plumbing
    def _run(self, name, *args):
        self.ops.append((name,) + args)
        self.op_count += 1
        if self.fault_at is not None and self.op_count == self.fault_at:
            self.faults += 1
            raise OSError("injected fault in " + name)
        hook = self.hooks.get(name)
        if hook:
            hook(self, *args)

    def _after(self, name, result, *args):
        hook = self.after.get(name)
        if hook:
            hook(self, result, *args)
        return result

    # -- Kodi-faithful operations
    def isdir(self, path):
        self._run("isdir", path)
        return path.rstrip("/") in self.dirs

    def exists(self, path):
        self._run("exists", path)
        return self._after("exists", path in self.files or path.rstrip("/") in self.dirs, path)

    def listdir(self, path):
        self._run("listdir", path)
        prefix = path.rstrip("/") + "/"
        return [], [p[len(prefix):] for p in self.files if p.startswith(prefix) and "/" not in p[len(prefix):]]

    def size(self, path):
        self._run("size", path)
        if path not in self.files:
            return None
        return self.lie_size if self.lie_size is not None else len(self.files[path])

    def read_chunks(self, path):
        self._run("read", path)
        view = memoryview(self.files[path])           # no whole-file copy: memory tests measure the code under test
        for i in range(0, len(view), 65536):
            yield bytes(view[i:i + 65536])

    def export_publisher(self, folder):
        """What ``XbmcVfsFs.export_publisher`` does: a URL is refused, a plain local path gets the real publisher."""
        kind, local = _local_target(folder)
        if kind == "network":
            raise TransferError("destination_unsupported")
        if kind != "local":
            raise TransferError("destination_unavailable")
        return LocalPublisher(local)

    def write_owned(self, path, chunks):
        """``xbmcvfs.File(path, "w")``: creates or silently truncates; the file is visible while being written."""
        self.mutations.append(("write", path))
        self._run("write", path)
        self.writes.append(path)
        if path in self.files:
            self.written_over.append(path)
        buffer = bytearray()
        self.files[path] = buffer
        for chunk in chunks:
            buffer.extend(chunk)
            if self.fail_after is not None and len(buffer) >= self.fail_after:
                raise OSError("connection lost")
        data = bytes(buffer)
        if self.corrupt_writes:
            data = data[:100] + bytes([data[100] ^ 0xFF]) + data[101:]
        if self.truncate_to is not None:
            data = data[:self.truncate_to]
        self.files[path] = data

    write_new = write_owned             # the baseline's name for the same Kodi operation

    def rename(self, source, destination):
        self.mutations.append(("rename", source, destination))
        self._run("rename", source, destination)
        if not self.rename_ok or source not in self.files:
            return False
        self.files[destination] = self.files.pop(source)        # replaces silently, like rename(2) / nfs_rename
        return self._after("rename", True, source, destination)

    def delete(self, path):
        self.mutations.append(("delete", path))
        self._run("delete", path)
        if not self.delete_ok:
            return False
        return self.files.pop(path, None) is not None


class FakeXbmcvfs:
    """A fake ``xbmcvfs`` module with the same semantics, for the production adapter."""

    class _Stat:
        def __init__(self, size): self._size = size
        def st_size(self): return self._size

    def __init__(self, fs):
        self.fs = fs
        self.opened_for_write = []

    def exists(self, path):
        return self.fs.exists(path)

    def listdir(self, path):
        return self.fs.listdir(path)

    def Stat(self, path):
        return self._Stat(self.fs.size(path))

    def rename(self, source, destination):
        return self.fs.rename(source, destination)

    def delete(self, path):
        return self.fs.delete(path)

    def File(self, path, mode="r"):
        outer = self

        class Handle:
            def __init__(self):
                self.data = bytearray()
                self.read_position = 0
                if mode == "w":
                    outer.opened_for_write.append(path)
                    outer.fs._run("write", path)
                    if path in outer.fs.files:
                        outer.fs.written_over.append(path)
                    outer.fs.files[path] = bytearray()
                else:
                    self.source = bytes(outer.fs.files[path])

            def readBytes(self, count):
                chunk = self.source[self.read_position:self.read_position + count]
                self.read_position += len(chunk)
                return bytearray(chunk)

            def write(self, data):
                outer.fs.files[path].extend(bytes(data))
                return True

            def close(self):
                pass

        return Handle()
