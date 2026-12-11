"""D-052 remaining corrections (independent re-review NOT PASS): one reproduction per remaining blocker, kept as
regression tests, using REAL filesystem primitives wherever they exist (real directories, ``O_EXCL``, ``link``,
``renameatx_np``/``renameat2``, real symlinks, real threads, a sparse file); no mock assumes a guarantee the platform
lacks. Offline: no Kodi, no network, no real profile.

1 export ownership        local folders: exclusive create + no-replace publication, probed per folder (the stronger
                          guarantee, kept); smb:// and nfs:// (and folders that cannot prove it): best effort under
                          Eric's accepted-risk decision, see tests/test_build_transfer_network_export.py
2 temp directory          descriptor-anchored creation, use and cleanup; uncertain directories preserved
3 ZIP memory boundary     end record and central directory bounded before ``zipfile`` sees an archive; ZIP64 refused
"""
import errno
import gc
import hashlib
import io
import os
import re
import secrets
import stat
import struct
import threading
import tracemalloc
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from resources.lib import addon_zip
from resources.lib import build_transfer as bt
from resources.lib import local_publish as lp
from resources.lib import transfer_work as tw
from resources.lib.artifacts import ArtifactStore, ArtifactValidationError, validate_addon_zip
from resources.lib.build_library import BuildLibrary
from resources.lib.build_transfer import (
    LocalFs, LocalPublisher, SUFFIX, TransferError, XbmcVfsFs, export_build, import_package, list_packages,
    package_filename,
)
from resources.lib.zip_guard import ZipMetadataError, inspect_zip
from tests.kodi_vfs_fake import FakeXbmcvfs, KodiFs
from tests.test_build_transfer import Fixture, SmbFixture
from tests.test_build_transfer_d052_adversarial import DiskXbmcvfs

TOKENS = [c * 32 for c in "0abcdef123456"]
LINKS = lp.MECHANISMS[0]
RENAMES = lp.MECHANISMS[1]


def token_sequence(values):
    """``secrets.token_hex`` as seen by local_publish: the first calls (staging/final names) are scripted."""
    queue = list(values)
    return lambda n: queue.pop(0) if queue and n == 16 else os.urandom(n).hex()


class FaultyOs:
    """``os`` as one module sees it, with chosen functions replaced (everything else is the real thing)."""

    def __init__(self, **overrides):
        self.overrides = overrides

    def __getattr__(self, name):
        return self.overrides.get(name, getattr(os, name))


class RemainingFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.stem = package_filename(self.entry.display_name, self.entry.build_version)[:-len(SUFFIX)]
        self.dest = Path(self.folder)

    def name(self, token, suffix=SUFFIX):
        return f"{self.stem} ({token}){suffix}"

    def export_here(self, **kw):
        return export_build(self.source.library, self.source.artifacts, self.entry.entry_id,
                            kw.pop("folder", self.folder), kw.pop("fs", self.fs), kw.pop("tmp", self.tmp / "work"))

    def assert_only_whole_packages(self, folder=None, allowed=()):
        folder = Path(folder or self.dest)
        for entry in sorted(folder.iterdir()):
            if entry.name in allowed:
                continue
            self.assertTrue(entry.name.endswith(SUFFIX), f"unexpected leftover {entry.name}")
            with zipfile.ZipFile(entry) as archive:
                self.assertIsNone(archive.testzip())


# ==== 1. export ownership ===================================================================================================

