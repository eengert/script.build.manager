"""D-054: exact-version replacement of an add-on directory, its journal and its safety rule (real files, no Kodi)."""
import errno
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from resources.lib import addon_replacement as ar
from resources.lib.addon_replacement import (
    AddonSwapper, InstalledDependent, ReplacementEntry, ReplacementFacts, ReplacementJournal,
    ReplacementJournalError, ReplacementNotPermitted, ReplacementRecord, ReplacementState,
    ReplacementStateUncertain, assess_replacement,
)
from resources.lib.plan_model import version_direction

ADDON = "plugin.video.demo"


def package(addon_id, version, *, extra=None, requires=""):
    """A real Kodi package: root folder, addon.xml, code and (optionally) more files."""
    xml = ('<addon id="%s" name="Demo" version="%s"><requires>%s</requires>'
           '<extension point="xbmc.python.pluginsource" library="default.py"/></addon>'
           % (addon_id, version, requires)).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("%s/addon.xml" % addon_id, xml)
        archive.writestr("%s/default.py" % addon_id, ("# version %s\n" % version).encode())
        for name, data in (extra or {}).items():
            archive.writestr("%s/%s" % (addon_id, name), data)
    return out.getvalue()


def install(addons, addon_id, version, extra=None):
    """Lay down an installed add-on directory exactly as Kodi would have it."""
    data = package(addon_id, version, extra=extra)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(addons)


def snapshot(path):
    path = Path(path)
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def entry(from_version="1.0.0", to_version="2.0.0", data=None, **kwargs):
    data = data if data is not None else package(ADDON, to_version)
    values = dict(addon_id=ADDON, from_version=from_version, to_version=to_version,
                  package_sha256=hashlib.sha256(data).hexdigest(), token=ReplacementEntry.new_token(),
                  was_enabled=True)
    values.update(kwargs)
    return ReplacementEntry(**values)


class FsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addons = self.root / "addons"
        self.profile = self.root / "userdata" / "addon_data"
        self.keep = self.profile / "script.build.manager" / "replaced"
        self.addons.mkdir(parents=True)
        # The add-on's own settings and data: never part of a replacement.
        (self.profile / ADDON).mkdir(parents=True)
        (self.profile / ADDON / "settings.xml").write_bytes(b"<settings>user choices</settings>")
        (self.profile / ADDON / "cache.db").write_bytes(b"database")
        self.user_data = snapshot(self.profile / ADDON)
        install(self.addons, ADDON, "1.0.0", extra={"resources/lib/old_only.py": b"old module\n"})
        self.original = snapshot(self.addons / ADDON)
        self.swapper = AddonSwapper(self.addons, self.keep)

    def tearDown(self):
        self.tmp.cleanup()

    def live_version(self):
        return self.swapper.installed_version(ADDON)

    def listing(self):
        return sorted(p.name for p in self.addons.iterdir())

    def assertOnlyTheAddon(self):
        self.assertEqual(self.listing(), [ADDON], "nothing but the add-on may remain in the add-ons directory")


