"""Export/import compatibility (publication blocker): a valid, highly compressible configuration asset (a 524,305-byte
keymap that deflates to ~545 bytes, ratio far above the importer's 500:1 limit) exported fine and was then refused by the
importer. Export and import now apply one set of archive limits: excessively compressible members are stored, and the
finished local ZIP is validated against the import bounds before it is published. Import validation is not weakened."""
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from resources.lib import build_transfer as bt
from resources.lib.artifacts import ArtifactStore
from resources.lib.build_library import BuildLibrary
from resources.lib.build_transfer import (
    MANIFEST_NAME, MAX_RATIO, LocalFs, TransferError, export_build, import_package, write_package,
)
from resources.lib.frozen import CaptureStatus, FrozenBuildManifest
from tests.test_status import DEMO

KEYMAP = b"<keymap>" + b" " * (524_305 - len(b"<keymap></keymap>")) + b"</keymap>"
assert len(KEYMAP) == 524_305


def deflated(data):
    compressor = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush()


class CompatFixture(unittest.TestCase):
    asset = KEYMAP

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        for name in ("work", "dest", "source/packages/shared"):
            (self.base / name).mkdir(parents=True)
        self.library = BuildLibrary(self.base / "bm" / "build-library")
        self.store = ArtifactStore(self.base / "store")
        raw = {
            "schema_version": 1, "build": {"id": "demo", "version": "1.0.0", "name": "Demo"},
            "addons": [{"addon_id": DEMO, "state": "enabled"}],
            "config": {"packages": ["shared"],
                       "managed_settings": [{"addon_id": DEMO, "keys": ["quality"]}],
                       "managed_files": ["userdata/keymaps/demo.xml"]},
            "platform_profiles": {"macos": {}},
            "device_profiles": {"desk": {"extends": "macos"}},
            "private_overlay": {"type": "local_file", "overlay_id": "safe-overlay", "required": False},
        }
        frozen = FrozenBuildManifest(1, "demo", "Demo", "2026-10-06T00:00:00Z", "21.0", "macos",
                                     CaptureStatus.COMPLETE, (), ("shared",))
        descriptor = {"schema_version": 1, "id": "shared",
                      "settings": [{"addon_id": DEMO, "key": "quality", "type": "string", "value": "high"}],
                      "files": [{"source": "keys.xml", "destination": "userdata/keymaps/demo.xml"}]}
        source = self.base / "source"
        (source / "manifest.json").write_text(json.dumps(raw))
        (source / "frozen.json").write_text(frozen.to_json())
        (source / "packages" / "shared" / "package.json").write_text(json.dumps(descriptor))
        (source / "packages" / "shared" / "keys.xml").write_bytes(self.asset)
        self.entry = self.library.register(str(source / "manifest.json"), str(source / "frozen.json"),
                                           str(source / "packages"))
        self.fs, self.folder, self.work = LocalFs(), str(self.base / "dest"), self.base / "work"
        self.library_b = BuildLibrary(self.base / "library-b")
        self.store_b = ArtifactStore(self.base / "store-b")

    def export(self):
        return export_build(self.library, self.store, self.entry.entry_id, self.folder, self.fs, self.work)

    def members(self, path):
        with zipfile.ZipFile(path) as archive:
            return {i.filename: i for i in archive.infolist()}


class ReportedFailureTests(CompatFixture):
    def test_the_reported_asset_really_exceeds_the_import_ratio_when_deflated(self):
        self.assertGreater(len(KEYMAP), MAX_RATIO * len(deflated(KEYMAP)))
        self.assertLess(len(deflated(KEYMAP)), 1000)                              # the report: 545 bytes

    def test_export_then_import_round_trips(self):
        result = self.export()
        imported = import_package(result.path, self.fs, self.library_b, self.store_b, self.work)
        self.assertEqual(("imported", self.entry.entry_id), (imported.status, imported.entry_id))
        self.assertEqual(self.library.public_bundle(self.entry.entry_id),
                         self.library_b.public_bundle(imported.entry_id))
        self.assertEqual([], os.listdir(self.work))

    def test_the_excessively_compressible_member_is_stored_and_the_rest_is_still_compressed(self):
        info = self.members(self.export().path)
        keymap = info["build/packages/shared/keys.xml"]
        self.assertEqual(zipfile.ZIP_STORED, keymap.compress_type)
        self.assertEqual(len(KEYMAP), keymap.compress_size)
        self.assertEqual(zipfile.ZIP_DEFLATED, info["build/manifest.json"].compress_type)