class ExportExclusivityTests(RemainingFixture):
    def test_mechanism_is_proven_in_the_folder_and_leaves_nothing_behind(self):
        with lp.LocalFolder(self.folder) as folder:
            self.assertIn(folder.mechanism[0], ("link", "rename"))
        self.assertEqual([], os.listdir(self.folder))                                  # probe files removed

    def test_a_foreign_file_arriving_at_the_final_name_just_before_publication_is_never_replaced(self):
        """Reviewer finding 1: random names are not exclusive. The foreign file takes our final name right before the
        publishing call; ``link`` refuses, the foreign bytes survive, another name is used."""
        foreign = self.dest / self.name(TOKENS[1])
        real = lp._link_noreplace

        def racing(fd, source, target):
            if target == foreign.name:
                foreign.write_bytes(b"FOREIGN")
            return real(fd, source, target)

        with mock.patch.object(lp, "MECHANISMS", (("link", racing, True),)), \
                mock.patch.object(lp.secrets, "token_hex", token_sequence(TOKENS)):
            result = self.export_here()
        self.assertEqual(b"FOREIGN", foreign.read_bytes())
        self.assertEqual(self.name(TOKENS[2]), result.filename)
        self.assert_only_whole_packages(allowed=(foreign.name,))

    def test_the_same_race_with_the_kernels_no_replace_rename(self):
        foreign = self.dest / self.name(TOKENS[1])
        real = lp._rename_noreplace

        def racing(fd, source, target):
            if target == foreign.name:
                foreign.write_bytes(b"FOREIGN")
            return real(fd, source, target)

        with mock.patch.object(lp, "MECHANISMS", (("rename", racing, False),)), \
                mock.patch.object(lp.secrets, "token_hex", token_sequence(TOKENS)):
            result = self.export_here()
        self.assertEqual(b"FOREIGN", foreign.read_bytes())
        self.assertEqual(self.name(TOKENS[2]), result.filename)
        self.assert_only_whole_packages(allowed=(foreign.name,))

    def test_a_foreign_file_that_already_holds_the_staging_name_is_never_touched(self):
        foreign = self.dest / self.name(TOKENS[0], SUFFIX + ".partial")
        foreign.write_bytes(b"FOREIGN IN PROGRESS")
        with mock.patch.object(lp.secrets, "token_hex", token_sequence(TOKENS)):
            result = self.export_here()
        self.assertEqual(b"FOREIGN IN PROGRESS", foreign.read_bytes())
        self.assertNotEqual(foreign.name, result.filename)
        self.assert_only_whole_packages(allowed=(foreign.name,))

    def test_a_symlink_on_the_staging_name_is_not_followed(self):
        victim = self.tmp / "victim.txt"
        victim.write_bytes(b"VICTIM")
        link = self.dest / self.name(TOKENS[0], SUFFIX + ".partial")
        os.symlink(victim, link)
        with mock.patch.object(lp.secrets, "token_hex", token_sequence(TOKENS)):
            self.export_here()
        self.assertEqual(b"VICTIM", victim.read_bytes())
        self.assertTrue(link.is_symlink())

    def test_a_symlink_on_the_final_name_is_never_replaced(self):
        victim = self.tmp / "victim2.txt"
        victim.write_bytes(b"VICTIM")
        link = self.dest / self.name(TOKENS[1])
        os.symlink(victim, link)
        with mock.patch.object(lp.secrets, "token_hex", token_sequence(TOKENS)):
            result = self.export_here()
        self.assertTrue(link.is_symlink())
        self.assertEqual(b"VICTIM", victim.read_bytes())
        self.assertEqual(self.name(TOKENS[2]), result.filename)

    def test_the_staging_name_swapped_for_a_foreign_file_is_not_published_and_not_deleted(self):
        """Between verification and publication somebody replaces OUR staging name with theirs."""
        real = lp.LocalFolder._require_name
        swapped = []

        def swap_then_check(folder, name, identity):
            if not swapped:
                swapped.append(name)
                os.unlink(self.dest / name)
                (self.dest / name).write_bytes(b"FOREIGN SWAP")
            return real(folder, name, identity)

        with mock.patch.object(lp.LocalFolder, "_require_name", swap_then_check):
            with self.assertRaises(TransferError) as caught:
                self.export_here()
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual(b"FOREIGN SWAP", (self.dest / swapped[0]).read_bytes())      # preserved, never published
        self.assertEqual([swapped[0]], os.listdir(self.dest))

    def test_a_foreign_file_that_replaces_our_staging_name_after_publication_is_never_deleted(self):
        real = lp.LocalFolder._remove_if_ours
        done = []

        def foreign_first(folder, name, identity):
            if name.endswith(".partial") and not done:
                done.append(name)
                os.unlink(self.dest / name)
                (self.dest / name).write_bytes(b"FOREIGN AFTER LINK")
            return real(folder, name, identity)

        with mock.patch.object(lp.LocalFolder, "_remove_if_ours", foreign_first):
            result = self.export_here()
        self.assertEqual("written", result.status)
        self.assertEqual(b"FOREIGN AFTER LINK", (self.dest / done[0]).read_bytes())

    def test_the_destination_path_swapped_for_a_symlink_mid_export_redirects_nothing(self):
        """Path substitution: the folder is held by descriptor, so re-pointing its path writes nowhere else."""
        victim = self.tmp / "victim-dir"
        victim.mkdir()
        moved = self.tmp / "moved-dest"
        real = lp.LocalFolder._write_verified

        def swap(descriptor, source, digest, size):
            os.rename(self.dest, moved)
            os.symlink(victim, self.dest)
            return real(descriptor, source, digest, size)

        with mock.patch.object(lp.LocalFolder, "_write_verified", staticmethod(swap)):
            result = self.export_here()
        self.assertEqual([], os.listdir(victim))                                      # nothing went through the link
        self.assertEqual([result.filename], os.listdir(moved))
        self.assert_only_whole_packages(moved)

    def test_the_rename_mechanism_publishes_on_this_filesystem(self):
        with mock.patch.object(lp, "MECHANISMS", (RENAMES,)):
            result = self.export_here()
        self.assertEqual([result.filename], os.listdir(self.dest))
        self.assert_only_whole_packages()

    def test_two_real_threads_exporting_to_one_folder_both_survive_whole(self):
        barrier = threading.Barrier(2, timeout=30)
        real = lp.LocalFolder._write_verified

        def rendezvous(descriptor, source, digest, size):
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            return real(descriptor, source, digest, size)

        results, errors = [], []

        def run():
            try:
                results.append(self.export_here())
            except Exception as exc:                                                  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(lp.LocalFolder, "_write_verified", staticmethod(rendezvous)):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual([], errors)
        names = sorted(os.listdir(self.dest))
        self.assertEqual(sorted(r.filename for r in results if r.status == "written"), [n for n in names])
        self.assertTrue(1 <= len(names) <= 2)
        self.assert_only_whole_packages()


