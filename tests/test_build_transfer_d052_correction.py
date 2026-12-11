"""D-052 correction: one reproduction per independent-review blocker, written against the BASELINE first (each fails
there) and kept as regression tests. Offline: no Kodi, no network, no real profile.

3 validated snapshot   4 artifact metadata   5 import recovery   6 memory
(1 export ownership and 2 temporary storage were reviewed again and are covered, with real filesystem primitives, in
tests/test_build_transfer_d052_remaining.py; 3 ZIP memory boundary likewise.)
"""
import gc
import hashlib
import io
import json
import os
import re
import tempfile
import tracemalloc
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from resources.lib import build_library as bl
from resources.lib.artifacts import ArtifactStore, ArtifactStoreError
from resources.lib.build_library import BuildLibrary, LibraryError
from resources.lib import build_transfer as bt
from resources.lib.build_transfer import (
    MANIFEST_NAME, SUFFIX, LocalFs, TransferError, XbmcVfsFs, export_build, import_package, list_packages,
    package_filename,
)
from tests import test_create_workflow as cw
from tests.kodi_vfs_fake import FakeXbmcvfs, KodiFs
from tests.test_build_transfer import Fixture, SmbFixture

TOKEN = re.compile(r" \([0-9a-f]{12}\)")


class KodiFixture(SmbFixture):
    """Exports go to a real local folder (the only place they can go); imports read from a simulated SMB share."""

    def foreign_build_package(self):
        """A complete, valid package of a different build that has the same name and version (hence the same name)."""
        other = cw.WorkflowTests("test_all_eligible_selected_and_private_on")
        other.setUp()
        self.addCleanup(other.doCleanups)
        other.clock.return_value = "2026-10-07T00:00:00Z"
        self.assertEqual(32736, other.execute().string_id)
        (self.tmp / "foreign-dest").mkdir(exist_ok=True)
        result = export_build(other.library, other.artifacts, other.library.list_builds()[0].entry_id,
                              str(self.tmp / "foreign-dest"), self.local_fs, self.tmp / "work")
        return self.local_fs_read(result.path)


# ---- 3. validated snapshot -------------------------------------------------------------------------------------------------

class ValidatedSnapshotTests(KodiFixture):
    def test_export_contains_exactly_the_bundle_that_was_validated(self):
        real_read = bl._read_at
        key = self.entry.entry_id
        path = next(self.source.base.rglob(key + ".json"))
        genuine = path.read_bytes()
        other = cw.WorkflowTests("test_all_eligible_selected_and_private_on")
        other.setUp()
        self.addCleanup(other.doCleanups)
        other.clock.return_value = "2026-10-07T00:00:00Z"
        self.assertEqual(32736, other.execute().string_id)
        other_key = other.library.list_builds()[0].entry_id
        different = next(other.base.rglob(other_key + ".json")).read_bytes()
        self.assertNotEqual(genuine, different)
        reads = []

        def swap_after_first_read(fd, relative, limit):
            data = real_read(fd, relative, limit)
            if relative == "builds/" + key + ".json":
                reads.append(1)
                path.write_bytes(different)          # the file changes after it was read; a second read would see it
            return data

        with mock.patch.object(bl, "_read_at", swap_after_first_read):
            try:
                result = export_build(self.source.library, self.source.artifacts, key, self.folder, self.fs,
                                      self.tmp / "work")
            except TransferError:
                return                               # refusing is acceptable; exporting unvalidated bytes is not
        self.assertEqual(1, len(reads), "the build file must be read exactly once")
        with zipfile.ZipFile(io.BytesIO(bytes(self.fs.files[result.path]))) as z:
            manifest = json.loads(z.read("build/manifest.json"))
            frozen = json.loads(z.read("build/frozen.json"))
            index = json.loads(z.read(MANIFEST_NAME))
        expected = json.loads(genuine)
        self.assertEqual(expected["manifest"], manifest)
        self.assertEqual(expected["frozen"], frozen)
        self.assertEqual(key, index["entry_key"])
        canonical = json.dumps({"schema_version": 1, "manifest": manifest, "frozen": frozen,
                                "packages": expected["packages"]}, sort_keys=True, separators=(",", ":"))
        self.assertEqual(key, hashlib.sha256(canonical.encode()).hexdigest())


# ---- 4. artifact metadata ------------------------------------------------------------------------------------------------------

