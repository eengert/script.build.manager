# Build transfer and Kodi VFS: what is (and is not) guaranteed

Applies to Export Build / Import Build (D-052, remaining corrections and network-export decision, 2026-12-11). Kodi behaviour verified by reading the
Kodi sources for tag `21.3-Omega` (the installed Kodi is 21.1) and current `master`: `xbmc/interfaces/legacy/File.h`,
`ModuleXbmcvfs.cpp`, `xbmc/filesystem/File.cpp`, `Directory.cpp`, `NFSFile.cpp`, `NFSDirectory.cpp`,
`xbmc/platform/posix/filesystem/PosixFile.cpp`, `SMBFile.cpp` and `SMBDirectory.cpp`. Nothing here was exercised against
a real SMB/NFS share (see *Not proven*).

## Product decision (Eric, 2026-12-11): direct network export is mandatory

An interim correction refused `smb://`/`nfs://` export because the VFS cannot make a write race-proof. Eric rejected that
limitation and every manual-copy workaround: **direct SMB/NFS export through Kodi VFS is a mandatory release
requirement, and the residual concurrency risk of a VFS without exclusive create or no-replace rename is explicitly
accepted** for network exports. The absolute race-proof ownership requirement is relaxed *only* for them; it is an
intentional product decision, not an open review item, and must not be re-raised as one.

## Supported destinations

| Destination | Import | Export |
|---|---|---|
| `smb://`, `nfs://` (and any other URL, or a `special://` path that does not translate to a local path) through Kodi VFS | yes | **yes, directly, best effort** (accepted risk below) |
| Local folder (plain absolute path, or `special://` that translates to one) whose filesystem passes the per-folder probe | yes | **yes, with the stronger exclusive guarantee** |
| Local folder that cannot prove exclusivity (FAT/exFAT, some FUSE/network mounts, an OS-mounted share whose driver lacks no-replace primitives) | yes | yes, best effort (same accepted-risk path as network; no deletion) |

No local destination, no extra server, no dependency and no manual step is required. The saved Build Transfer Folder
setting works as configured, for import and export alike.

## What is accepted, and what stays mandatory

**Accepted (network and non-probing destinations only).** Another actor that creates *exactly the 128-bit-random name
this export chose*, in the instant between its existence check and its write or rename, could be overwritten (the VFS
`File(.., "w")` truncates and `rename` replaces), and a half-written staging file is visible to others while it is
written. The name is 128 bits of fresh randomness, so this requires an actor that knows or guesses it within that window.

**Mandatory, all destinations, all tested** (`tests/test_build_transfer_network_export.py`, `tests/test_build_transfer.py`):

* names carry a fresh 128-bit random token and are never a name anybody else would choose; every write and rename names
  only such tokens;
* existing names are checked (best effort) and never intentionally replaced, including an existing package with the
  readable name or a token collision (another token is drawn); **the final name is checked again immediately before the
  rename, and if it is occupied (or the rename is refused because it became occupied) another unique name is used**;
* the staging name (`.partial`) is excluded from import discovery;
* size and SHA-256 are verified after the write and again after publication; a rename that reported failure but worked is
  recognised by looking; a published file that no longer verifies is **left alone** and reported;
* **the best-effort network path deletes nothing, ever.** Ownership of a staging file created through the VFS (a truncating
  create) cannot be proved, and an incomplete `.partial` left behind is harmless (never listed, never imported) while
  deleting another writer's file is not; a successful rename leaves nothing to clean up. A failed export may therefore
  leave one invisible `.partial` file, which is not retried or reclaimed automatically;
* failure is reported (`write_failed`, `destination_unavailable`, ...) and a retry works; a killed export leaves only its
  own invisible staging file;
* an identical earlier export is recognised (read-only scan, size then SHA-256) so repeating an export duplicates nothing;
* existing internal builds are never touched; privacy (nothing private is ever in a package) is unchanged.

**Stronger guarantee kept for local folders** (below): where the folder can prove it, a foreign file is never replaced,
whatever races.

## What `xbmcvfs` provides, and why it cannot be used for writing

| Operation | Behaviour in Kodi | Consequence |
|---|---|---|
| `xbmcvfs.File(path, "w")` | `OpenForWrite(path, overwrite=true)`. Local (POSIX): `open(O_CREAT\|O_TRUNC)`. SMB: `smbc_creat` (create or truncate). NFS: `nfs_creat` in 21.x, `O_CREAT\|O_EXCL` in `master` (**the same call differs by Kodi version**). | No exclusive create at the Python level; creating a file never proves nobody else has the name and may silently truncate theirs. |
| `File(...)` construction | The result of the open is **ignored**; a failed open does not raise. | A failed write only shows as `write()` returning `False`. |
| `xbmcvfs.rename` | `CFile::Rename` -> POSIX `rename(2)`, `nfs_rename`, `smbc_rename`. | Replaces an existing destination (SMB: whatever the bundled libsmbclient does). No no-replace rename. |
| `xbmcvfs.mkdir` | `CDirectory::Create` -> `CSMBDirectory::Create` / `CNFSDirectory::Create`. | **Not exclusive.** `SMBDirectory.cpp`: `success = (result == 0 \|\| EEXIST == errno)`; `NFSDirectory.cpp`: `success = (ret == 0 \|\| -EEXIST == ret)`. An existing directory is reported as success, exactly as a newly created one, so a directory cannot be used as an exclusive reservation either. |
| `exists` / `listdir` / `Stat` | Not atomic with anything; may be served from Kodi's directory cache. | A check is a hint, never a guarantee. |
| No hard links, no `O_EXCL`, no locking, no `renameat2(RENAME_NOREPLACE)` | Not exposed. | A no-replace primitive cannot be built from the VFS. |

