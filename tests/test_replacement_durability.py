"""D-054 filesystem durability: ordering of synchronisation against the journal, and what every interruption and
every synchronisation failure leaves behind (real files; the synchronisation calls themselves are observed or failed).

Rule under test: the journal never gets ahead of the disk. Extracted files and directories are synchronised before the
exchange; the add-ons directory and the kept-copy directory after it and after each restore; only then may a caller
advance the journal. A failed synchronisation is an error, never ignored.
"""
import errno
import fcntl
import os
import stat
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from resources.lib import addon_replacement as ar
from resources.lib.addon_replacement import (
    AddonSwapper, ReplacementJournal, ReplacementJournalError, ReplacementRecord, ReplacementState,
)
from tests.test_addon_replacement import ADDON, FsCase, entry, package, snapshot


def path_of(fd):
    """The path an open descriptor refers to (macOS ``F_GETPATH``; ``/proc`` elsewhere), for readable event logs."""
    if sys.platform == "darwin":
        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024).split(b"\0", 1)[0])
    return os.readlink("/proc/self/fd/%d" % fd)


class Barriers:
    """Observe (and optionally fail or interrupt at) every synchronisation point of ``addon_replacement``."""

    def __init__(self, root, fail_at=None, error=None):
        self.root = os.path.realpath(root)
        self.events = []
        self.count = 0
        self.fail_at, self.error = fail_at, error

    def label(self, _function, fd):
        """What was synchronised, by what it is: a plain ``fsync`` is enough for a subdirectory, so the *kind* of
        event comes from the descriptor, not from which of the two functions was called."""
        kind = "dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
        return (kind, os.path.relpath(os.path.realpath(path_of(fd)), self.root))

    def __enter__(self):
        real_file, real_durable, real_exchange = ar._fsync_file, ar._fsync_durable, ar._rename_exchange

        def tick(kind, fd, real):
            self.events.append(self.label(kind, fd))
            self.count += 1
            if self.fail_at == self.count:
                raise self.error
            real(fd)

        self.patches = [
            patch.object(ar, "_fsync_file", lambda fd: tick("file", fd, real_file)),
            patch.object(ar, "_fsync_durable", lambda fd: tick("dir", fd, real_durable)),
            patch.object(ar, "_rename_exchange", lambda *a: (self.events.append(("exchange", "")),
                                                              real_exchange(*a))[1]),
        ]
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in self.patches:
            item.stop()
        return False