class ArtifactMetadataTests(KodiFixture):
    def reindexed(self, edit_index):
        def mutate(members):
            index = json.loads(members[MANIFEST_NAME])
            edit_index(index)
            members[MANIFEST_NAME] = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
            return members
        return self.rewrite(mutate, reindex=False)

    def refused(self, path):
        with self.assertRaises(TransferError) as caught:
            self.do_import(path)
        self.assertEqual("invalid_package", caught.exception.code)
        self.assert_nothing_imported()

    def test_a_duplicated_index_record_is_refused(self):
        self.refused(self.reindexed(lambda index: index["artifacts"].append(dict(index["artifacts"][0]))))

    def test_every_field_of_every_record_is_bound_to_the_frozen_manifest(self):
        edits = {
            "size": lambda r: r.update(size=r["size"] + 1),
            "addon_id": lambda r: r.update(addon_id="plugin.other"),
            "version": lambda r: r.update(version="9.9.9"),
            "filename": lambda r: r.update(filename="evil.zip"),
            "source": lambda r: r.update(source="https://evil.example/x.zip"),
            "extra field": lambda r: r.update(note="x"),
            "missing field": lambda r: r.pop("source"),
            "wrong type": lambda r: r.update(size="207"),
        }
        for label, edit in edits.items():
            with self.subTest(label):
                self.refused(self.reindexed(lambda index, edit=edit: edit(index["artifacts"][0])))

    def test_a_record_that_is_not_an_object_is_refused(self):
        self.refused(self.reindexed(lambda index: index["artifacts"].append("junk")))
        self.refused(self.reindexed(lambda index: index["artifacts"].append(None)))

    def test_a_record_for_a_digest_no_node_references_is_refused(self):
        def edit(index):
            record = dict(index["artifacts"][0])
            record["sha256"] = "1" * 64
            index["artifacts"].append(record)
        self.refused(self.reindexed(edit))

    def test_a_missing_record_is_refused(self):
        self.refused(self.reindexed(lambda index: index["artifacts"].pop()))

    def test_a_member_size_that_contradicts_the_record_is_refused(self):
        def edit(index):
            name = next(n for n in index["members"] if n.startswith("artifacts/"))
            index["members"][name]["size"] += 1
        self.refused(self.reindexed(edit))


# ---- 5. import recovery ------------------------------------------------------------------------------------------------------------

class Crash(BaseException):
    """A kill: nothing catches it, nothing after it runs."""


class ImportRecoveryTests(KodiFixture):
    def test_an_artifact_published_without_its_metadata_by_a_killed_import_is_recovered(self):
        path = self.export().path
        real = ArtifactStore._publish_metadata
        calls = []

        def killed(self_, meta_path, metadata):
            calls.append(meta_path)
            raise Crash()

        with mock.patch.object(ArtifactStore, "_publish_metadata", killed):
            with self.assertRaises(Crash):
                self.do_import(path)
        self.assertTrue(list((self.tmp / "store-b" / "artifacts").glob("*.zip")))     # the interrupted state is real
        self.assertEqual((), self.library_b.list_builds())
        for _ in range(2):                                                          # the retry completes, and repeats cleanly
            imported = self.do_import(path)
        self.assertEqual("already_present", imported.status)
        self.assertEqual(1, len(self.library_b.list_builds()))
        for z in (self.tmp / "store-b" / "artifacts").glob("*.zip"):
            self.assertTrue((z.with_suffix(".json")).exists())

    def test_a_failure_after_publication_does_not_destroy_what_another_import_may_already_rely_on(self):
        path = self.export().path
        real = ArtifactStore._publish_metadata
        state = {"first": True}

        def flaky(self_, meta_path, metadata):
            if state["first"]:
                state["first"] = False
                raise ArtifactStoreError("metadata publication failed")
            return real(self_, meta_path, metadata)

        with mock.patch.object(ArtifactStore, "_publish_metadata", flaky):
            with self.assertRaises(TransferError):
                self.do_import(path)
        self.assertEqual((), self.library_b.list_builds())
        self.assertEqual("imported", self.do_import(path).status)

    def test_two_importers_publishing_the_same_artifact_both_succeed(self):
        path = self.export().path
        real = ArtifactStore._publish_metadata
        other_store = ArtifactStore(self.tmp / "store-b")
        other_library = BuildLibrary(self.tmp / "library-c")
        state = {"depth": 0}

        def interleaved(self_, meta_path, metadata):
            if state["depth"] == 0:
                state["depth"] = 1
                self.assertEqual("imported", import_package(path, self.fs, other_library, other_store,
                                                            self.tmp / "work").status)
            return real(self_, meta_path, metadata)

        with mock.patch.object(ArtifactStore, "_publish_metadata", interleaved):
            self.assertEqual("imported", self.do_import(path).status)
        self.assertEqual(1, len(self.library_b.list_builds()))

    def test_a_registration_that_reports_failure_but_took_effect_is_reconciled_to_success(self):
        path = self.export().path
        for name in ("register", "register_bundle"):
            if hasattr(BuildLibrary, name):
                real = getattr(self.library_b, name)

                def lying(*args, _real=real, **kwargs):
                    _real(*args, **kwargs)
                    raise LibraryError("build_library_unavailable")

                setattr(self.library_b, name, lying)
        result = self.do_import(path)
        self.assertEqual("imported", result.status)
        self.assertEqual(1, len(self.library_b.list_builds()))
        self.assertEqual(result.entry_id, self.library_b.list_builds()[0].entry_id)

    def test_a_registration_that_failed_for_real_is_reported_and_leaves_the_library_unchanged(self):
        path = self.export().path
        for name in ("register", "register_bundle"):
            if hasattr(BuildLibrary, name):
                def failing(*args, **kwargs):
                    raise LibraryError("build_library_unavailable")
                setattr(self.library_b, name, failing)
        with self.assertRaises(TransferError) as caught:
            self.do_import(path)
        self.assertEqual("write_failed", caught.exception.code)
        self.assertEqual((), self.library_b.list_builds())
        self.assertEqual([], os.listdir(self.tmp / "work"))
        for name in ("register", "register_bundle"):
            self.library_b.__dict__.pop(name, None)
        self.assertEqual("imported", self.do_import(path).status)                     # and a retry just works

    def test_a_crash_between_artifact_storage_and_registration_is_recoverable(self):
        path = self.export().path
        for name in ("register", "register_bundle"):
            if hasattr(BuildLibrary, name):
                def killed(*args, **kwargs):
                    raise Crash()
                setattr(self.library_b, name, killed)
        with self.assertRaises(Crash):
            self.do_import(path)
        for name in ("register", "register_bundle"):
            self.library_b.__dict__.pop(name, None)
        shutil_leftovers = os.listdir(self.tmp / "work")
        for leftover in shutil_leftovers:                  # a killed process leaves only its own directory behind
            import shutil
            shutil.rmtree(self.tmp / "work" / leftover)
        self.assertEqual("imported", self.do_import(path).status)