The best-effort publisher (`BestEffortPublisher`) therefore never tries to be race-proof: it draws a 128-bit token for the
staging name and checks that it does not exist, writes the staging file, verifies it by reading it back, draws a final
name, re-checks that it does not exist immediately before the rename, renames, and verifies the final file. It never
deletes anything. The stronger local publisher below is untouched and still removes only inodes it created.

## The stronger guarantee for local folders

`resources/lib/local_publish.py`, chosen by `build_transfer.choose_publisher` for local folders (a probe failure falls back to the best-effort publisher; a transient I/O error in the probe fails the export instead of downgrading it):

1. **The folder is held by descriptor.** It is opened once; every later operation is relative to that descriptor, so
   re-pointing the path (a swapped directory, a new symlink) cannot redirect a single write.
2. **The mechanism is proved in that folder before any work.** A probe creates two throw-away files with `O_EXCL`,
   publishes one to a free name, and requires the same operation to *refuse* an existing name. Candidates, in order:
   `link` (EEXIST), then the kernel's no-replace rename (`renameatx_np` with `RENAME_EXCL` on macOS, `renameat2` with
   `RENAME_NOREPLACE` on Linux/Android). A folder where none passes (including a mechanism that would replace) falls back to
   the best-effort publisher; a folder that cannot even create a file (permissions, read-only, full) is `write_failed`.
   The probe's own files are removed by identity.
3. **The staging file is created with `O_CREAT|O_EXCL|O_NOFOLLOW`.** The call fails if anything holds the name, including
   a symlink, so a created file is provably this export's.
4. **Content is verified through the descriptor that wrote it** (digest while writing, `fsync`, read-back), and the
   staging name is checked to still be that inode before publication.
5. **Publication never replaces.** If another actor holds the final name (a file, a symlink, a directory) the operation
   refuses and a different name is tried; the foreign entry is never touched. After publication the final name is
   checked to be this export's inode.
6. **Nothing not provably ours is removed.** Staging and probe files are unlinked only while still the inode this
   export created; a published name that no longer verifies is **left alone** and the export reports failure.

Residual, inherent to POSIX and not claimed away: `unlink` and `rename` take names, so an actor with write access to the
destination folder can swap an entry between a check and the following call. The checks make such a swap visible (the
export fails, the entry is left alone); no primitive closes it. A killed export can leave its own `.partial` or
`.bm-probe-*` file (never listed as a package).

An identical earlier export is recognised by a read-only scan of the folder for names of the same stem and token shape
(size, then SHA-256), so repeating an export neither duplicates nor overwrites anything.

## Operation-private temporary directories

`resources/lib/transfer_work.py` (`OwnedWork`). The temporary root (`transfer-tmp`) is opened once, a link in its final
component is refused, and the descriptor is the anchor. The working directory is created with `mkdir` relative to it
(exclusive: an existing name fails), opened without following links, and checked (identity, owner, empty). Files and
sub-directories are created and opened only relative to descriptors (`O_EXCL|O_NOFOLLOW`); the **package ZIP is read
through the descriptor it was written with**, configuration members are held in memory (the whole build is validated in
memory), and only add-on package files are staged on disk. Cleanup removes exactly the entries this operation created,
only while each is still the same inode, never recursively by path, never across a link or a mount, and `rmdir` only
removes an empty directory, so a directory holding anything foreign is **preserved**. There is no startup sweep.
Platforms without descriptor-relative file operations fail closed (nothing is created).

## ZIP memory boundary

`resources/lib/zip_guard.py` bounds a ZIP's own metadata **before** `zipfile.ZipFile` sees it, because `ZipFile` reads
`size_cd` bytes in one call (a buffer sized by the archive's claim) and builds one `ZipInfo` per central record until
those bytes are used up, ignoring the declared entry count. The guard selects the end record exactly as `zipfile` does,
refuses ZIP64 explicitly (end locator, `0xFFFF`/`0xFFFFFFFF` markers, ZIP64 extra fields; nothing Build Manager writes or
accepts is large enough to need it), checks the declared entry count and central-directory size against limits, and
streams the central records in O(1) memory, requiring exactly the declared number of whole records to fill exactly the
declared size. Applied to the transfer package (4,000 members, 2 MiB directory) and to every add-on ZIP validated,
stored, extracted or published through `addon_zip` (20,000 entries, 8 MiB directory). Measured on the baseline: a 9.4 MB
archive declaring one entry cost 73 MB and 4 s; a 400 MB sparse file declaring a 400 MB directory cost 428 MB resident.

## Not proven

* Behaviour on a real SMB or NFS server, including whether `xbmcvfs.exists`/`Stat` agree with what was just written
  (the VFS facts above are by source reading; the export is exercised against simulations with the weakest semantics:
  truncating create, replacing rename, visible partial files, faults at every operation, and a disk-backed double), and
  whether a given OS-mounted share passes the probe, which is decided at run time in the chosen folder.
* Filesystems without hard links (FAT/exFAT) were exercised by injecting the errno such filesystems return (`ENOTSUP`,
  `EPERM`, `EINVAL`), not on a real FAT volume (volume creation is not available in the sandbox used for this work).
* Windows: the exclusive-export and anchored temp code requires POSIX descriptor-relative operations and fails closed
  elsewhere (the Build Library itself already requires POSIX).
* Directory-cache staleness in `exists`/`listdir` on real shares: tolerated (it only affects whether an existing
  identical export is noticed).