class OrderingTests(FsCase):
    def test_everything_extracted_is_durable_before_the_exchange_and_the_directories_after_it(self):
        data = package(ADDON, "2.0.0", extra={"resources/lib/new.py": b"new\n", "media/a.png": b"png"})
        item = entry(data=data)
        with Barriers(self.root) as barriers:
            self.swapper.swap(item, data)
        names = [e for e in barriers.events]
        exchange = names.index(("exchange", ""))
        before, after = names[:exchange], names[exchange + 1:]
        keep_prefix = os.path.join("userdata", "addon_data", "script.build.manager", "replaced", item.token)
        stage_prefix = os.path.join(keep_prefix, "stage")
        files = {os.path.relpath(p, stage_prefix) for kind, p in before
                 if kind == "file" and p.startswith(stage_prefix)}
        self.assertEqual(files, {"addon.xml", "default.py", "resources/lib/new.py", "media/a.png"})   # every file
        stage_dirs = [p for kind, p in before if kind == "dir" and p.startswith(stage_prefix)]
        self.assertIn(stage_prefix, stage_dirs)                                    # the stage directory itself
        self.assertIn(os.path.join(stage_prefix, "resources", "lib"), stage_dirs)  # and every subdirectory
        # Subdirectories are synchronised before the directory that contains them.
        self.assertLess(stage_dirs.index(os.path.join(stage_prefix, "resources", "lib")),
                        stage_dirs.index(os.path.join(stage_prefix, "resources")))
        self.assertLess(stage_dirs.index(os.path.join(stage_prefix, "resources")), stage_dirs.index(stage_prefix))
        self.assertIn(("dir", keep_prefix), before)                                # the stage's entry exists on disk
        # After the exchange: the add-ons directory and the kept-copy directory are made durable.
        self.assertIn(("dir", "addons"), after)
        self.assertIn(("dir", os.path.join("userdata", "addon_data", "script.build.manager", "replaced", item.token)),
                      after)
        # No synchronisation of the new copy's files happens after the exchange (they were all done before it).
        self.assertFalse([e for e in after if e[0] == "file"])

    def test_the_drive_cache_flush_is_taken_once_for_the_tree_not_for_every_subdirectory(self):
        data = package(ADDON, "2.0.0", extra={"a/b/c/d.txt": b"1", "a/b/e.txt": b"2", "f/g.txt": b"3"})
        item = entry(data=data)
        durable = []
        real = ar._fsync_durable
        with patch.object(ar, "_fsync_durable", lambda fd: (durable.append(os.path.basename(path_of(fd))),
                                                              real(fd))[1]):
            self.swapper.swap(item, data)
        self.assertEqual(durable.count("stage"), 1)                          # one full flush of the stage tree
        self.assertNotIn("c", durable)                                       # none for the subdirectories
        self.assertNotIn("b", durable)

    def test_restore_makes_the_directories_durable_before_it_returns(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        with Barriers(self.root) as barriers:
            self.assertEqual(self.swapper.restore(item), "restored")
        self.assertIn(("dir", "addons"), barriers.events)
        self.assertIn(("dir", os.path.join("userdata", "addon_data", "script.build.manager", "replaced", item.token)),
                      barriers.events)

    def test_discard_makes_the_removal_durable(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        with Barriers(self.root) as barriers:
            self.swapper.discard(item)
        self.assertIn(("dir", os.path.join("userdata", "addon_data", "script.build.manager", "replaced")),
                      barriers.events)


class FailedSynchronisationTests(FsCase):
    """Fail the Nth synchronisation of a swap, for every N: the add-on is always provably restorable."""

    def barrier_count(self, data, item):
        with Barriers(self.root) as barriers:
            self.swapper.swap(item, data)
        self.swapper.restore(item)
        return barriers.count

    def fresh(self):
        self.tearDown()
        self.setUp()

    def assertOriginalAfterRestore(self, item):
        self.assertEqual(self.swapper.restore(item) in ("unchanged", "restored"), True)
        self.assertEqual(snapshot(self.addons / ADDON), self.original)
        self.assertEqual(os.listdir(self.addons), [ADDON])                                   # nothing else, ever
        self.assertEqual(snapshot(self.profile / ADDON), self.user_data)

    def test_a_failure_at_any_synchronisation_point_is_an_error_and_recoverable(self):
        data = package(ADDON, "2.0.0", extra={"resources/lib/new.py": b"new\n", "media/a.png": b"png"})
        item = entry(data=data)
        total = self.barrier_count(data, item)
        self.assertGreaterEqual(total, 8)
        for failing in range(1, total + 1):
            self.fresh()
            item = entry(data=data)
            with self.subTest(failing_sync=failing):
                with Barriers(self.root, fail_at=failing, error=OSError(errno.EIO, "injected I/O error")):
                    with self.assertRaises(OSError):
                        self.swapper.swap(item, data)
                self.assertOriginalAfterRestore(item)

    def test_an_interruption_at_any_synchronisation_point_is_recoverable(self):
        data = package(ADDON, "2.0.0", extra={"resources/lib/new.py": b"new\n"})
        item = entry(data=data)
        total = self.barrier_count(data, item)
        for dying in range(1, total + 1):
            self.fresh()
            item = entry(data=data)
            with self.subTest(dies_at_sync=dying):
                with Barriers(self.root, fail_at=dying, error=KeyboardInterrupt("process died")):
                    with self.assertRaises(KeyboardInterrupt):
                        self.swapper.swap(item, data)
                self.assertOriginalAfterRestore(item)

    def test_an_interrupted_restore_is_completed_by_running_it_again(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        with Barriers(self.root) as probe:
            self.swapper.restore(item)
        total = probe.count
        self.assertGreaterEqual(total, 2)
        for dying in range(1, total + 1):
            self.fresh()
            item = entry(data=data)
            self.swapper.swap(item, data)
            with self.subTest(restore_dies_at_sync=dying):
                with Barriers(self.root, fail_at=dying, error=KeyboardInterrupt("process died")):
                    with self.assertRaises(KeyboardInterrupt):
                        self.swapper.restore(item)
                self.assertOriginalAfterRestore(item)

    def test_a_failed_restore_synchronisation_is_not_reported_as_restored(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        with Barriers(self.root, fail_at=1, error=OSError(errno.EIO, "injected")):
            with self.assertRaises(OSError):
                self.swapper.restore(item)

    def test_restore_retry_reestablishes_parent_sync_after_exchange(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        sync = ar._fsync_durable

        def fail_parent(fd):
            if os.path.samefile(path_of(fd), self.addons):
                raise OSError(errno.EIO, "parent sync")
            sync(fd)

        with patch.object(ar, "_fsync_durable", fail_parent):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, "parent sync"):
                    self.swapper.restore(item)
        self.assertEqual(self.swapper.restore(item), "unchanged")
        self.assertEqual(snapshot(self.addons / ADDON), self.original)


    def test_restore_retry_reestablishes_kept_directory_sync(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        real = ar._fsync_durable
        barriers = []

        def fail_once(fd):
            path = path_of(fd)
            barriers.append(path)
            if os.path.basename(path) == item.token:
                raise OSError(errno.EIO, "kept directory sync")
            real(fd)

        with patch.object(ar, "_fsync_durable", fail_once):
            with self.assertRaisesRegex(OSError, "kept directory sync"):
                self.swapper.restore(item)
        barriers.clear()

        def record(fd):
            barriers.append(path_of(fd))
            real(fd)

        with patch.object(ar, "_fsync_durable", record):
            self.assertEqual(self.swapper.restore(item), "unchanged")
        self.assertEqual([os.path.basename(path) for path in barriers],
                         [self.addons.name, item.token])
        self.assertEqual(snapshot(self.addons / ADDON), self.original)


    def test_a_half_built_stage_is_removed_by_restore_and_never_mistaken_for_the_old_copy(self):
        item = entry()
        stage = self.keep / item.token / "stage"
        stage.mkdir(parents=True)
        (stage / "partial.bin").write_bytes(b"half a file")                 # the process died mid-extraction
        self.assertEqual(self.swapper.restore(item), "unchanged")
        self.assertFalse(stage.exists())
        self.assertEqual(snapshot(self.addons / ADDON), self.original)

    def test_a_stage_with_a_truncated_addon_xml_is_junk_when_the_live_copy_is_the_old_one(self):
        """After a power loss the stage's ``addon.xml`` may be empty or cut off; the old copy is still live."""
        item = entry()
        stage = self.keep / item.token / "stage"
        stage.mkdir(parents=True)
        for content in (b"", b"<addon id=", b"\x00\x00\x00"):
            (stage / "addon.xml").write_bytes(content)
            (stage / "default.py").write_bytes(b"# half")
            with self.subTest(content=content):
                self.assertEqual(self.swapper.restore(item), "unchanged")
                self.assertFalse(stage.exists())
                self.assertEqual(snapshot(self.addons / ADDON), self.original)
                stage.mkdir()
        stage.rmdir()

    def test_an_unreadable_stage_is_left_alone_when_the_live_name_cannot_vouch_for_the_old_copy(self):
        item = entry()
        stage = self.keep / item.token / "stage"
        stage.mkdir(parents=True)
        (stage / "addon.xml").write_bytes(b"<addon id=")
        (self.addons / ADDON).rename(self.root / "moved-away")              # the live name is gone
        with self.assertRaises(ar.ReplacementStateUncertain):
            self.swapper.restore(item)
        self.assertTrue(stage.exists())                                      # never deleted on a guess

    def test_a_failed_discard_raises_so_the_caller_keeps_the_journal(self):
        data = package(ADDON, "2.0.0")
        item = entry(data=data)
        self.swapper.swap(item, data)
        with patch.object(AddonSwapper, "_remove", side_effect=OSError(errno.EBUSY, "busy")):
            with self.assertRaises(OSError):
                self.swapper.discard(item)
        self.assertTrue((self.keep / item.token).is_dir())                 # the evidence is still there


class JournalDurabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.journal = ReplacementJournal(self.root)
        self.first = ReplacementRecord("t", (entry(),))
        self.second = ReplacementRecord("t", (entry(state=ReplacementState.SWAPPING),))
        self.journal.save(self.first)

    def test_save_synchronises_the_file_then_its_directory_and_failure_of_either_is_an_error(self):
        order = []
        real = ar._fsync_durable
        with patch.object(ar, "_fsync_durable", lambda fd: (order.append(os.path.basename(path_of(fd))), real(fd))[1]):
            self.journal.save(self.second)
        self.assertTrue(order[0].startswith(".replacement."))               # the temporary file, before the rename
        self.assertEqual(order[1], os.path.basename(os.path.realpath(self.root)))   # then the directory
        for failing in (1, 2):
            counter = {"n": 0}

            def fail(fd, failing=failing, counter=counter):
                counter["n"] += 1
                if counter["n"] == failing:
                    raise OSError(errno.EIO, "injected")
                real(fd)

            with self.subTest(failing_sync=failing):
                with patch.object(ar, "_fsync_durable", fail):
                    with self.assertRaises(ReplacementJournalError):
                        self.journal.save(self.first if failing == 2 else self.second)

    def test_a_failed_file_synchronisation_leaves_the_previous_journal_valid_and_no_temporary_file(self):
        def fail(fd):
            raise OSError(errno.EIO, "injected")

        with patch.object(ar, "_fsync_durable", fail):
            with self.assertRaises(ReplacementJournalError):
                self.journal.save(self.second)
        self.assertEqual(self.journal.load(), self.first)
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(".replacement.")], [])

    def test_clear_reports_a_directory_that_could_not_be_synchronised(self):
        with patch.object(ar, "_fsync_durable", side_effect=OSError(errno.EIO, "injected")):
            with self.assertRaises(ReplacementJournalError):
                self.journal.clear()

    def test_an_unreadable_directory_is_an_error_not_a_silent_success(self):
        with patch.object(ar.os, "open", side_effect=OSError(errno.EACCES, "denied")):
            with self.assertRaises(ReplacementJournalError):
                self.journal._sync()

    @unittest.skipUnless(sys.platform == "darwin", "F_FULLFSYNC is a macOS call")
    def test_macos_asks_the_drive_to_flush_and_tolerates_a_filesystem_that_cannot(self):
        calls = []
        real = fcntl.fcntl

        def spy(fd, command, *args):
            if command == fcntl.F_FULLFSYNC:
                calls.append(command)
                if len(calls) == 2:
                    raise OSError(errno.ENOTSUP, "not supported here")
                return 0
            return real(fd, command, *args)

        fd = os.open(self.root, os.O_RDONLY)
        try:
            with patch.object(ar.fcntl, "fcntl", spy):
                ar._fsync_durable(fd)                          # honoured
                ar._fsync_durable(fd)                          # ENOTSUP: plain fsync stands
                self.assertEqual(len(calls), 2)
            with patch.object(ar.fcntl, "fcntl", side_effect=OSError(errno.EIO, "disk failure")):
                with self.assertRaises(OSError):
                    ar._fsync_durable(fd)                      # a real failure is never swallowed
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
