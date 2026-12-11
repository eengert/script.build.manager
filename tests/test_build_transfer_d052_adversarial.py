"""D-052 correction, adversarial self-review: faults injected between every filesystem operation, killed imports at
every step, concurrent actors on real threads, a disk-backed ``xbmcvfs`` double, and hostile artifact bindings."""
import dataclasses
import hashlib
import io
import os
import shutil
import threading
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock

from resources.lib.artifacts import ArtifactStore
from resources.lib.build_library import BuildLibrary
from resources.lib import build_transfer as bt
from resources.lib.build_transfer import (
    SUFFIX, TransferError, XbmcVfsFs, export_build, import_package, list_packages, _bind_artifacts,
)
from resources.lib.frozen import FrozenBuildManifest
from tests.kodi_vfs_fake import KodiFs
from tests.test_build_transfer_d052_correction import Crash, KodiFixture


def whole_packages(fs, folder):
    """Every published package in the folder, each checked to be complete and importable-looking."""
    result = {}
    for name in list_packages(folder, fs):
        data = bytes(fs.files[folder + "/" + name])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert z.testzip() is None
        result[name] = data
    return result


class ExportFaultInjection(KodiFixture):
    def test_a_fault_at_every_single_filesystem_operation_is_safe(self):
        foreign = {self.folder + "/other.txt": b"keep me", self.folder + "/x.buildmanager.zip.partial": b"nor me"}
        baseline = KodiFs()
        baseline.files.update(foreign)
        self.fs = baseline
        good = bytes(baseline.files[self.export().path])
        total = baseline.op_count
        self.assertGreater(total, 8)
        survivors = 0
        for fault in range(1, total + 2):
            with self.subTest(fault=fault):
                fs = KodiFs()
                fs.files.update(foreign)
                fs.fault_at = fault
                try:
                    result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id,
                                          self.folder, fs, self.tmp / "work")
                except TransferError as exc:
                    self.assertIn(exc.code, {"write_failed", "destination_unavailable"})
                    result = None
                fs.fault_at = None                                  # inspection below must not be faulted
                for path, data in foreign.items():
                    self.assertEqual(data, fs.files[path], "a foreign file was changed")
                leftovers = [p for p in fs.files if p.endswith(".partial") and p not in foreign]
                published = whole_packages(fs, self.folder)         # anything visible as a package is complete
                if result is not None:
                    survivors += 1
                    self.assertIn(result.filename, published)
                else:
                    # A failure after the rename (for example the confirming read-back) can leave the package that was
                    # verified byte for byte immediately before it was published; it is never a partial or other bytes.
                    self.assertTrue(all(d == good for d in published.values()))
                self.assertEqual([], leftovers)
                self.assertEqual([], fs.written_over)
                self.assertEqual([], os.listdir(self.tmp / "work"))
        self.assertGreater(survivors, 0)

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

    def test_a_delete_that_fails_never_turns_a_failed_export_into_a_success(self):
        self.fs.truncate_to = 1000
        self.fs.delete_ok = False
        with self.assertRaises(TransferError) as caught:
            self.export()
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual([], list_packages(self.folder, self.fs))           # the stray staging file is invisible

    def test_a_killed_export_leaves_only_its_own_invisible_partial(self):
        self.fs.hooks["rename"] = lambda fs, source, destination: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash):
            self.export()
        self.assertEqual([], list_packages(self.folder, self.fs))
        self.assertEqual(1, len(self.fs.files))
        self.fs.hooks.clear()
        shutil.rmtree(self.tmp / "work", ignore_errors=True)
        (self.tmp / "work").mkdir()
        self.assertEqual("written", self.export().status)                  # and the next export just works


class ConcurrentExports(KodiFixture):
    def test_two_threads_exporting_the_same_build_at_once(self):
        barrier = threading.Barrier(2, timeout=20)
        self.fs.hooks["write"] = lambda fs, path: barrier.wait()
        results, errors = [], []

        def run():
            try:
                results.append(export_build(self.source.library, self.source.artifacts, self.entry.entry_id,
                                            self.folder, self.fs, self.tmp / "work"))
            except Exception as exc:                                       # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual([], errors)
        self.assertEqual(2, len(results))
        self.assertEqual({r.filename for r in results}, set(whole_packages(self.fs, self.folder)))
        self.assertEqual([], self.fs.written_over)
        self.assertEqual([], [p for p in self.fs.files if p.endswith(".partial")])


