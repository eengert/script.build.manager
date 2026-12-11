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
    """The production adapter reads (and imports) through Kodi VFS; it has no write, rename or delete at all."""

    def setUp(self):
        super().setUp()
        self.share = self.tmp / "share"
        self.share.mkdir()
        self.vfs = DiskXbmcvfs({"smb://nas/builds": str(self.share)})
        self.adapter = XbmcVfsFs(self.vfs)

    def test_import_through_the_production_adapter_on_a_real_directory(self):
        data = self.package_bytes()
        (self.share / "Build 1.0.0.buildmanager.zip").write_bytes(data)
        self.assertEqual(["Build 1.0.0.buildmanager.zip"], list_packages("smb://nas/builds", self.adapter))
        imported = import_package("smb://nas/builds/Build 1.0.0.buildmanager.zip", self.adapter, self.library_b,
                                  self.store_b, self.tmp / "work")
        self.assertEqual("imported", imported.status)
        self.assertEqual(data, (self.share / "Build 1.0.0.buildmanager.zip").read_bytes())      # source untouched

    def test_the_adapter_cannot_write_at_all(self):
        for name in ("write_owned", "rename", "delete"):
            self.assertFalse(hasattr(self.adapter, name), name)

    def test_export_through_the_adapter_refuses_the_share_and_never_touches_it(self):
        (self.share / "precious.buildmanager.zip").write_bytes(b"keep")
        with self.assertRaises(TransferError) as caught:
            export_build(self.source.library, self.source.artifacts, self.entry.entry_id, "smb://nas/builds",
                         self.adapter, self.tmp / "work")
        self.assertEqual("destination_unsupported", caught.exception.code)
        self.assertEqual(["precious.buildmanager.zip"], os.listdir(self.share))
        self.assertEqual(b"keep", (self.share / "precious.buildmanager.zip").read_bytes())
        self.assertEqual([], os.listdir(self.tmp / "work"))

    def test_export_through_the_adapter_to_a_local_path_uses_the_exclusive_publisher(self):
        result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.local_folder,
                              self.adapter, self.tmp / "work")
        self.assertEqual("written", result.status)
        self.assertEqual([result.filename], os.listdir(self.local_folder))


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

        def targeted(fd, name, data):                                        # kill the real library's registry write
            if name == "registry.json":
                calls["n"] += 1
                if calls["n"] == 1:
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