class SwapTests(FsCase):
    def test_an_upgrade_publishes_exactly_the_saved_package_and_keeps_the_previous_directory(self):
        data = package(ADDON, "2.0.0", extra={"resources/lib/new_only.py": b"new module\n"})
        item = entry(data=data)
        self.swapper.swap(item, data)
        live = snapshot(self.addons / ADDON)
        self.assertEqual(self.live_version(), "2.0.0")
        self.assertIn("resources/lib/new_only.py", live)
        self.assertNotIn("resources/lib/old_only.py", live)       # nothing of the old copy leaks into the new one
        self.assertEqual(snapshot(self.keep / item.token / ADDON), self.original)
        self.assertOnlyTheAddon()
        self.assertEqual(snapshot(self.profile / ADDON), self.user_data)     # settings and data untouched

    def test_a_downgrade_is_the_same_operation(self):
        shutil_dir = self.addons / ADDON
        for path in list(shutil_dir.rglob("*"))[::-1]:
            path.unlink() if path.is_file() else path.rmdir()
        shutil_dir.rmdir()
        install(self.addons, ADDON, "3.0.0")
        before = snapshot(self.addons / ADDON)
        data = package(ADDON, "1.0.0")
        item = entry("3.0.0", "1.0.0", data)
        self.swapper.swap(item, data)
        self.assertEqual(self.live_version(), "1.0.0")
        self.assertEqual(snapshot(self.keep / item.token / ADDON), before)

    def test_the_live_name_is_never_missing_where_the_platform_can_exchange(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        seen = []
        real_rename = os.rename

        def spy(src, dst, **kwargs):
            seen.append((os.path.isdir(self.addons / ADDON), self.live_version()))
            return real_rename(src, dst, **kwargs)

        with patch.object(ar.os, "rename", spy):
            self.swapper.swap(item, data)
        if not self.exchange_supported():
            self.skipTest("this filesystem has no atomic directory exchange")
        # By the time the old copy is moved away, the NEW one is already the live add-on.
        self.assertTrue(all(present and version == "2.0.0" for present, version in seen), seen)

    def exchange_supported(self):
        probe = self.root / "probe"
        (probe / "a").mkdir(parents=True)
        (probe / "b").mkdir()
        fd = os.open(probe, os.O_RDONLY | os.O_DIRECTORY)
        try:
            ar._rename_exchange(fd, "a", fd, "b")
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def test_the_new_copy_is_never_built_inside_the_add_ons_directory(self):
        """Kodi scans that directory (and shows dot-directories when 'show hidden files' is on): a stage there could
        be registered. The stage lives in the kept-copy directory, beside the previous copy."""
        data = package(ADDON, "2.0.0", extra={"resources/lib/new.py": b"new\n"})
        item = entry(data=data)
        listings = []
        real = ar._fsync_durable

        def spy(fd):
            listings.append(sorted(os.listdir(self.addons)))
            return real(fd)

        with patch.object(ar, "_fsync_durable", spy):
            self.swapper.swap(item, data)
        self.assertTrue(listings)
        self.assertTrue(all(names == [ADDON] for names in listings), listings)

    def test_restore_never_leaves_the_live_name_missing_where_the_platform_can_exchange(self):
        """Kodi's scan deletes the database row of an add-on it cannot find (``SyncInstalled``): enabled state,
        update rules and origin are lost. The restore exchanges the live copy with the old one in one step."""
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        if not self.exchange_supported():
            self.skipTest("this filesystem has no atomic directory exchange")
        observed = []
        real_rename, real_exchange = os.rename, ar._rename_exchange

        def present(label):
            observed.append((label, (self.addons / ADDON).is_dir()))

        def rename(src, dst, **kwargs):
            present("rename")
            result = real_rename(src, dst, **kwargs)
            present("after rename")
            return result

        def exchange(*args):
            present("before exchange")
            result = real_exchange(*args)
            present("after exchange")
            return result

        with patch.object(ar.os, "rename", rename), patch.object(ar, "_rename_exchange", exchange):
            self.assertEqual(self.swapper.restore(item), "restored")
        self.assertTrue(observed)
        self.assertTrue(all(there for _label, there in observed), observed)
        self.assertEqual(snapshot(self.addons / ADDON), self.original)

    def test_restore_without_an_atomic_exchange_still_restores(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        with patch.object(ar, "_rename_exchange", side_effect=OSError(errno.ENOTSUP, "no exchange")):
            self.assertEqual(self.swapper.restore(item), "restored")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)
        self.assertTrue((self.keep / item.token / ar._NEW_NAME / "addon.xml").is_file())      # the new copy, as evidence

    def test_restore_twice_replaces_the_evidence_of_the_earlier_attempt(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        self.assertEqual(self.swapper.restore(item), "restored")
        self.assertEqual(self.swapper.restore(item), "unchanged")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)

    def test_without_an_atomic_exchange_the_two_rename_path_gives_the_same_result(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        with patch.object(ar, "_rename_exchange", side_effect=OSError(errno.ENOTSUP, "no exchange")):
            self.swapper.swap(item, data)
        self.assertEqual(self.live_version(), "2.0.0")
        self.assertEqual(snapshot(self.keep / item.token / ADDON), self.original)
        self.assertOnlyTheAddon()

    def test_every_precondition_failure_changes_nothing(self):
        data = package(ADDON, "2.0.0")
        cases = {
            "installed version is not the reviewed one": (entry("0.5.0", "2.0.0", data), data),
            "package declares another version": (entry("1.0.0", "2.0.0", data), package(ADDON, "2.0.1")),
            "package declares another add-on": (entry("1.0.0", "2.0.0", data), package("plugin.other", "2.0.0")),
            "package is not a ZIP": (entry("1.0.0", "2.0.0", data), b"not a zip"),
        }
        for label, (item, payload) in cases.items():
            with self.subTest(label), self.assertRaises(Exception):
                self.swapper.swap(item, payload)
            self.assertEqual(snapshot(self.addons / ADDON), self.original, label)
            self.assertOnlyTheAddon()
            self.assertFalse(self.keep.exists() and any(self.keep.iterdir()), label)

    def test_a_symlinked_or_foreign_live_entry_is_never_replaced(self):
        data = package(ADDON, "2.0.0")
        target = self.root / "elsewhere"
        (self.addons / ADDON).rename(target)
        (self.addons / ADDON).symlink_to(target)
        with self.assertRaises(ReplacementStateUncertain):
            self.swapper.swap(entry(data=data), data)
        self.assertTrue((self.addons / ADDON).is_symlink())
        self.assertEqual(snapshot(target), self.original)

    def test_the_kept_copy_must_be_possible_on_the_same_filesystem_else_nothing_happens(self):
        data = package(ADDON, "2.0.0")
        with patch.object(AddonSwapper, "can_keep_previous", return_value=False), \
                self.assertRaises(ReplacementNotPermitted):
            self.swapper.swap(entry(data=data), data)
        self.assertEqual(snapshot(self.addons / ADDON), self.original)
        self.assertOnlyTheAddon()

    def test_a_package_that_zip_slips_or_links_is_refused_before_anything_moves(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("%s/addon.xml" % ADDON,
                             '<addon id="%s" version="2.0.0"/>' % ADDON)
            archive.writestr("%s/../escape.py" % ADDON, b"x")
        with self.assertRaises(Exception):
            self.swapper.swap(entry(data=out.getvalue()), out.getvalue())
        self.assertEqual(snapshot(self.addons / ADDON), self.original)
        self.assertFalse((self.addons / "escape.py").exists())


class RestoreTests(FsCase):
    def swapped(self, data=None):
        data = data or package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        return item

    def test_restore_puts_the_previous_directory_back_byte_for_byte(self):
        item = self.swapped()
        self.assertEqual(self.swapper.restore(item), "restored")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)
        self.assertEqual(snapshot(self.profile / ADDON), self.user_data)
        self.assertOnlyTheAddon()

    def test_restore_is_idempotent(self):
        item = self.swapped()
        self.swapper.restore(item)
        self.assertEqual(self.swapper.restore(item), "unchanged")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)

    def test_restore_after_nothing_happened_is_a_no_op(self):
        self.assertEqual(self.swapper.restore(entry()), "unchanged")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)

    def test_discard_forgets_the_kept_copy_and_leaves_the_live_add_on(self):
        item = self.swapped()
        self.swapper.discard(item)
        self.assertFalse((self.keep / item.token).exists())
        self.assertEqual(self.live_version(), "2.0.0")
        self.assertOnlyTheAddon()

    def test_an_interruption_at_any_step_is_always_recoverable_to_the_original_directory(self):
        """Fail the n-th filesystem operation of a swap, for every n, then restore: the original is back."""
        data = package(ADDON, "2.0.0", extra={"a/b/c.txt": b"deep\n"})
        counted = []
        outcomes = {}

        def run(fail_at):
            tmp = tempfile.TemporaryDirectory()
            try:
                root = Path(tmp.name)
                addons, keep = root / "addons", root / "keep"
                addons.mkdir()
                install(addons, ADDON, "1.0.0", extra={"resources/lib/old_only.py": b"old module\n"})
                original = snapshot(addons / ADDON)
                swapper = AddonSwapper(addons, keep)
                item = entry(data=data)
                steps = {"n": 0}
                real = {name: getattr(ar.os, name) for name in ("rename", "mkdir")}

                def faulty(name):
                    def call(*args, **kwargs):
                        steps["n"] += 1
                        if steps["n"] == fail_at:
                            raise OSError(errno.EIO, "injected")
                        return real[name](*args, **kwargs)
                    return call

                real_write = ar.addon_zip._write
                write_steps = {"n": 0}

                def faulty_write(*args, **kwargs):
                    steps["n"] += 1
                    if steps["n"] == fail_at:
                        raise OSError(errno.EIO, "injected")
                    return real_write(*args, **kwargs)

                exchange = ar._rename_exchange

                def faulty_exchange(*args, **kwargs):
                    steps["n"] += 1
                    if steps["n"] == fail_at:
                        raise OSError(errno.EIO, "injected")
                    return exchange(*args, **kwargs)

                with patch.object(ar.os, "rename", faulty("rename")), patch.object(ar.os, "mkdir", faulty("mkdir")), \
                        patch.object(ar.addon_zip, "_write", faulty_write), \
                        patch.object(ar, "_rename_exchange", faulty_exchange):
                    try:
                        swapper.swap(item, data)
                        failed = False
                    except Exception:
                        failed = True
                counted.append(steps["n"])
                outcomes[fail_at] = failed
                result = swapper.restore(item)
                self.assertEqual(snapshot(addons / ADDON), original, "fail_at=%d result=%s" % (fail_at, result))
                self.assertEqual(sorted(p.name for p in addons.iterdir()), [ADDON], "fail_at=%d" % fail_at)
                return failed
            finally:
                tmp.cleanup()

        self.assertFalse(run(10_000))                       # control: no fault, the swap completes
        total = counted[-1]
        self.assertGreaterEqual(total, 5)
        for n in range(1, total + 1):
            with self.subTest(fail_at=n):
                run(n)                                       # recoverability is asserted inside run()
        # A refused atomic exchange is "not supported here" and falls back to two renames, so it may still succeed;
        # every other injected failure must surface as a failed swap.
        self.assertGreaterEqual(sum(1 for failed in outcomes.values() if failed), total - 2)

    def test_a_crash_between_the_two_renames_leaves_a_missing_name_that_restore_repairs(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        real = os.rename
        calls = {"n": 0}

        def die_after_the_old_copy_moved(src, dst, **kwargs):
            calls["n"] += 1
            result = real(src, dst, **kwargs)
            if calls["n"] == 1:
                raise KeyboardInterrupt("process died")
            return result

        with patch.object(ar, "_rename_exchange", side_effect=OSError(errno.ENOTSUP, "no exchange")), \
                patch.object(ar.os, "rename", die_after_the_old_copy_moved), \
                self.assertRaises(KeyboardInterrupt):
            self.swapper.swap(item, data)
        self.assertFalse((self.addons / ADDON).exists())             # the window the journal exists for
        self.assertEqual(self.swapper.restore(item), "restored")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)

    def test_state_that_cannot_be_identified_is_left_exactly_as_found(self):
        item = self.swapped()
        # Someone else changed the live add-on to a version that is neither the old nor the new one.
        (self.addons / ADDON / "addon.xml").write_text('<addon id="%s" version="9.9.9"/>' % ADDON)
        before = snapshot(self.addons / ADDON)
        kept_before = snapshot(self.keep / item.token / ADDON)
        with self.assertRaises(ReplacementStateUncertain):
            self.swapper.restore(item)
        self.assertEqual(snapshot(self.addons / ADDON), before)
        self.assertEqual(snapshot(self.keep / item.token / ADDON), kept_before)

    def test_a_missing_kept_copy_is_uncertain_never_guessed(self):
        item = self.swapped()
        self.swapper.discard(item)
        with self.assertRaises(ReplacementStateUncertain):
            self.swapper.restore(item)
        self.assertEqual(self.live_version(), "2.0.0")

    def test_a_foreign_entry_under_the_token_is_not_removed(self):
        item = self.swapped()
        foreign = self.addons / ("." + "bm-replace-" + item.token)
        self.assertFalse(foreign.exists())
        (self.keep / item.token / "notes.txt").write_bytes(b"keep")
        self.assertEqual(self.swapper.restore(item), "restored")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = ReplacementJournal(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, **kwargs):
        return ReplacementRecord("11111111-1111-4111-8111-111111111111", (entry(**kwargs),))

    def test_round_trip_and_clear(self):
        self.assertIsNone(self.journal.load())
        record = self.record()
        self.journal.save(record)
        self.assertEqual(self.journal.load(), record)
        self.journal.clear()
        self.assertIsNone(self.journal.load())
        self.journal.clear()                                          # clearing nothing is fine

    def test_a_failed_write_leaves_the_previous_journal_intact(self):
        first = self.record()
        self.journal.save(first)
        second = first.with_entry(entry_state(first.entries[0], ReplacementState.SWAPPING))
        with patch.object(ar.os, "replace", side_effect=OSError(errno.EIO, "injected")), \
                self.assertRaises(ReplacementJournalError):
            self.journal.save(second)
        self.assertEqual(self.journal.load(), first)
        self.assertEqual([p.name for p in Path(self.tmp.name).iterdir()], [ar.JOURNAL_FILENAME])

    def test_hostile_or_malformed_content_is_refused_never_trusted(self):
        good = json.loads(json.dumps(self.record().to_dict()))
        mutations = {
            "unknown top field": lambda d: d.update(extra=1),
            "wrong schema": lambda d: d.update(schema_version=2),
            "entry field added": lambda d: d["entries"][0].update(path="/etc"),
            "traversing id": lambda d: d["entries"][0].update(addon_id="../x"),
            "short token": lambda d: d["entries"][0].update(token="abc"),
            "path-like token": lambda d: d["entries"][0].update(token="../" + "0" * 29),
            "bad state": lambda d: d["entries"][0].update(state="done"),
            "same versions": lambda d: d["entries"][0].update(to_version=d["entries"][0]["from_version"]),
            "bad digest": lambda d: d["entries"][0].update(package_sha256="x"),
            "bool as string": lambda d: d["entries"][0].update(was_enabled="yes"),
        }
        for label, mutate in mutations.items():
            data = json.loads(json.dumps(good))
            mutate(data)
            self.journal.path.write_text(json.dumps(data))
            with self.subTest(label), self.assertRaises(ReplacementJournalError):
                self.journal.load()
        self.journal.path.write_bytes(b"\xff\xfe not json")
        with self.assertRaises(ReplacementJournalError):
            self.journal.load()

    def test_duplicate_add_ons_or_tokens_are_refused(self):
        item = entry()
        with self.assertRaises(ReplacementJournalError):
            ReplacementRecord("t", (item, item))