class ExportFaultInjectionTests(RemainingFixture):
    def test_a_failure_at_every_single_filesystem_call_is_safe(self):
        """The Nth ``os`` call made by the publisher fails. Whatever happens, a foreign file is untouched, no damaged
        package is ever visible under a final name, and a failed export leaves no staging or probe file of ours."""
        foreign = self.dest / "foreign.buildmanager.zip"
        foreign.write_bytes(b"FOREIGN")
        calls = []

        def counting(name):
            real = getattr(os, name)

            def wrapper(*a, **k):
                calls.append(name)
                return real(*a, **k)
            return wrapper

        names = ("open", "write", "fsync", "fstat", "stat", "link", "unlink", "read", "lseek", "close")
        with mock.patch("resources.lib.local_publish.os", FaultyOs(**{n: counting(n) for n in names})):
            self.export_here()
        total = len(calls)
        self.assertGreater(total, 10)
        for target in range(1, total + 1):
            for entry in list(self.dest.iterdir()):
                if entry != foreign:
                    entry.unlink()
            count = [0]

            def failing(name):
                real = getattr(os, name)

                def wrapper(*a, **k):
                    count[0] += 1
                    if count[0] == target:
                        raise OSError(errno.EIO, "injected")
                    return real(*a, **k)
                return wrapper

            with self.subTest(failing_call=target, of=total):
                with mock.patch("resources.lib.local_publish.os", FaultyOs(**{n: failing(n) for n in names})):
                    try:
                        self.export_here()
                        succeeded = True
                    except TransferError as exc:
                        self.assertIn(exc.code, ("write_failed", "destination_unavailable"))
                        succeeded = False
                self.assertEqual(b"FOREIGN", foreign.read_bytes())
                for entry in self.dest.iterdir():
                    if entry == foreign:
                        continue
                    if entry.name.endswith(SUFFIX):
                        with zipfile.ZipFile(entry) as archive:                       # a final name is always whole
                            self.assertIsNone(archive.testzip())
                    else:
                        # Only this operation's own staging or probe names may remain, and only when the fault hit
                        # the very call that would have removed them. Nothing else is ever left or touched.
                        self.assertRegex(entry.name, r"^(\.bm-probe-[0-9a-f]+-[abt]|.+" + re.escape(SUFFIX) + r"\.partial)$")
                self.assertEqual([], os.listdir(self.tmp / "work"))


class LocalFallbackTests(RemainingFixture):
    """A local folder that cannot prove exclusivity is not refused: it is exported to with the best-effort publisher
    (accepted risk), after the probe's own throw-away files are removed."""

    def assert_falls_back(self):
        built = []
        real = bt.write_package
        with mock.patch.object(bt, "write_package", lambda *a, **k: built.append(1) or real(*a, **k)):
            result = self.export_here()
        self.assertEqual("written", result.status)
        self.assertEqual(1, len(built))
        self.assertEqual([result.filename], os.listdir(self.dest))                     # probe files gone, nothing else
        self.assert_only_whole_packages()
        self.assertEqual([], os.listdir(self.tmp / "work"))

    def test_a_folder_where_neither_hard_links_nor_no_replace_rename_work(self):
        """What FAT/exFAT volumes and some network mounts answer."""
        def no_link(fd, source, target):
            raise lp.PublishUnsupported("link")

        def no_rename(fd, source, target):
            raise lp.PublishUnsupported("rename")

        with mock.patch.object(lp, "MECHANISMS", (("link", no_link, True), ("rename", no_rename, False))):
            self.assert_falls_back()

    def test_the_real_errno_a_filesystem_without_links_returns(self):
        for code in (errno.ENOTSUP, errno.EPERM, errno.EINVAL):
            with self.subTest(errno=errno.errorcode[code]):
                def fails(*a, **k):
                    raise OSError(code, os.strerror(code))
                with mock.patch.object(lp, "os", FaultyOs(link=fails)), mock.patch.object(lp, "MECHANISMS", (LINKS,)):
                    self.assert_falls_back()
                    for entry in os.listdir(self.dest):
                        os.unlink(self.dest / entry)

    def test_a_platform_without_the_means_for_a_mechanism_falls_back(self):
        def broken(fd, source, target):
            raise ImportError("no ctypes here")

        with mock.patch.object(lp, "MECHANISMS", (("rename", broken, False),)):
            self.assert_falls_back()

    def test_a_mechanism_that_replaces_an_existing_name_is_rejected_by_the_probe(self):
        """Plain rename(2) replaces: exactly what the strong publisher must never use. The probe catches it."""
        def replacing(fd, source, target):
            os.replace(source, target, src_dir_fd=fd, dst_dir_fd=fd)

        with mock.patch.object(lp, "MECHANISMS", (("replace", replacing, False),)):
            self.assert_falls_back()

    def test_a_platform_without_descriptor_relative_operations_falls_back(self):
        with mock.patch.object(lp, "_SUPPORTED", False):
            self.assert_falls_back()

    def test_the_probe_distinguishes_unsupported_from_unwritable(self):
        self.dest.chmod(0o500)
        self.addCleanup(self.dest.chmod, 0o700)
        if os.access(self.dest, os.W_OK):
            self.skipTest("running with privileges that ignore directory permissions")
        with self.assertRaises(TransferError) as caught:
            self.export_here()
        self.assertEqual("write_failed", caught.exception.code)                        # not a silent fallback

    def test_not_a_directory_and_missing_folder(self):
        plain = self.tmp / "plain-file"
        plain.write_bytes(b"x")
        for folder in (str(plain), str(self.tmp / "nowhere"), "relative/dir"):
            with self.subTest(folder=folder), self.assertRaises(TransferError) as caught:
                self.export_here(folder=folder)
            self.assertEqual("destination_unavailable", caught.exception.code)
        self.assertEqual([], os.listdir(self.tmp / "work"))

    def test_strong_publication_is_used_whenever_the_folder_can_prove_it(self):
        used = []
        real = lp.LocalFolder.publish
        with mock.patch.object(lp.LocalFolder, "publish", lambda *a, **k: used.append(1) or real(*a, **k)):
            self.export_here()
        self.assertEqual([1], used)