# ---- 6. memory ---------------------------------------------------------------------------------------------------------------------

def padded_zip(addon_id, version="1.0.0", *, xml_bytes=None, _original=None):
    from tests.test_frozen import _xml
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(f"{addon_id}/addon.xml", _xml(addon_id, version) if xml_bytes is None else xml_bytes)
        archive.writestr(f"{addon_id}/media.bin", os.urandom(PAD))      # incompressible payload, stored
    return output.getvalue()


PAD = 8 * 1024 * 1024


class MemoryTests(unittest.TestCase):
    def setUp(self):
        with mock.patch.object(cw, "_zip", padded_zip):
            base = cw.WorkflowTests("test_all_eligible_selected_and_private_on")
            base.setUp()
            self.addCleanup(base.doCleanups)
            self.source = base
            self.assertEqual(32736, base.execute().string_id)
        self.entry = base.library.list_builds()[0]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "work").mkdir()
        (self.tmp / "dest").mkdir()
        self.fs = LocalFs()
        self.folder = str(self.tmp / "dest")

    def export(self):
        return export_build(self.source.library, self.source.artifacts, self.entry.entry_id, self.folder, self.fs,
                            self.tmp / "work")

    def test_export_refuses_an_oversized_build_before_reading_any_artifact(self):
        reads = []
        real = ArtifactStore.read_bytes
        with mock.patch.object(bt, "MAX_TOTAL_BYTES", PAD), \
                mock.patch.object(ArtifactStore, "read_bytes", lambda s, sha: reads.append(sha) or real(s, sha)):
            with self.assertRaises(TransferError) as caught:
                self.export()
        self.assertEqual("too_large", caught.exception.code)
        self.assertEqual([], reads)                                                  # limits are enforced before buffering
        self.assertEqual([], os.listdir(self.folder))

    def test_export_holds_at_most_one_artifact_at_a_time(self):
        gc.collect()
        tracemalloc.start()
        try:
            bt.write_package(self.source.library, self.source.artifacts, self.entry.entry_id,
                             str(self.tmp / "work" / "measured.zip"))     # the local build of the package, no fake
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        total = 3 * PAD
        self.assertLess(peak, int(total * 0.6), f"peak {peak} for {total} bytes of artifacts")

    def test_import_holds_at_most_one_artifact_at_a_time(self):
        path = self.export().path
        library, store = BuildLibrary(self.tmp / "lib-b"), ArtifactStore(self.tmp / "store-b")
        gc.collect()
        tracemalloc.start()
        try:
            self.assertEqual("imported", import_package(path, self.fs, library, store, self.tmp / "work").status)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        total = 3 * PAD
        self.assertLess(peak, int(total * 0.6), f"peak {peak} for {total} bytes of artifacts")

    def test_import_refuses_an_oversized_package_before_buffering_or_storing_anything(self):
        path = self.export().path
        library, store = BuildLibrary(self.tmp / "lib-b"), ArtifactStore(self.tmp / "store-b")
        stored = []
        with mock.patch.object(bt, "MAX_TOTAL_BYTES", PAD), \
                mock.patch.object(ArtifactStore, "import_zip", lambda *a, **k: stored.append(1)):
            with self.assertRaises(TransferError) as caught:
                import_package(path, self.fs, library, store, self.tmp / "work")
        self.assertEqual("too_large", caught.exception.code)
        self.assertEqual([], stored)
        self.assertEqual([], os.listdir(self.tmp / "work"))


if __name__ == "__main__":
    unittest.main()