class DiskXbmcvfs:
    """``xbmcvfs`` over a real directory tree, with Kodi's real semantics: ``File(.., "w")`` truncates, rename replaces."""

    class _Stat:
        def __init__(self, size): self._size = size
        def st_size(self): return self._size

    def __init__(self, mapping):
        self.mapping = mapping        # "smb://nas/builds" -> real directory

    def _real(self, path):
        for prefix, directory in self.mapping.items():
            if path.rstrip("/") == prefix:
                return directory
            if path.startswith(prefix + "/"):
                return os.path.join(directory, path[len(prefix) + 1:])
        raise OSError("unmapped " + path)

    def exists(self, path):
        try:
            return os.path.exists(self._real(path))
        except OSError:
            return False

    def listdir(self, path):
        entries = os.listdir(self._real(path))
        real = self._real(path)
        return ([e for e in entries if os.path.isdir(os.path.join(real, e))],
                [e for e in entries if os.path.isfile(os.path.join(real, e))])

    def Stat(self, path):
        return self._Stat(os.stat(self._real(path)).st_size)

    def rename(self, source, destination):
        try:
            os.rename(self._real(source), self._real(destination))        # rename(2): replaces silently
            return True
        except OSError:
            return False

    def delete(self, path):
        try:
            os.unlink(self._real(path))
            return True
        except OSError:
            return False

    def File(self, path, mode="r"):
        real = self._real(path)

        class Handle:
            def __init__(self):
                self.stream = None
                try:
                    self.stream = open(real, "wb" if mode == "w" else "rb")     # "wb" is O_TRUNC; open failure is silent
                except OSError:
                    pass

            def readBytes(self, count):
                return bytearray(self.stream.read(count)) if self.stream else bytearray()

            def write(self, data):
                if not self.stream:
                    return False
                self.stream.write(bytes(data))
                return True

            def close(self):
                if self.stream:
                    self.stream.close()

        return Handle()


class ProductionAdapterOnRealFiles(KodiFixture):
    def setUp(self):
        super().setUp()
        self.share = self.tmp / "share"
        self.share.mkdir()
        self.vfs = DiskXbmcvfs({"smb://nas/builds": str(self.share)})
        self.adapter = XbmcVfsFs(self.vfs)

    def exported(self):
        return export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.folder, self.adapter,
                            self.tmp / "work")

    def test_round_trip_through_the_production_adapter_on_a_real_directory(self):
        result = self.exported()
        self.assertEqual([result.filename], sorted(os.listdir(self.share)))
        imported = import_package(result.path, self.adapter, self.library_b, self.store_b, self.tmp / "work")
        self.assertEqual("imported", imported.status)
        self.assertEqual(("identical", result.path), (self.exported().status, result.path))

    def test_a_foreign_file_with_the_readable_name_survives_on_a_real_directory(self):
        readable = bt.package_filename(self.entry.display_name, self.entry.build_version)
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
            export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.folder,
                         XbmcVfsFs(vfs), self.tmp / "work")
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual([], os.listdir(self.share))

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
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual([], errors)
        names = sorted(os.listdir(self.share))
        self.assertEqual(2, len(names))
        self.assertTrue(all(n.endswith(SUFFIX) for n in names))
        self.assertEqual(1, len({hashlib.sha256((self.share / n).read_bytes()).hexdigest() for n in names}))