class VfsDestinationTests(Fixture):
    """smb:// and nfs:// through Kodi VFS: exported directly (best effort, accepted risk); imports unchanged."""

    def test_smb_nfs_and_other_urls_are_exported_directly_with_128_bit_names_only(self):
        for folder in ("smb://nas/share/Builds", "nfs://10.0.0.5/export/builds", "SMB://NAS/x"):
            with self.subTest(folder=folder):
                share = KodiFs((folder,))
                share.files[folder + "/precious.buildmanager.zip"] = b"keep"
                result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id, folder, share,
                                      self.tmp / "work")
                self.assertEqual("written", result.status)
                self.assertEqual(b"keep", share.files[folder + "/precious.buildmanager.zip"])
                for kind, *paths in share.mutations:
                    for path in paths:
                        self.assertRegex(path, r" \([0-9a-f]{32}\)\.buildmanager\.zip(\.partial)?$")
                self.assertEqual([], share.written_over)
        self.assertEqual([], os.listdir(self.tmp / "work"))

    def test_the_production_adapter_writes_through_xbmcvfs_to_network_folders(self):
        share = KodiFs(("smb://nas/builds",))
        vfs = FakeXbmcvfs(share)
        result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id, "smb://nas/builds",
                              XbmcVfsFs(vfs), self.tmp / "work")
        self.assertTrue(vfs.opened_for_write)
        self.assertEqual("written", result.status)

    def test_special_paths_that_translate_to_local_folders_use_the_strong_publisher(self):
        class Vfs:
            @staticmethod
            def translatePath(path):
                return str(Path(self.folder) / path.split("://", 1)[1])

        (Path(self.folder) / "home" / "transfer").mkdir(parents=True)
        adapter = XbmcVfsFs(DiskXbmcvfs({}))
        adapter.vfs.translatePath = Vfs.translatePath
        used = []
        real = lp.LocalFolder.publish
        with mock.patch.object(lp.LocalFolder, "publish", lambda *a, **k: used.append(1) or real(*a, **k)):
            result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id,
                                  "special://home/transfer", adapter, self.tmp / "work")
        self.assertEqual("written", result.status)
        self.assertEqual([1], used)
        self.assertEqual([result.filename], os.listdir(Path(self.folder) / "home" / "transfer"))

    def test_special_paths_that_do_not_translate_go_through_the_vfs(self):
        share = KodiFs(("special://profile/x",))
        result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id, "special://profile/x",
                              share, self.tmp / "work")
        self.assertEqual("written", result.status)
        self.assertEqual(1, len([p for p in share.files if p.endswith(SUFFIX)]))

    def test_importing_from_smb_nfs_still_works(self):
        data = self.read(self.export().path)
        for folder in ("smb://nas/share/Builds", "nfs://10.0.0.5/export/builds"):
            share = KodiFs((folder,))
            share.files[folder + "/B 1.0.0" + SUFFIX] = data
            library = BuildLibrary(self.tmp / ("lib-" + folder[:3]))
            store = ArtifactStore(self.tmp / ("store-" + folder[:3]))
            self.assertEqual("imported", import_package(folder + "/B 1.0.0" + SUFFIX, share, library, store,
                                                        self.tmp / "work").status)
            self.assertEqual([], share.mutations)


# ==== 2. temporary directory containment ====================================================================================