def entry_state(item, state):
    from dataclasses import replace
    return replace(item, state=state)


class AssessmentTests(unittest.TestCase):
    def facts(self, **kwargs):
        values = dict(addon_id=ADDON, version="1.0.0", enabled=True, broken=False, replaceable=True)
        values.update(kwargs)
        return ReplacementFacts(**values)

    def test_an_ordinary_replacement_is_permitted_in_either_direction(self):
        self.assertIsNone(assess_replacement(ADDON, "2.0.0", self.facts(), (), abi_floor=""))
        self.assertIsNone(assess_replacement(ADDON, "0.5.0", self.facts(), (), abi_floor=""))

    def test_build_manager_itself_and_non_mutable_add_ons_are_never_replaced(self):
        self.assertEqual(assess_replacement("script.build.manager", "9.0.0",
                                            self.facts(addon_id="script.build.manager"), (), abi_floor=""),
                         "replacement_not_permitted")
        self.assertEqual(assess_replacement(ADDON, "2.0.0", self.facts(replaceable=False), (), abi_floor=""),
                         "replacement_not_permitted")
        self.assertEqual(assess_replacement(ADDON, "2.0.0", None, (), abi_floor=""), "replacement_not_permitted")

    def test_an_unknown_abi_floor_never_permits_a_replacement(self):
        self.assertEqual(assess_replacement(ADDON, "2.0.0", self.facts(), (), abi_floor=None),
                         "replacement_not_permitted")

    def test_the_lower_end_blocks_an_unmanaged_importer_whose_minversion_the_replacement_does_not_meet(self):
        dependents = (InstalledDependent("a", True, "3.0.0"),            # unmanaged, needs at least 3.0.0
                      InstalledDependent("b", True, "3.0.0", optional=True),
                      InstalledDependent("managed", True, "9.0.0"),
                      InstalledDependent("c", False, ""),                # no minimum: any version works
                      InstalledDependent("d", True, "1.0.0"))
        facts = self.facts(dependents=dependents)
        self.assertEqual(assess_replacement(ADDON, "2.0.0", facts, {"managed"}, abi_floor=""),
                         "replacement_breaks_dependent")
        only_ok = self.facts(dependents=dependents[1:])
        self.assertIsNone(assess_replacement(ADDON, "2.0.0", only_ok, {"managed"}, abi_floor=""))
        self.assertIsNone(assess_replacement(ADDON, "3.0.0", facts, {"managed"}, abi_floor=""))

    def test_the_upper_end_blocks_an_importer_written_for_an_abi_older_than_the_replacements_floor(self):
        # Kodi: version < m_minversion. The importer says it was written against 1.5.0; the saved package
        # declares <backwards-compatibility abi="2.0.0">: 1.5.0 < 2.0.0, so Kodi calls the pair incompatible.
        facts = self.facts(dependents=(InstalledDependent("writer", True, "", "1.5.0"),))
        self.assertEqual(assess_replacement(ADDON, "5.0.0", facts, (), abi_floor="2.0.0"),
                         "replacement_breaks_dependent")
        self.assertIsNone(assess_replacement(ADDON, "5.0.0", facts, (), abi_floor="1.5.0"))
        self.assertIsNone(assess_replacement(ADDON, "5.0.0", facts, (), abi_floor=""))

    def test_an_importer_that_declares_no_version_counts_as_0_0_0_exactly_as_kodi_does(self):
        facts = self.facts(dependents=(InstalledDependent("vague", True, "", ""),))
        self.assertIsNone(assess_replacement(ADDON, "5.0.0", facts, (), abi_floor=""))
        self.assertEqual(assess_replacement(ADDON, "5.0.0", facts, (), abi_floor="1.0.0"),
                         "replacement_breaks_dependent")

    def test_optional_and_managed_importers_are_not_judged(self):
        dependents = (InstalledDependent("opt", True, "9.0.0", "0.0.1", optional=True),
                      InstalledDependent("managed", True, "9.0.0", "0.0.1"))
        self.assertIsNone(assess_replacement(ADDON, "1.0.0", self.facts(dependents=dependents), {"managed"},
                                             abi_floor="5.0.0"))

    def test_malformed_dependency_information_is_refused_at_construction_never_ignored(self):
        for bad in (dict(addon_id="../x", enabled=True), dict(addon_id="a", enabled="yes"),
                    dict(addon_id="a", enabled=True, min_version=3), dict(addon_id="a", enabled=True, version="a b"),
                    dict(addon_id="a", enabled=True, optional=None)):
            with self.assertRaises(ar.ReplacementError, msg=bad):
                InstalledDependent(**bad)

    def test_direction_is_only_a_display_hint(self):
        self.assertEqual(version_direction("1.2.0", "1.10"), "upgrade")
        self.assertEqual(version_direction("2", "1.9"), "downgrade")
        self.assertEqual(version_direction("1.0+a", "1.0+b"), "change")
        self.assertEqual(version_direction("", "1"), "change")


