"""Direct SMB/NFS export through Kodi VFS semantics (Eric's decision: mandatory; the residual concurrency race of a VFS
without exclusive create or no-replace rename is ACCEPTED and deliberately not asserted away here).

What stays mandatory and is tested: 128-bit random names, best-effort existence checks, staging names never listed,
complete size and SHA-256 verification (after the write and after publication), clear failure reporting, no intentional
replacement of an existing package, no deletion of anything not provably this export's own staging name, retry after
failure, faults injected at every VFS operation, killed exports, and a disk-backed ``xbmcvfs`` double with the real
truncating create and replacing rename. Offline: no Kodi, no network, no real profile."""
import hashlib
import io
import os
import re
import shutil
import threading
import unittest
import zipfile
from unittest import mock

from resources.lib.build_transfer import (
    SUFFIX, TransferError, XbmcVfsFs, export_build, import_package, list_packages, package_filename,
)
from tests.kodi_vfs_fake import FakeXbmcvfs, KodiFs
from tests.test_build_transfer_d052_adversarial import DiskXbmcvfs
from tests.test_build_transfer_d052_correction import Crash, KodiFixture

NAME = re.compile(r" \([0-9a-f]{32}\)\.buildmanager\.zip(\.partial)?$")


def whole_packages(fs, folder, skip=()):
    """Every published package in the folder (except ``skip``), each checked to be a complete ZIP."""
    result = {}
    for name in list_packages(folder, fs):
        if name in skip:
            continue
        data = bytes(fs.files[folder + "/" + name])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.testzip() is None
        result[name] = data
    return result