class AnchoredWorkTests(RemainingFixture):
    def work_root(self):
        root = self.tmp / "anchored-root"
        root.mkdir(exist_ok=True)
        return root

    def test_the_directory_is_private_and_created_exclusively(self):
        root = self.work_root()
        with tw.OwnedWork(root, "bm-test-") as work:
            (name,) = os.listdir(root)
            self.assertTrue(name.startswith("bm-test-"))
            info = os.lstat(root / name)
            self.assertTrue(stat.S_ISDIR(info.st_mode))
            self.assertEqual(0o700, stat.S_IMODE(info.st_mode))
        self.assertEqual([], os.listdir(root))

    def test_a_symlinked_root_is_refused_before_any_work(self):
        victim = self.tmp / "victim-root"
        victim.mkdir()
        (victim / "precious").write_bytes(b"keep")
        link = self.tmp / "linked-root"
        os.symlink(victim, link)
        with self.assertRaises(TransferError):
            self.export_here(tmp=link)
        self.assertEqual(["precious"], os.listdir(victim))

    def test_relative_and_missing_roots_are_refused(self):
        for root in ("relative/path", str(self.tmp / "nowhere")):
            with self.subTest(root=root), self.assertRaises(tw.WorkError):
                tw.OwnedWork(root, "bm-").__enter__()

    def test_unsupported_platform_fails_closed_and_creates_nothing(self):
        root = self.work_root()
        with mock.patch.object(tw, "_SUPPORTED", False), self.assertRaises(tw.WorkError):
            tw.OwnedWork(root, "bm-").__enter__()
        self.assertEqual([], os.listdir(root))

    def test_the_name_swapped_for_a_foreign_directory_before_cleanup_preserves_the_foreign_directory(self):
        """Reviewer finding 2: path-substitution race at cleanup. Baseline ``shutil.rmtree(path)`` deleted the foreign
        directory; descriptor-anchored cleanup compares identity and only ever rmdirs an empty directory."""
        root = self.work_root()
        victim = self.tmp / "victim-cleanup"
        victim.mkdir()
        (victim / "precious.txt").write_bytes(b"KEEP ME")
        with tw.OwnedWork(root, "bm-test-") as work:
            work.create_file(("a", "b.bin")).close()
            name = os.listdir(root)[0]
            os.rename(root / name, root / (name + ".moved"))
            os.rename(victim, root / name)                                            # the name is somebody else's now
        self.assertEqual(b"KEEP ME", (root / name / "precious.txt").read_bytes())
        self.assertFalse((root / (name + ".moved") / "a" / "b.bin").exists())         # ours, still reachable by fd: removed

    def test_the_swap_between_the_identity_check_and_the_final_removal_cannot_delete_data(self):
        root = self.work_root()
        victim = self.tmp / "victim-window"
        victim.mkdir()
        (victim / "precious.txt").write_bytes(b"KEEP ME")
        real = tw.OwnedWork._remove_root_entry

        def swapping(work):
            name = work._name
            os.rename(root / name, root / (name + ".moved"))
            os.rename(victim, root / name)
            return real(work)

        with mock.patch.object(tw.OwnedWork, "_remove_root_entry", swapping):
            with tw.OwnedWork(root, "bm-test-"):
                pass
        survivors = [p for p in root.iterdir() if (p / "precious.txt").exists()]
        self.assertEqual(1, len(survivors))
        self.assertEqual(b"KEEP ME", (survivors[0] / "precious.txt").read_bytes())

    def test_only_what_the_operation_created_is_removed(self):
        root = self.work_root()
        with tw.OwnedWork(root, "bm-test-") as work:
            work.create_file(("mine.bin",)).close()
            (root / os.listdir(root)[0] / "foreign.bin").write_bytes(b"dropped in by somebody else")
        (leftover,) = os.listdir(root)
        self.assertEqual(["foreign.bin"], os.listdir(root / leftover))                # preserved; directory kept too

    def test_a_file_replaced_by_another_inode_is_not_deleted(self):
        root = self.work_root()
        with tw.OwnedWork(root, "bm-test-") as work:
            work.create_file(("mine.bin",)).close()
            path = root / os.listdir(root)[0] / "mine.bin"
            path.unlink()
            path.write_bytes(b"somebody else's file under our name")
        (leftover,) = os.listdir(root)
        self.assertEqual(b"somebody else's file under our name", (root / leftover / "mine.bin").read_bytes())

    def test_a_subdirectory_replaced_by_a_link_is_never_followed(self):
        root = self.work_root()
        victim = self.tmp / "victim-sub"
        victim.mkdir()
        (victim / "precious.txt").write_bytes(b"KEEP ME")
        with tw.OwnedWork(root, "bm-test-") as work:
            work.create_file(("sub", "mine.bin")).close()
            sub = root / os.listdir(root)[0] / "sub"
            for entry in sub.iterdir():
                entry.unlink()
            sub.rmdir()
            os.symlink(victim, sub)
        self.assertEqual(["precious.txt"], os.listdir(victim))

    def test_files_cannot_be_created_through_a_planted_link_or_over_an_existing_name(self):
        root = self.work_root()
        victim = self.tmp / "victim-create"
        victim.mkdir()
        with tw.OwnedWork(root, "bm-test-") as work:
            directory = root / os.listdir(root)[0]
            os.symlink(victim, directory / "trap")
            with self.assertRaises(tw.WorkError):
                work.create_file(("trap", "x.bin"))
            (directory / "taken.bin").write_bytes(b"x")
            with self.assertRaises(tw.WorkError):
                work.create_file(("taken.bin",))
            for bad in (("",), ("..", "x"), ("a/b",), ("a\x00b",), (), "str", ("a", ".")):
                with self.subTest(bad=bad), self.assertRaises(tw.WorkError):
                    work.create_file(bad)
        self.assertEqual([], os.listdir(victim))

    def test_a_directory_that_cannot_be_proved_ours_is_preserved(self):
        root = self.work_root()
        real_uid = os.getuid()
        with mock.patch.object(tw.os, "getuid", lambda: real_uid + 1):               # owner check fails: "not provably ours"
            with self.assertRaises(tw.WorkError):
                tw.OwnedWork(root, "bm-test-").__enter__()
        self.assertEqual(1, len(os.listdir(root)))                                    # left exactly as created, not deleted

    def test_neighbouring_operations_and_leftovers_are_never_touched(self):
        root = self.tmp / "work"
        neighbour = root / "bm-export-NEIGHBOUR"
        neighbour.mkdir()
        (neighbour / "package.zip").write_bytes(b"not ours")
        self.export_here()
        self.assertEqual(b"not ours", (neighbour / "package.zip").read_bytes())
        self.assertEqual(["bm-export-NEIGHBOUR"], os.listdir(root))

    def test_service_creation_never_sweeps_other_operations_directories(self):
        root = self.tmp / "install-root"
        live = root / "transfer-tmp" / "bm-import-LIVEOPERATION"
        live.mkdir(parents=True)
        (live / "package.zip").write_bytes(b"another running operation")
        with mock.patch("resources.lib.frozen_install.default_frozen_install_root", return_value=str(root)), \
                mock.patch("resources.lib.build_library.default_build_library", return_value=self.library_b), \
                mock.patch.dict("sys.modules", {"xbmcvfs": mock.Mock()}):
            bt.runtime_transfer_service(mock.Mock())
        self.assertEqual(b"another running operation", (live / "package.zip").read_bytes())


