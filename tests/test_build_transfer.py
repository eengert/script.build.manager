"""Build export/import: complete round trips between isolated libraries, VFS simulations (local, SMB, NFS), corruption,
conflicts, interrupted transfers and privacy boundaries. Offline; no Kodi, no network, no real profile."""
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from resources.lib.artifacts import ArtifactStore
from resources.lib.build_library import BuildLibrary
from resources.lib.build_transfer import (
    MANIFEST_NAME, SUFFIX, ExportResult, TransferError, TransferFs, export_build, import_package, list_packages,
    package_filename, write_package,
)
from tests import test_create_workflow as cw


class FakeFs(TransferFs):
    """An in-memory remote folder tree with fault injection; the same object serves smb://, nfs:// and local paths."""

    def __init__(self, folders=("smb://nas/builds",)):
        self.files, self.dirs = {}, set()
        for folder in folders:
            self.dirs.add(folder.rstrip("/"))
        self.fail_after = None          # raise after this many bytes were written
        self.corrupt_writes = False     # silently damage what is stored
        self.truncate_to = None         # store only this many bytes, report success
        self.rename_ok = True
        self.lie_size = None
        self.writes = []

    def isdir(self, path): return path.rstrip("/") in self.dirs
    def exists(self, path): return path in self.files or path.rstrip("/") in self.dirs
    def listdir(self, path):
        prefix = path.rstrip("/") + "/"
        return [], [p[len(prefix):] for p in self.files if p.startswith(prefix) and "/" not in p[len(prefix):]]
    def size(self, path):
        return self.lie_size if self.lie_size is not None else len(self.files[path])
    def read_chunks(self, path):
        data = self.files[path]
        for i in range(0, len(data), 65536):
            yield data[i:i + 65536]
    def write_new(self, path, chunks):
        if path in self.files:
            raise FileExistsError(path)
        buffer = bytearray()
        self.files[path] = buffer
        self.writes.append(path)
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
    def rename(self, source, destination):
        if not self.rename_ok or destination in self.files:
            return False
        self.files[destination] = self.files.pop(source)
        return True
    def delete(self, path): return self.files.pop(path, None) is not None


class Fixture(unittest.TestCase):
    def setUp(self):
        base = cw.WorkflowTests("test_all_eligible_selected_and_private_on")
        base.setUp()
        self.addCleanup(base.doCleanups)
        self.source = base
        terminal = base.execute()
        self.assertEqual(32736, terminal.string_id)
        self.entry = base.library.list_builds()[0]
        self.assertEqual(self.entry.entry_id, terminal.entry_id)        # lets the UI offer an export right away
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "work").mkdir()
        self.library_b = BuildLibrary(self.tmp / "library-b")
        self.store_b = ArtifactStore(self.tmp / "store-b")
        self.fs = FakeFs()
        self.folder = "smb://nas/builds"

    def export(self, fs=None, folder=None, source=None):
        source = source or self.source
        return export_build(source.library, source.artifacts, source.library.list_builds()[0].entry_id,
                            self.folder if folder is None else folder, fs or self.fs, self.tmp / "work")

    def do_import(self, path, fs=None):
        return import_package(path, fs or self.fs, self.library_b, self.store_b, self.tmp / "work")

    def package_bytes(self):
        result = self.export()
        return self.fs.files[result.path]

    def rewrite(self, mutate, *, reindex=True):
        """A modified copy of the exported package; ``mutate(members) -> members`` works on {name: bytes}."""
        with zipfile.ZipFile(io.BytesIO(self.package_bytes())) as z:
            members = {i.filename: z.read(i) for i in z.infolist()}
        members = mutate(members)
        if reindex and MANIFEST_NAME in members:
            index = json.loads(members[MANIFEST_NAME])
            index["members"] = {n: {"size": len(d), "sha256": hashlib.sha256(d).hexdigest()}
                                for n, d in members.items() if n != MANIFEST_NAME}
            members[MANIFEST_NAME] = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in members.items():
                z.writestr(name, data)
        path = "smb://nas/builds/modified.buildmanager.zip"
        self.fs.files[path] = out.getvalue()
        return path

    def assert_nothing_imported(self):
        self.assertEqual((), self.library_b.list_builds())
        self.assertEqual([], list((self.tmp / "store-b" / "artifacts").glob("*")))
        self.assertEqual([], os.listdir(self.tmp / "work"))             # staging is always cleaned up