class ImportKillsAndRaces(KodiFixture):
    def prepare(self):
        return self.export().path

    def finish_cleanly(self, path):
        for leftover in os.listdir(self.tmp / "work"):                      # a killed process leaves its own directory
            shutil.rmtree(self.tmp / "work" / leftover)
        self.assertIn(self.do_import(path).status, ("imported", "already_present"))
        self.assertEqual(1, len(self.library_b.list_builds()))
        for z in (self.tmp / "store-b" / "artifacts").glob("*.zip"):
            self.assertTrue(z.with_suffix(".json").exists(), "artifact without metadata after recovery")
            self.assertEqual(z.stem, hashlib.sha256(z.read_bytes()).hexdigest())

    def test_a_kill_at_every_artifact_step_is_recovered_by_importing_again(self):
        path = self.prepare()
        for target in ("import_zip", "_publish_metadata"):
            for nth in (1, 2, 3):
                with self.subTest(target=target, nth=nth):
                    self.setUp()
                    path = self.prepare()
                    real = getattr(ArtifactStore, target)
                    count = {"n": 0}

                    def killer(*args, _real=real, **kwargs):
                        count["n"] += 1
                        if count["n"] == nth:
                            raise Crash()
                        return _real(*args, **kwargs)

                    with mock.patch.object(ArtifactStore, target, killer):
                        with self.assertRaises(Crash):
                            self.do_import(path)
                    self.assertEqual((), self.library_b.list_builds())      # nothing registered by a half-done import
                    self.finish_cleanly(path)

    def test_a_kill_at_registration_is_recovered(self):
        path = self.prepare()
        with mock.patch.object(BuildLibrary, "register_bundle", side_effect=Crash()):
            with self.assertRaises(Crash):
                self.do_import(path)
        self.assertEqual((), self.library_b.list_builds())
        self.finish_cleanly(path)

    def test_a_kill_between_the_two_registry_writes_is_recovered(self):
        """The envelope is published, the registry is not: the next registration replaces identical content."""
        path = self.prepare()
        from resources.lib import build_library as bl
        real = bl._atomic
        calls = {"n": 0}

        def killer(fd, name, data):
            if name == "registry.json" and self.library_b.root in repr(os.readlink(f"/dev/fd/{fd}") if os.path.exists("/dev/fd") else ""):
                raise Crash()
            return real(fd, name, data)

        # Kill the real library's registry write (the scratch library registers first, under another root).
        def targeted(fd, name, data):
            if name == "registry.json":
                calls["n"] += 1
                if calls["n"] == 2:                                          # 1 = scratch library, 2 = the real one
                    raise Crash()
            return real(fd, name, data)

        with mock.patch.object(bl, "_atomic", targeted):
            with self.assertRaises(Crash):
                self.do_import(path)
        self.assertEqual((), self.library_b.list_builds())                   # unindexed envelope is not a build
        self.finish_cleanly(path)

    def test_two_real_threads_importing_the_same_package_into_one_library_and_store(self):
        path = self.prepare()
        barrier = threading.Barrier(2, timeout=20)
        real = ArtifactStore._publish_metadata

        def rendezvous(self_, meta_path, metadata):
            try:
                barrier.wait()                                               # both have published the artifact bytes
            except threading.BrokenBarrierError:
                pass
            return real(self_, meta_path, metadata)

        results, errors = [], []

        def run():
            try:
                results.append(import_package(path, self.fs, self.library_b, self.store_b, self.tmp / "work"))
            except Exception as exc:                                         # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(ArtifactStore, "_publish_metadata", rendezvous):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
        self.assertEqual([], errors)
        self.assertEqual(2, len(results))
        self.assertEqual(1, len(self.library_b.list_builds()))
        self.assertEqual([], os.listdir(self.tmp / "work"))
        for z in (self.tmp / "store-b" / "artifacts").glob("*.zip"):
            self.assertTrue(z.with_suffix(".json").exists())

    def test_a_stale_temp_file_in_the_store_never_blocks_or_is_removed(self):
        path = self.prepare()
        stale = self.tmp / "store-b" / "artifacts" / (".deadbeef.123.tmp")
        stale.write_bytes(b"someone else's temp")
        self.assertEqual("imported", self.do_import(path).status)
        self.assertEqual(b"someone else's temp", stale.read_bytes())


class HostileBindings(KodiFixture):
    """Contradictions that cannot be produced by editing a package (they change the entry key) are checked directly."""

    def parts(self):
        bundle = self.source.library.public_bundle(self.entry.entry_id)
        frozen = FrozenBuildManifest.from_dict(bundle["frozen"])
        data = bytes(self.fs.files[self.export().path])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            import json
            index = json.loads(z.read(bt.MANIFEST_NAME))
        return frozen, index

    def swapped(self, frozen, node_changes):
        nodes = list(frozen.addons)
        first = next(i for i, n in enumerate(nodes) if n.artifact is not None)
        nodes[first] = dataclasses.replace(nodes[first], **node_changes(nodes[first]))
        return SimpleNamespace(addons=tuple(nodes))

    def test_the_genuine_binding_is_accepted(self):
        frozen, index = self.parts()
        self.assertEqual(3, len(_bind_artifacts(frozen, index)))

    def test_two_nodes_claiming_one_digest_are_refused(self):
        frozen, index = self.parts()
        nodes = [n for n in frozen.addons if n.artifact is not None]
        clone = dataclasses.replace(nodes[1], artifact=nodes[0].artifact)
        with self.assertRaises(TransferError):
            _bind_artifacts(SimpleNamespace(addons=(*frozen.addons, clone)), index)

    def test_a_node_without_an_artifact_that_needs_one_is_refused(self):
        frozen, index = self.parts()
        stripped = self.swapped(frozen, lambda node: {"artifact": None})
        with self.assertRaises(TransferError):
            _bind_artifacts(stripped, index)

    def test_an_artifact_record_whose_identity_disagrees_with_its_node_is_refused(self):
        frozen, index = self.parts()
        for label, change in (("filename", lambda m: dataclasses.replace(m, filename="evil.zip")),
                              ("size", lambda m: dataclasses.replace(m, size=m.size + 1)),
                              ("zero size", lambda m: dataclasses.replace(m, size=0)),
                              ("huge size", lambda m: dataclasses.replace(m, size=bt.MAX_ARTIFACT_BYTES + 1)),
                              ("version", lambda m: dataclasses.replace(m, version="9.9.9")),
                              ("digest", lambda m: dataclasses.replace(m, sha256="2" * 64))):
            with self.subTest(label), self.assertRaises(TransferError):
                _bind_artifacts(self.swapped(frozen, lambda node, c=change: {"artifact": c(node.artifact)}), index)


if __name__ == "__main__":
    unittest.main()