class PathSubstitutionDuringOperationsTests(RemainingFixture):
    """Re-point the operation directory's NAME at a foreign directory at each stage of a real export and import: the
    operation keeps using the directory it holds, writes nothing into the foreign one, and still completes."""

    def swap(self, work_root, victim):
        for entry in list(work_root.iterdir()):
            if entry.name.startswith(("bm-export-", "bm-import-")) and not entry.name.endswith(".moved"):
                os.rename(entry, str(entry) + ".moved")
                os.symlink(victim, entry)

    def test_import_is_unaffected_by_a_swap_at_every_stage(self):
        data = self.read(self.export().path)
        path = self.put("Build 1.0.0" + SUFFIX, data)
        work_root = self.tmp / "work"
        stages = {
            "ZipFile": (zipfile, "ZipFile"),
            "validate_public_bundle": (BuildLibrary, "validate_public_bundle"),
            "import_zip": (ArtifactStore, "import_zip"),
            "register_bundle": (BuildLibrary, "register_bundle"),
        }
        for label, (owner, attribute) in stages.items():
            with self.subTest(stage=label):
                victim = self.tmp / ("victim-" + label)
                victim.mkdir()
                self.library_b = BuildLibrary(self.tmp / ("lib-" + label))
                self.store_b = ArtifactStore(self.tmp / ("store-" + label))
                real = getattr(owner, attribute)
                done = []

                def hooked(*a, __real=real, __done=done, __victim=victim, **k):
                    if not __done:
                        __done.append(1)
                        self.swap(work_root, __victim)
                    return __real(*a, **k)

                with mock.patch.object(owner, attribute, hooked):
                    result = import_package(path, self.fs, self.library_b, self.store_b, work_root)
                self.assertEqual(("imported", self.entry.entry_id), (result.status, result.entry_id))
                self.assertEqual([], os.listdir(victim))
                for leftover in list(work_root.iterdir()):                            # only our .moved dir and the link
                    if leftover.is_symlink():
                        leftover.unlink()

    def test_export_is_unaffected_by_a_swap_after_the_package_is_built(self):
        victim = self.tmp / "victim-export"
        victim.mkdir()
        real = bt.write_package
        work_root = self.tmp / "work"

        def swapping(*a, **k):
            info = real(*a, **k)
            self.swap(work_root, victim)
            return info

        with mock.patch.object(bt, "write_package", swapping):
            result = self.export_here()
        self.assertEqual([], os.listdir(victim))
        self.assertEqual([result.filename], os.listdir(self.dest))
        self.assert_only_whole_packages()


# ==== 3. ZIP memory boundary ================================================================================================

_CENTRAL = struct.Struct("<4s4B4HL2L5H2L")
_END = struct.Struct("<4s4H2LH")


def central_record(name=b"a", **overrides):
    fields = dict(version=20, system=0, needed=20, reserved=0, flags=0, method=0, time=0, date=0, crc=0, csize=0,
                  size=0, extra_length=0, comment_length=0, disk=0, internal=0, external=0, offset=0)
    fields.update(overrides)
    return _CENTRAL.pack(b"PK\x01\x02", fields["version"], fields["system"], fields["needed"], fields["reserved"],
                         fields["flags"], fields["method"], fields["time"], fields["date"], fields["crc"],
                         fields["csize"], fields["size"], len(name), fields["extra_length"], fields["comment_length"],
                         fields["disk"], fields["internal"], fields["external"], fields["offset"]) + name


def end_record(entries, size, offset=0, comment=b""):
    return _END.pack(b"PK\x05\x06", 0, 0, entries, entries, size, offset, len(comment)) + comment


def hostile_archive(records, declared=1, name=b"a"):
    """``records`` tiny central records while the end record declares ``declared``: zipfile builds them all."""
    directory = central_record(name) * records
    return directory + end_record(declared, len(directory))