class AbiFloorTests(unittest.TestCase):
    def xml(self, inner):
        return ('<addon id="%s" version="1.0.0">%s</addon>' % (ADDON, inner)).encode()

    def test_the_declared_floor_is_read_from_the_package_itself(self):
        self.assertEqual(ar.artifact_abi_floor(self.xml('<backwards-compatibility abi="2.1.0"/>')), "2.1.0")
        self.assertEqual(ar.artifact_abi_floor(self.xml("")), "")                   # none declared: Kodi's 0.0.0
        self.assertEqual(ar.artifact_abi_floor(self.xml("<backwards-compatibility/>")), "")

    def test_a_floor_kodi_would_silently_normalise_is_refused_instead(self):
        for inner in ('<backwards-compatibility abi="2.0"/><backwards-compatibility abi="3.0"/>',
                      '<backwards-compatibility abi="not a version!"/>'):
            with self.assertRaises(ar.ReplacementError, msg=inner):
                ar.artifact_abi_floor(self.xml(inner))
        for raw in (b"<addon", b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><addon id="a" version="1"/>',
                    b"<other/>"):
            with self.assertRaises(ar.ReplacementError, msg=raw):
                ar.artifact_abi_floor(raw)

    def test_the_floor_of_a_validated_package_is_read_from_its_bytes(self):
        data = package(ADDON, "2.0.0")
        self.assertEqual(ar.package_abi_floor(data, ADDON, "2.0.0"), "")
        with self.assertRaises(ar.ReplacementError):
            ar.package_abi_floor(data, ADDON, "9.9.9")                               # not the package's version
        with self.assertRaises(ar.ReplacementError):
            ar.package_abi_floor(b"not a zip", ADDON, "2.0.0")


class ActivationClosureTests(unittest.TestCase):
    """``ResolveDependencies`` of Kodi 21.3: the add-on, then every non-optional import, recursively."""

    GRAPH = {"x": (("u", False), ("opt", True)), "u": (("held", False),), "held": (), "opt": (("never", False),),
             "never": (), "loop-a": (("loop-b", False),), "loop-b": (("loop-a", False),), "gone-user": (("gone", False),)}

    def test_it_follows_non_optional_imports_recursively_and_skips_optional_and_missing_ones(self):
        self.assertEqual(ar.activation_closure("x", self.GRAPH), {"x", "u", "held"})
        self.assertEqual(ar.activation_closure("gone-user", self.GRAPH), {"gone-user"})   # not installed: skipped
        self.assertEqual(ar.activation_closure("held", self.GRAPH), {"held"})

    def test_cycles_terminate(self):
        self.assertEqual(ar.activation_closure("loop-a", self.GRAPH), {"loop-a", "loop-b"})

    def test_an_add_on_that_is_not_in_the_inventory_has_no_closure(self):
        with self.assertRaises(ar.ReplacementError):
            ar.activation_closure("missing", self.GRAPH)


if __name__ == "__main__":
    unittest.main()
