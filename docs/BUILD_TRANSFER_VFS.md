# Build transfer and Kodi VFS: what is (and is not) guaranteed

Applies to Export Build / Import Build (D-052). Verified 2026-12-11 by reading the Kodi sources for tag `21.3-Omega`
(the installed Kodi is 21.1) and current `master`: `xbmc/interfaces/legacy/File.h`, `ModuleXbmcvfs.cpp`,
`xbmc/filesystem/File.cpp`, `NFSFile.cpp`, `xbmc/platform/posix/filesystem/PosixFile.cpp` and `SMBFile.cpp`.
Nothing here was exercised against a real SMB/NFS share (see *Not proven*).

## What `xbmcvfs` provides

| Operation | Behaviour in Kodi | Consequence |
|---|---|---|
| `xbmcvfs.File(path, "w")` | `OpenForWrite(path, overwrite=true)`. Local (POSIX): `open(O_CREAT\|O_TRUNC)`. SMB: `smbc_creat` (create or truncate). NFS: `nfs_creat` in 21.x, `O_CREAT\|O_EXCL` in `master` (**the same call behaves differently by Kodi version**). | There is no exclusive create at the Python level. Creating a file never proves nobody else has the name, and may silently truncate theirs. |
| `File(...)` construction | The result of the open is **ignored**; a failed open does not raise. A failed write shows only as `write()` returning `False`; a failed read as an empty `readBytes()`. | Every write is read back and compared; a short or empty read is a failed transfer. |
| `xbmcvfs.rename` | `CFile::Rename` -> platform handler. POSIX `rename(2)` and `nfs_rename` **replace** an existing destination. SMB `smbc_rename` is whatever the bundled libsmbclient does. | No no-replace rename. A rename onto a name somebody else might own can destroy their file. |
| `exists` / `listdir` / `Stat` | Not atomic with anything, and may be served from Kodi's directory cache. | A check is a hint, never a guarantee, and a stale answer must not change what is deleted or overwritten. |
| No hard links, no `O_EXCL`, no locking, no `renameat2(RENAME_NOREPLACE)` | Not exposed. | A "no-replace" primitive cannot be built from the VFS; it can only be avoided. |

Local plain paths go through the same VFS (POSIX behaviour above), so the design below is used for local, SMB and NFS
destinations alike; no destination is silently dropped.

## The ownership rule

Because the VFS cannot make a name exclusive, **nothing this feature writes uses a name anybody else could have
chosen.** An export writes `<build name> <version> (<12 hex>).buildmanager.zip.partial` and renames it to the same name
without `.partial`, where the 12 hex digits (48 bits) are a fresh random token per export. That makes both names owned
by construction:

* creating (even truncating) the partial name, renaming onto the final name and deleting either name can only affect
  files this export created, whatever the VFS replace semantics are;
* the "exists" checks on the token names are defence in depth only; being non-atomic does not matter;
* a file that appears under the readable name (another exporter, a person copying by hand) is never examined for
  replacement, so it is never replaced or deleted.

An identical earlier export is recognised by a read-only scan of the folder for names of the same stem and token shape
(size, then SHA-256), so repeating an export neither duplicates nor overwrites anything.

After the rename the file is read back again. If it no longer matches what was verified immediately before the rename it
is **left alone** and the export reports failure: it may have been replaced by somebody else, and nothing that cannot be
proved to be ours is deleted. (A file verified byte for byte before the rename can only differ afterwards through the
storage or another actor; both cases are reported, neither is "fixed" by deleting.)

## Local temporary storage

Each operation creates its own `bm-export-*` / `bm-import-*` directory with `mkdtemp` under `transfer-tmp`, remembers
its identity (device and inode), and removes it only if that is still exactly the directory it made. `transfer-tmp`
itself must be a real directory (a link is refused). There is **no startup sweep**: nothing ever lists or removes
directories this operation did not create. Residual: directories of a process that was killed mid-operation stay behind
(inert, never read); they are small relative to a package but are not reclaimed automatically.

## Not proven

* Behaviour on a real SMB or NFS server (the guarantees above are by source reading and by simulations that implement
  the *weakest* semantics: truncating create, replacing rename, partial files visible while written, ambiguous results,
  faults injected at every call). A live check needs a share and a real Kodi session and was not part of this task.
* Directory-cache staleness in `exists`/`listdir` on real shares. The design tolerates it (it only affects whether an
  existing identical export is noticed, and whether an ambiguous rename result is settled as success).
* A killed export leaves its own invisible `.partial` file in the destination folder (never listed as a package).