class NamingTests(unittest.TestCase):
    def test_readable_safe_names(self):
        self.assertEqual("My Build 1.2.3" + SUFFIX, package_filename("My Build", "1.2.3"))
        for hostile in ("../../etc/passwd", "a/b\\c:d", "x\x00y\n", "", "   ", "..", "‮evil"):
            name = package_filename(hostile, "1.0.0")
            self.assertTrue(name.endswith(SUFFIX))
            self.assertFalse(any(c in name for c in "/\\:\x00\n‮"), name)
            self.assertNotIn("..", name[:-len(SUFFIX)])
        self.assertLessEqual(len(package_filename("n" * 500, "1" * 500)), 120)


class ExportTests(Fixture):
    def test_writes_a_readable_package_to_the_folder(self):
        result = self.export()
        self.assertEqual("written", result.status)
        self.assertEqual(package_filename(self.entry.display_name, self.entry.build_version), result.filename)
        self.assertEqual(self.folder + "/" + result.filename, result.path)
        self.assertEqual([result.filename], list_packages(self.folder, self.fs))
        self.assertEqual([], [p for p in self.fs.files if p.endswith(".partial")])

    def test_layout_is_exactly_the_allowlist(self):
        data = self.package_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            self.assertIsNone(z.testzip())
        self.assertIn(MANIFEST_NAME, names)
        for name in names:
            self.assertTrue(name == MANIFEST_NAME or name.startswith(("build/", "artifacts/")), name)
        self.assertTrue(any(n.startswith("artifacts/") and n.endswith(".zip") for n in names))
        self.assertIn("build/manifest.json", names)
        self.assertIn("build/frozen.json", names)

    def test_export_is_deterministic(self):
        first = self.package_bytes()
        other = FakeFs()
        self.export(fs=other)
        self.assertEqual(first, next(iter(other.files.values())))

    def test_repeating_an_identical_export_writes_nothing(self):
        first = self.export()
        writes = len(self.fs.writes)
        again = self.export()
        self.assertEqual(("identical", first.filename), (again.status, again.filename))
        self.assertEqual(writes, len(self.fs.writes))

    def test_local_copies_are_counted_for_disclosure(self):
        self.assertEqual(0, self.export().local_copies)

    def test_a_different_file_with_the_same_name_is_never_overwritten(self):
        target = self.folder + "/" + package_filename(self.entry.display_name, self.entry.build_version)
        self.fs.files[target] = b"somebody else's file"
        result = self.export()
        self.assertEqual("written", result.status)
        self.assertNotEqual(target, result.path)
        self.assertIn("(2)", result.filename)
        self.assertEqual(b"somebody else's file", self.fs.files[target])

    def test_a_foreign_partial_file_blocks_the_export_untouched(self):
        target = self.folder + "/" + package_filename(self.entry.display_name, self.entry.build_version)
        self.fs.files[target + ".partial"] = b"in progress"
        with self.assertRaises(TransferError) as caught:
            self.export()
        self.assertEqual("conflict", caught.exception.code)
        self.assertEqual(b"in progress", self.fs.files[target + ".partial"])

    def test_destination_problems(self):
        for folder, code in (("", "destination_missing"), ("   ", "destination_missing"),
                             ("smb://nas/missing", "destination_unavailable")):
            with self.subTest(folder=folder), self.assertRaises(TransferError) as caught:
                self.export(folder=folder)
            self.assertEqual(code, caught.exception.code)

    def test_interrupted_writes_leave_nothing_behind(self):
        for setup in (lambda fs: setattr(fs, "fail_after", 500),
                      lambda fs: setattr(fs, "corrupt_writes", True),
                      lambda fs: setattr(fs, "truncate_to", 1000),
                      lambda fs: setattr(fs, "rename_ok", False)):
            with self.subTest():
                self.fs = FakeFs()
                setup(self.fs)
                with self.assertRaises(TransferError) as caught:
                    self.export()
                self.assertEqual("write_failed", caught.exception.code)
                self.assertEqual({}, self.fs.files)
                self.assertEqual([], os.listdir(self.tmp / "work"))

    def test_an_unknown_build_is_refused(self):
        with self.assertRaises(TransferError) as caught:
            export_build(self.source.library, self.source.artifacts, "0" * 64, self.folder, self.fs, self.tmp / "work")
        self.assertEqual("not_found", caught.exception.code)

    def test_a_build_with_a_missing_artifact_is_incomplete(self):
        for path in (self.source.base / "artifacts" / "artifacts").glob("*.zip"):
            path.unlink()
        with self.assertRaises(TransferError) as caught:
            self.export()
        self.assertEqual("incomplete_build", caught.exception.code)
        self.assertEqual({}, self.fs.files)