class ArchiveLimitConsistencyTests(CompatFixture):
    def test_every_member_of_every_export_satisfies_the_import_rules(self):
        for info in self.members(self.export().path).values():
            self.assertLessEqual(info.file_size, max(1, info.compress_size) * MAX_RATIO, info.filename)

    def test_the_package_index_is_held_to_the_same_rule(self):
        """A huge, compressible index would be refused by the importer; it is stored when deflating would break the ratio."""
        big = {"index": "x" * 600_000}
        with io.BytesIO() as out:
            with zipfile.ZipFile(out, "w") as archive:
                bt._add(archive, MANIFEST_NAME, json.dumps(big).encode())
            member = zipfile.ZipFile(io.BytesIO(out.getvalue())).infolist()[0]
        self.assertLessEqual(member.file_size, max(1, member.compress_size) * MAX_RATIO)
        self.assertEqual(zipfile.ZIP_STORED, member.compress_type)

    def test_export_is_deterministic(self):
        first = Path(self.export().path).read_bytes()
        (self.base / "dest2").mkdir()
        second = export_build(self.library, self.store, self.entry.entry_id, str(self.base / "dest2"), self.fs, self.work)
        self.assertEqual(first, Path(second.path).read_bytes())

    def test_a_package_the_importer_would_refuse_is_never_published(self):
        """Safety net: whatever produced it, the finished local ZIP is validated against the import bounds first."""
        real = bt._add

        def always_deflate(archive, name, data, *, compress=True):         # the pre-fix behaviour
            info = zipfile.ZipInfo(name, date_time=bt._FIXED_TIME)
            info.external_attr = (bt.stat.S_IFREG | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)

        with mock.patch.object(bt, "_add", always_deflate):
            with self.assertRaises(TransferError) as caught:
                self.export()
        self.assertIn(caught.exception.code, ("too_large", "internal"))
        self.assertEqual([], os.listdir(self.folder))                          # nothing published, no probe or partial
        self.assertEqual([], os.listdir(self.work))

    def test_the_importer_still_refuses_a_hostile_ratio(self):
        """Import validation is not weakened: a package that really does break the ratio is refused."""
        genuine = Path(self.export().path).read_bytes()
        with zipfile.ZipFile(io.BytesIO(genuine)) as z:
            members = {i.filename: z.read(i) for i in z.infolist()}
        index = json.loads(members[MANIFEST_NAME])
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in members.items():
                z.writestr(name, data)                                         # deflated: ratio far above 500
        path = Path(self.folder) / "hostile.buildmanager.zip"
        path.write_bytes(out.getvalue())
        with self.assertRaises(TransferError) as caught:
            import_package(str(path), self.fs, self.library_b, self.store_b, self.work)
        self.assertEqual("too_large", caught.exception.code)
        self.assertEqual((), self.library_b.list_builds())

    def test_oversized_members_are_refused_at_export_with_the_importers_code(self):
        with mock.patch.object(bt, "MAX_CONFIG_MEMBER_BYTES", 1000):
            with self.assertRaises(TransferError) as caught:
                self.export()
        self.assertEqual("too_large", caught.exception.code)
        self.assertEqual([], os.listdir(self.folder))

    def test_an_oversized_index_is_refused_at_export(self):
        with mock.patch.object(bt, "MAX_MANIFEST_BYTES", 100):
            with self.assertRaises(TransferError) as caught:
                self.export()
        self.assertEqual("too_large", caught.exception.code)
        self.assertEqual([], os.listdir(self.folder))


class BoundedMemoryTests(CompatFixture):
    asset = b"<keymap>" + b" " * (3 * 1024 * 1024) + b"</keymap>"

    def test_a_large_compressible_asset_round_trips_within_a_small_memory_bound(self):
        import gc
        import tracemalloc
        gc.collect()
        tracemalloc.start()
        try:
            result = self.export()
            imported = import_package(result.path, self.fs, self.library_b, self.store_b, self.work)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual("imported", imported.status)
        self.assertLess(peak, 40 * 1024 * 1024, f"peak {peak}")


if __name__ == "__main__":
    unittest.main()