class NetworkExportFaultTests(KodiFixture):
    def export_to(self, fs, **kw):
        return export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.folder, fs,
                            self.tmp / "work")

    def test_a_fault_at_every_single_vfs_operation_is_safe(self):
        foreign = {self.folder + "/other.txt": b"keep me", self.folder + "/x.buildmanager.zip.partial": b"nor me",
                   self.folder + "/Old 1.0.0.buildmanager.zip": b"an older package"}
        baseline = KodiFs()
        baseline.files.update(foreign)
        good = bytes(baseline.files[self.export_to(baseline).path])
        total = baseline.op_count
        self.assertGreater(total, 6)
        survivors = 0
        for fault in range(1, total + 2):
            with self.subTest(fault=fault):
                fs = KodiFs()
                fs.files.update(foreign)
                fs.fault_at = fault
                try:
                    result = self.export_to(fs)
                except TransferError as exc:
                    self.assertIn(exc.code, {"write_failed", "destination_unavailable"})
                    result = None
                fs.fault_at = None
                for path, data in foreign.items():
                    self.assertEqual(data, fs.files[path], "a foreign file was changed")
                leftovers = [p for p in fs.files if p.endswith(".partial") and p not in foreign]
                self.assertEqual([], [m for m in fs.mutations if m[0] == "delete"], "nothing is ever deleted")
                published = whole_packages(fs, self.folder, skip=("Old 1.0.0.buildmanager.zip",))
                if result is not None:
                    survivors += 1
                    self.assertIn(result.filename, published)
                else:
                    # A failure after the rename (the confirming read-back) can leave the package that was verified byte
                    # for byte immediately before it was published; never a partial or other bytes.
                    self.assertTrue(all(d == good for d in published.values()))
                for path in leftovers:                                  # only an own, unlisted, token-named staging file
                    self.assertRegex(path, NAME)
                self.assertEqual([], fs.written_over)
                self.assertEqual([], os.listdir(self.tmp / "work"))
        self.assertGreater(survivors, 0)

    def test_nothing_is_ever_deleted_not_even_after_a_checksum_failure(self):
        """Ownership of a VFS staging file cannot be proved, so an incomplete .partial is left rather than risk deleting
        another writer's file."""
        foreign = {self.folder + "/mine.buildmanager.zip": b"not yours", self.folder + "/x.partial": b"not yours either"}
        self.fs.files.update(foreign)
        self.fs.truncate_to = 1000
        with self.assertRaises(TransferError):
            self.export()
        self.assertEqual([], [m for m in self.fs.mutations if m[0] == "delete"])
        for path, data in foreign.items():
            self.assertEqual(data, self.fs.files[path])
        stray = [p for p in self.fs.files if p not in foreign]
        self.assertEqual(1, len(stray))
        self.assertRegex(stray[0], NAME)
        self.assertEqual(["mine.buildmanager.zip"], list_packages(self.folder, self.fs))    # the stray one is invisible

    def test_a_rename_that_worked_but_reported_failure_is_still_a_success(self):
        real = self.fs.rename

        def lying(source, destination):
            real(source, destination)
            return False

        self.fs.rename = lying
        result = self.export()
        self.assertEqual("written", result.status)
        self.assertEqual([], [p for p in self.fs.files if p.endswith(".partial")])
        self.assertEqual(1, len(list_packages(self.folder, self.fs)))

    def test_a_failed_export_never_looks_like_a_success(self):
        self.fs.truncate_to = 1000
        with self.assertRaises(TransferError) as caught:
            self.export()
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual([], list_packages(self.folder, self.fs))           # the stray staging file is invisible

    def test_checksum_and_size_failures_are_reported_and_publish_nothing(self):
        for label, setup in (("bytes damaged", lambda fs: setattr(fs, "corrupt_writes", True)),
                             ("truncated", lambda fs: setattr(fs, "truncate_to", 1000)),
                             ("connection lost", lambda fs: setattr(fs, "fail_after", 500))):
            with self.subTest(label):
                fs = KodiFs()
                setup(fs)
                with self.assertRaises(TransferError) as caught:
                    self.export_to(fs)
                self.assertEqual("write_failed", caught.exception.code)
                self.assertEqual([], list_packages(self.folder, fs))
                self.assertEqual([], [m for m in fs.mutations if m[0] == "delete"])
                self.assertTrue(all(NAME.search(p) and p.endswith(".partial") for p in fs.files))

    def test_a_package_that_stops_verifying_after_publication_is_left_alone(self):
        """Published, then something else changed it: it may not be ours any more, so it is reported and not deleted."""
        def damage(fs, result, source, destination):
            fs.files[destination] = b"changed by somebody else"

        self.fs.after["rename"] = damage
        with self.assertRaises(TransferError) as caught:
            self.export()
        self.assertEqual("write_failed", caught.exception.code)
        published = [p for p in self.fs.files if p.endswith(SUFFIX)]
        self.assertEqual([b"changed by somebody else"], [self.fs.files[p] for p in published])

    def test_a_killed_export_leaves_only_its_own_invisible_partial_and_the_next_export_works(self):
        self.fs.hooks["rename"] = lambda fs, source, destination: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.export()
        self.assertEqual([], list_packages(self.folder, self.fs))
        self.assertEqual(1, len(self.fs.files))
        self.assertRegex(next(iter(self.fs.files)), NAME)
        self.fs.hooks.clear()
        shutil.rmtree(self.tmp / "work", ignore_errors=True)
        (self.tmp / "work").mkdir()
        self.assertEqual("written", self.export().status)
        self.assertEqual(1, len(list_packages(self.folder, self.fs)))

    def test_retry_after_a_failed_export_and_after_an_identical_one(self):
        self.fs.corrupt_writes = True
        with self.assertRaises(TransferError):
            self.export()
        self.fs.corrupt_writes = False
        first = self.export()
        again = self.export()
        self.assertEqual(("written", "identical"), (first.status, again.status))
        self.assertEqual(first.path, again.path)

    def test_an_existing_package_is_never_intentionally_replaced(self):
        first = self.export()
        before = bytes(self.fs.files[first.path])
        other = self.fs.files.copy()
        self.fs.files[first.path] = before
        self.export()
        self.assertEqual(before, bytes(self.fs.files[first.path]))
        self.assertEqual(other.keys(), self.fs.files.keys())
        self.assertEqual([], self.fs.written_over)

    def test_two_threads_exporting_at_once_both_survive_whole(self):
        barrier = threading.Barrier(2, timeout=20)
        self.fs.hooks["write"] = lambda fs, path: barrier.wait()
        results, errors = [], []

        def run():
            try:
                results.append(self.export_to(self.fs))
            except Exception as exc:                                       # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual([], errors)
        self.assertEqual({r.filename for r in results}, set(whole_packages(self.fs, self.folder)))
        self.assertEqual([], [p for p in self.fs.files if p.endswith(".partial")])