class RoundTripTests(Fixture):
    def test_round_trip_through_smb_nfs_and_local_style_folders(self):
        for folder in ("smb://nas/share/Builds", "nfs://10.0.0.5/export/builds", "special://home/transfer"):
            with self.subTest(folder=folder):
                self.setUp()
                self.fs = FakeFs((folder,))
                result = export_build(self.source.library, self.source.artifacts, self.entry.entry_id, folder, self.fs,
                                      self.tmp / "work")
                imported = self.do_import(result.path)
                self.assertEqual("imported", imported.status)
                self.assertEqual(self.entry.entry_id, imported.entry_id)

    def test_imported_build_equals_the_original_and_is_complete(self):
        imported = self.do_import(self.export().path)
        a = self.source.library.public_bundle(self.entry.entry_id)
        b = self.library_b.public_bundle(imported.entry_id)
        self.assertEqual(a, b)
        self.assertEqual(hashlib.sha256(json.dumps(b, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                         imported.entry_id)                                     # the canonical key is preserved
        for node in __import__("resources.lib.frozen", fromlist=["x"]).FrozenBuildManifest.from_dict(b["frozen"]).addons:
            if node.artifact:
                self.assertEqual(self.source.artifacts.read_bytes(node.artifact.sha256),
                                 self.store_b.read_bytes(node.artifact.sha256))
                self.assertEqual(node.artifact, self.store_b.find(node.addon_id, node.version))

    def test_import_never_installs_selects_or_applies(self):
        self.do_import(self.export().path)
        self.assertIsNone(self.library_b.current_selection())
        self.assertIsNone(self.library_b.publication_journal())
        self.assertEqual(1, len(self.library_b.list_builds()))

    def test_repeat_import_changes_nothing(self):
        path = self.export().path
        first = self.do_import(path)
        before = sorted(p.name for p in (self.tmp / "store-b" / "artifacts").glob("*"))
        again = self.do_import(path)
        self.assertEqual(("already_present", first.entry_id), (again.status, again.entry_id))
        self.assertEqual(before, sorted(p.name for p in (self.tmp / "store-b" / "artifacts").glob("*")))
        self.assertEqual(1, len(self.library_b.list_builds()))

    def test_a_different_build_with_the_same_name_and_version_conflicts_without_change(self):
        other = cw.WorkflowTests("test_all_eligible_selected_and_private_on")
        other.setUp()
        self.addCleanup(other.doCleanups)
        other.clock.return_value = "2026-10-07T00:00:00Z"
        self.assertEqual(32736, other.execute().string_id)
        self.do_import(self.export(source=other).path)
        stored = sorted(p.name for p in (self.tmp / "store-b" / "artifacts").glob("*"))
        with self.assertRaises(TransferError) as caught:
            self.do_import(self.export().path)
        self.assertEqual("conflict", caught.exception.code)
        self.assertEqual(1, len(self.library_b.list_builds()))
        self.assertEqual(stored, sorted(p.name for p in (self.tmp / "store-b" / "artifacts").glob("*")))   # nothing added
        self.assertEqual([], os.listdir(self.tmp / "work"))

    def test_the_library_listing_of_a_registered_build_is_unchanged_by_transfer(self):
        before = self.source.library.list_builds()
        self.do_import(self.export().path)
        self.assertEqual(before, self.source.library.list_builds())
        self.assertEqual(before, self.library_b.list_builds())


class PrivacyTests(Fixture):
    def test_no_private_value_overlay_or_credential_is_in_any_member(self):
        secret = cw.SECRET.encode()
        self.assertTrue(list((self.source.base).rglob("*.json")))        # the private store really holds it
        found = [p for p in self.source.base.rglob("*") if p.is_file() and secret in p.read_bytes()]
        self.assertTrue(found, "fixture sanity: the secret exists somewhere in the source profile")
        data = self.package_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                self.assertNotIn(secret, z.read(info), info.filename)
                self.assertNotIn("overlay", info.filename.lower().replace("private_overlay", ""))
        self.assertNotIn(secret, data)

    def test_the_package_never_reaches_the_private_store(self):
        before = {p: p.read_bytes() for p in self.source.base.rglob("*") if p.is_file() and "private" in str(p).lower()}
        self.export()
        after = {p: p.read_bytes() for p in self.source.base.rglob("*") if p.is_file() and "private" in str(p).lower()}
        self.assertEqual(before, after)

    def test_a_package_that_smuggles_private_declarations_is_refused_by_library_validation(self):
        def mutate(members):
            manifest = json.loads(members["build/manifest.json"])
            manifest["private_overlay"] = {"overlay_id": "x", "path_hint": "/Users/eengert/secret"}
            members["build/manifest.json"] = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
            return members
        with self.assertRaises(TransferError) as caught:
            self.do_import(self.rewrite(mutate))
        self.assertEqual("invalid_package", caught.exception.code)
        self.assert_nothing_imported()


class CorruptionTests(Fixture):
    def refused(self, path, code="invalid_package"):
        with self.assertRaises(TransferError) as caught:
            self.do_import(path)
        self.assertEqual(code, caught.exception.code)
        self.assert_nothing_imported()

    def test_flipped_bytes_anywhere_are_refused(self):
        original = self.package_bytes()
        offsets = []
        with zipfile.ZipFile(io.BytesIO(original)) as z:
            for info in z.infolist():            # the first stored byte of every member, plus the directory tail
                offsets.append((info.filename, info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)))
        offsets += [("directory", len(original) - 40), ("end record", len(original) - 5)]
        for label, offset in offsets:
            with self.subTest(label=label):
                damaged = bytearray(original)
                damaged[offset] ^= 0x55
                path = "smb://nas/builds/damaged.buildmanager.zip"
                self.fs.files[path] = bytes(damaged)
                with self.assertRaises(TransferError):
                    self.do_import(path)
                self.assert_nothing_imported()

    def test_truncated_and_empty_transfers_are_refused(self):
        original = self.package_bytes()
        for size in (0, 10, len(original) // 2, len(original) - 1):
            with self.subTest(size=size):
                self.fs.files["smb://nas/builds/cut.buildmanager.zip"] = original[:size]
                with self.assertRaises(TransferError):
                    self.do_import("smb://nas/builds/cut.buildmanager.zip")
                self.assert_nothing_imported()

    def test_a_read_that_ends_short_of_the_declared_size_is_a_failed_transfer(self):
        path = self.export().path
        self.fs.lie_size = len(self.fs.files[path]) + 10
        self.refused(path, "read_failed")

    def test_not_a_zip(self):
        self.fs.files["smb://nas/builds/x.buildmanager.zip"] = b"hello"
        self.refused("smb://nas/builds/x.buildmanager.zip")

    def test_structural_attacks(self):
        def add(name, data=b"x", **kw):
            def mutate(members):
                members[name] = data
                return members
            return mutate
        cases = {
            "traversal": add("build/../../evil"), "absolute": add("/etc/evil"), "backslash": add("build\\evil"),
            "unlisted location": add("other/file.txt"), "nested too deep": add("build/packages/" + "a/" * 10 + "f"),
            "control char": add("build/packages/p/a\x01b"), "colon": add("build/packages/p/a:b"),
            "bad artifact name": add("artifacts/not-a-hash.zip"),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                self.refused(self.rewrite(mutate, reindex=False))

    def test_index_and_content_must_agree_exactly(self):
        def missing(members):
            members.pop(next(n for n in members if n.startswith("artifacts/")))
            return members
        def extra(members):
            members["build/packages/zz/extra.bin"] = b"x"
            return members
        for label, mutate, reindex in (("missing artifact", missing, False), ("extra member", extra, False),
                                       ("missing artifact reindexed", missing, True)):
            with self.subTest(label):
                self.refused(self.rewrite(mutate, reindex=reindex))

    def test_a_wrong_hash_in_the_index_is_refused(self):
        def mutate(members):
            index = json.loads(members[MANIFEST_NAME])
            name = next(iter(index["members"]))
            index["members"][name]["sha256"] = "0" * 64
            members[MANIFEST_NAME] = json.dumps(index).encode()
            return members
        self.refused(self.rewrite(mutate, reindex=False))

    def test_a_swapped_artifact_is_refused_even_with_a_consistent_index(self):
        def mutate(members):
            names = [n for n in members if n.startswith("artifacts/")]
            members[names[0]] = members[names[1]]
            return members
        self.refused(self.rewrite(mutate))

    def test_an_artifact_for_another_identity_is_refused(self):
        def mutate(members):
            name = next(n for n in members if n.startswith("artifacts/"))
            data = members.pop(name)
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(out, "w") as zout:
                for item in zin.infolist():
                    zout.writestr(item.filename, zin.read(item).replace(b'version="1.0.0"', b'version="9.9.9"'))
            members["artifacts/" + hashlib.sha256(out.getvalue()).hexdigest() + ".zip"] = out.getvalue()
            return members
        self.refused(self.rewrite(mutate))

    def test_symlink_members_and_duplicate_names_are_refused(self):
        original = self.package_bytes()
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(original)) as zin, zipfile.ZipFile(out, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item)
                if item.filename == "build/frozen.json":
                    link = zipfile.ZipInfo(item.filename)
                    link.external_attr = (stat.S_IFLNK | 0o777) << 16
                    zout.writestr(link, data)
                else:
                    zout.writestr(item, data)
        self.fs.files["smb://nas/builds/link.buildmanager.zip"] = out.getvalue()
        self.refused("smb://nas/builds/link.buildmanager.zip")
        def duplicate(members):
            members["Build/manifest.json"] = b"{}"
            return members
        self.refused(self.rewrite(duplicate, reindex=False))

    def test_a_zip_bomb_is_refused_before_extraction(self):
        def mutate(members):
            members["build/packages/bomb/package.json"] = b"0" * (40 * 1024 * 1024)
            return members
        with self.assertRaises(TransferError) as caught:
            self.do_import(self.rewrite(mutate))
        self.assertEqual("too_large", caught.exception.code)
        self.assert_nothing_imported()

    def test_unreferenced_files_cannot_ride_along(self):
        def mutate(members):
            members["build/packages/unused/package.json"] = b"{}"
            return members
        with self.assertRaises(TransferError):
            self.do_import(self.rewrite(mutate))
        self.assert_nothing_imported()

    def test_a_package_that_fails_library_validation_stores_nothing(self):
        def mutate(members):
            frozen = json.loads(members["build/frozen.json"])
            frozen["build_id"] = "someone-else"
            members["build/frozen.json"] = json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode()
            return members
        self.refused(self.rewrite(mutate))

    def test_a_valid_package_with_a_lying_identity_is_refused(self):
        def mutate(members):
            index = json.loads(members[MANIFEST_NAME])
            index["build"]["version"] = "9.9.9"
            members[MANIFEST_NAME] = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
            return members
        self.refused(self.rewrite(mutate, reindex=False))


class ListingTests(Fixture):
    def test_only_finished_packages_are_listed(self):
        self.fs.files.update({
            self.folder + "/A 1.0.0" + SUFFIX: b"x", self.folder + "/B 1.0.0" + SUFFIX + ".partial": b"x",
            self.folder + "/notes.txt": b"x", self.folder + "/C 2.0.0" + SUFFIX.upper(): b"x"})
        self.assertEqual(["A 1.0.0" + SUFFIX, "C 2.0.0" + SUFFIX.upper()], list_packages(self.folder, self.fs))

    def test_an_unreadable_folder_is_reported(self):
        class Broken(FakeFs):
            def listdir(self, path): raise OSError("gone")
        with self.assertRaises(TransferError):
            list_packages(self.folder, Broken())


if __name__ == "__main__":
    unittest.main()