def real_zip(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


def peak_memory(function):
    gc.collect()
    tracemalloc.start()
    try:
        try:
            function()
        except Exception:                                                              # noqa: BLE001
            pass
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


class GuardTests(unittest.TestCase):
    LIMITS = dict(max_entries=4000, max_directory_bytes=2 * 1024 * 1024)

    def refused(self, data, reason, **limits):
        with self.assertRaises(ZipMetadataError) as caught:
            inspect_zip(data, **(limits or self.LIMITS))
        self.assertEqual(reason, caught.exception.reason)

    def test_a_genuine_archive_passes_and_agrees_with_zipfile(self):
        data = real_zip({f"m{i}.txt": b"x" * i for i in range(50)})
        summary = inspect_zip(data, **self.LIMITS)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(len(archive.infolist()), summary.entries)

    def test_the_end_record_is_chosen_exactly_as_zipfile_chooses_it(self):
        base = real_zip({"a.txt": b"hello", "b.txt": b"world"})
        fake = end_record(1, 47)                                                       # a decoy end record in the comment
        cases = {
            "plain": base,
            "comment": base[:-2] + struct.pack("<H", 5) + b"hello",
            "comment holding a decoy end record": base[:-2] + struct.pack("<H", len(fake)) + fake,
            "comment of the maximum length": base[:-2] + struct.pack("<H", 65535) + b"c" * 65535,
            "prefix data (a self-extracting stub)": b"MZ stub " * 40 + base,
        }
        for label, data in cases.items():
            with self.subTest(label):
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as archive:
                        expected = len(archive.infolist())
                except zipfile.BadZipFile:
                    expected = None
                try:
                    got = inspect_zip(data, **self.LIMITS).entries
                except ZipMetadataError:
                    got = None
                self.assertEqual(expected, got)                                        # same end record, same verdict

    def test_a_decoy_end_record_cannot_make_the_guard_and_zipfile_disagree(self):
        base = real_zip({"a.txt": b"hello"})
        decoy = end_record(1, 10 ** 9)
        data = base[:-2] + struct.pack("<H", len(decoy)) + decoy
        with self.assertRaises(zipfile.BadZipFile):                                    # zipfile selects the LAST signature
            zipfile.ZipFile(io.BytesIO(data))
        self.refused(data, "size")                                                     # the guard sees the same record

    def test_zip64_is_refused_explicitly(self):
        genuine = real_zip({"a.txt": b"hello"})
        locator = b"PK\x06\x07" + bytes(16)
        self.refused(genuine[:-22] + locator + genuine[-22:], "zip64")                  # a ZIP64 end locator
        marked = central_record(b"a", csize=0xFFFFFFFF)
        self.refused(marked + end_record(1, len(marked)), "zip64")                    # a 0xFFFFFFFF size field
        directory = central_record(b"a", extra_length=4) + struct.pack("<HH", 1, 0)
        self.refused(directory + end_record(1, len(directory)), "zip64")              # a ZIP64 extra field
        self.refused(directory[:46] + end_record(0xFFFF, 46), "zip64")                # a ZIP64 entry-count marker

    def test_declared_and_actual_counts_and_sizes_must_agree_exactly(self):
        self.refused(hostile_archive(5, declared=1), "malformed")                      # more records than declared
        self.refused(hostile_archive(1, declared=5), "malformed")                      # fewer than declared
        directory = central_record(b"a") * 2
        self.refused(directory[:-3] + end_record(2, len(directory) - 3), "malformed")  # truncated last record
        self.refused(directory + end_record(2, len(directory) + 7), "malformed")       # directory size overshoots
        self.refused(b"not a zip at all", "malformed")
        self.refused(b"", "malformed")

    def test_limits_apply_to_the_declared_numbers_before_anything_is_read(self):
        self.refused(hostile_archive(10, declared=10), "entries", max_entries=5, max_directory_bytes=10 ** 6)
        self.refused(hostile_archive(10, declared=10), "size", max_entries=100, max_directory_bytes=100)
        self.refused(end_record(4001, 1 << 20), "entries")                             # declared, not even present
        self.refused(end_record(1, (2 * 1024 * 1024) + 1), "size")

    def test_a_huge_declared_directory_in_a_sparse_file_costs_no_memory(self):
        import tempfile
        with tempfile.TemporaryFile() as sparse:
            claim = 512 * 1024 * 1024
            sparse.truncate(claim)
            sparse.seek(claim)
            sparse.write(end_record(1, claim))
            sparse.flush()
            peak = peak_memory(lambda: inspect_zip(sparse, **self.LIMITS))
            self.assertLess(peak, 1024 * 1024)
            with self.assertRaises(ZipMetadataError):
                inspect_zip(sparse, **self.LIMITS)
            control = peak_memory(lambda: zipfile.ZipFile(sparse))                     # what zipfile does on its own
            self.assertGreater(control, claim // 2, "the exposure this guard closes must be real")


class PackageMemoryBoundaryTests(RemainingFixture):
    def test_oversized_and_malformed_central_directories_are_refused_with_bounded_memory(self):
        """Reviewer finding 3. A 4.7 MB archive that declares one entry but carries 100,000 central records made
        ``zipfile.ZipFile`` allocate tens of MB (baseline: 73 MB for 9.4 MB) before any caller-side count check ran."""
        hostile = hostile_archive(100_000)
        control = peak_memory(lambda: zipfile.ZipFile(io.BytesIO(hostile)))
        self.assertGreater(control, 8 * 1024 * 1024, "control: zipfile alone amplifies the archive")
        path = self.put("hostile" + SUFFIX, hostile)
        with tw.OwnedWork(self.tmp / "work", "bm-test-") as work:
            stream = work.create_file(("package.zip",))
            stream.write(hostile)
            stream.flush()
            stream.seek(0)
            peak = peak_memory(lambda: bt._stage(stream, work))
            with self.assertRaises(TransferError) as caught:
                bt._stage(stream, work)
            stream.close()
        self.assertEqual("invalid_package", caught.exception.code)
        self.assertLess(peak, 512 * 1024, f"guarded peak {peak} versus {control} unguarded")
        with self.assertRaises(TransferError) as caught:
            self.do_import(path)
        self.assertEqual("invalid_package", caught.exception.code)
        self.assert_nothing_imported()

    def test_a_sparse_package_that_declares_a_huge_directory_is_refused_without_the_read(self):
        import tempfile
        claim = 384 * 1024 * 1024
        with tempfile.TemporaryFile() as sparse:
            sparse.truncate(claim)
            sparse.seek(claim)
            sparse.write(end_record(1, claim))
            sparse.flush()
            sparse.seek(0)
            with tw.OwnedWork(self.tmp / "work", "bm-test-") as work:
                peak = peak_memory(lambda: bt._stage(sparse, work))
                with self.assertRaises(TransferError) as caught:
                    bt._stage(sparse, work)
            self.assertEqual("invalid_package", caught.exception.code)
            self.assertLess(peak, 512 * 1024)
            sparse.seek(0)
            self.assertGreater(peak_memory(lambda: zipfile.ZipFile(sparse)), claim // 2)       # the exposure was real

    def test_zip64_packages_are_refused(self):
        genuine = self.package_bytes()
        locator = b"PK\x06\x07" + bytes(16)
        path = self.put("zip64" + SUFFIX, genuine[:-22] + locator + genuine[-22:])      # a ZIP64 end-of-directory locator
        with self.assertRaises(TransferError) as caught:
            self.do_import(path)
        self.assertEqual("invalid_package", caught.exception.code)
        self.assert_nothing_imported()

    def test_too_many_entries_are_refused_before_zipfile_builds_them(self):
        many = hostile_archive(bt.MAX_MEMBERS + 1, declared=bt.MAX_MEMBERS + 1)
        control = peak_memory(lambda: zipfile.ZipFile(io.BytesIO(many)))
        path = self.put("many" + SUFFIX, many)
        with self.assertRaises(TransferError) as caught:
            self.do_import(path)
        self.assertEqual("invalid_package", caught.exception.code)
        self.assertGreater(control, 0)
        self.assert_nothing_imported()

    def test_genuine_packages_are_unaffected(self):
        result = self.do_import(self.export().path)
        self.assertEqual("imported", result.status)


class NestedArtifactBoundaryTests(unittest.TestCase):
    """The same exposure in the add-on ZIPs carried inside a package (and in every other path that validates, stores or
    extracts artifact bytes): ``addon_zip`` now bounds the archive's own metadata before ``zipfile`` sees it."""

    def hostile(self, records=60_000):
        return hostile_archive(records)

    def test_validation_extraction_and_publication_refuse_hostile_metadata_with_bounded_memory(self):
        data = self.hostile()
        control = peak_memory(lambda: zipfile.ZipFile(io.BytesIO(data)))
        self.assertGreater(control, 4 * 1024 * 1024)
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            calls = {
                "validated_root": lambda: addon_zip.validated_root(data, "plugin.x", "1.0.0"),
                "validate_addon_zip": lambda: validate_addon_zip(data, expected_addon_id="plugin.x",
                                                                 expected_version="1.0.0"),
                "extract_package": lambda: addon_zip.extract_package(data, "plugin.x", os.path.join(directory, "x")),
                "publish_package": lambda: addon_zip.publish_package(data, "plugin.x", os.path.join(directory, "plugin.x")),
            }
            for label, call in calls.items():
                with self.subTest(label):
                    peak = peak_memory(call)
                    with self.assertRaises(Exception) as caught:
                        call()
                    self.assertIsInstance(caught.exception, (addon_zip.AddonZipError, ArtifactValidationError))
                    self.assertLess(peak, 512 * 1024, f"{label}: peak {peak} versus {control} unguarded")
            self.assertEqual([], os.listdir(directory))

    def test_zip64_and_inconsistent_artifacts_are_refused(self):
        genuine = real_zip({"plugin.x/addon.xml": b"<addon id='plugin.x' version='1.0.0'/>"})
        locator = b"PK\x06\x07" + bytes(16)
        with self.assertRaises(addon_zip.AddonZipError):
            addon_zip.validated_root(genuine[:-22] + locator + genuine[-22:], "plugin.x", "1.0.0")
        with self.assertRaises(addon_zip.AddonZipError):
            addon_zip.validated_root(hostile_archive(3, declared=1), "plugin.x", "1.0.0")

    def test_a_genuine_artifact_is_unaffected(self):
        data = real_zip({"plugin.x/addon.xml": b"<addon id='plugin.x' version='1.0.0' name='x' provider-name='y'/>",
                         "plugin.x/default.py": b"print(1)"})
        self.assertEqual("plugin.x", addon_zip.validated_root(data, "plugin.x", "1.0.0").addon_id)


if __name__ == "__main__":
    unittest.main()