class NetworkExportOnRealFilesTests(KodiFixture):
    """The production adapter over a disk-backed ``xbmcvfs`` double with Kodi's real semantics: ``File(.., "w")``
    truncates, rename replaces, a failed open is silent."""

    def setUp(self):
        super().setUp()
        self.share = self.tmp / "share"
        self.share.mkdir()
        self.vfs = DiskXbmcvfs({"smb://nas/builds": str(self.share)})
        self.adapter = XbmcVfsFs(self.vfs)

    def exported(self):
        return export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.folder, self.adapter,
                            self.tmp / "work")

    def test_export_then_import_through_the_production_adapter(self):
        result = self.exported()
        self.assertRegex(result.filename, NAME)
        self.assertEqual([result.filename], sorted(os.listdir(self.share)))
        imported = import_package(result.path, self.adapter, self.library_b, self.store_b, self.tmp / "work")
        self.assertEqual(("imported", self.entry.entry_id), (imported.status, imported.entry_id))
        again = self.exported()
        self.assertEqual(("identical", result.path), (again.status, again.path))

    def test_a_foreign_file_with_the_readable_name_survives(self):
        readable = package_filename(self.entry.display_name, self.entry.build_version)
        (self.share / readable).write_bytes(b"foreign")
        self.exported()
        self.assertEqual(b"foreign", (self.share / readable).read_bytes())
        self.assertEqual(2, len(os.listdir(self.share)))

    def test_a_failed_open_for_write_is_caught_not_trusted(self):
        class Refusing(DiskXbmcvfs):
            def File(self, path, mode="r"):
                if mode == "w":
                    self.mapping = {"smb://nas/builds": str(self.share / "does-not-exist")}
                return super().File(path, mode)

        vfs = Refusing({"smb://nas/builds": str(self.share)})
        vfs.share = self.share
        with self.assertRaises(TransferError) as caught:
            export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.folder, XbmcVfsFs(vfs),
                         self.tmp / "work")
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual([], os.listdir(self.share))

    def test_a_short_write_is_caught_by_the_size_and_digest_check(self):
        real = self.vfs.File

        def short(path, mode="r"):
            handle = real(path, mode)
            if mode == "w":
                original = handle.write
                handle.write = lambda data: original(bytes(data)[: len(bytes(data)) // 2])
            return handle

        self.vfs.File = short
        with self.assertRaises(TransferError) as caught:
            self.exported()
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual([], list_packages("smb://nas/builds", self.adapter))
        self.assertTrue(all(n.endswith(".partial") and NAME.search(n) for n in os.listdir(self.share)))   # left, never deleted

    def test_two_real_threads_exporting_to_one_real_directory(self):
        barrier = threading.Barrier(2, timeout=20)
        real_file = self.vfs.File

        def gated(path, mode="r"):
            if mode == "w":
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
            return real_file(path, mode)

        self.vfs.File = gated
        errors, results = [], []

        def run():
            try:
                results.append(self.exported())
            except Exception as exc:                                       # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual([], errors)
        names = sorted(os.listdir(self.share))
        self.assertEqual(2, len(names))
        self.assertTrue(all(NAME.search(n) for n in names))
        self.assertEqual(1, len({hashlib.sha256((self.share / n).read_bytes()).hexdigest() for n in names}))


if __name__ == "__main__":
    unittest.main()
