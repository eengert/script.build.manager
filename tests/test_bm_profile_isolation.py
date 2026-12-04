"""Synthetic-only macOS filesystem qualification for the isolation helper."""
import ctypes
import contextlib
import io
import sys
import json
import os
from pathlib import Path
import plistlib
import subprocess
import shutil
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from tools import bm_profile_isolation as p
from tools import bm_test_app as bm
from tests.test_bm_test_app import FilesystemTripwire


OP = 'a' * 32
PRIVATE = b'fabricated-private-value-never-report-671'


class Crash(Exception):
    pass


class Processes:
    running = False

    def list_all(self):
        return [bm.ProcessInfo(42, self.exe)] if self.running else []

    def command_line(self, pid):
        return (self.exe, '-p')


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.tripwire = FilesystemTripwire()
        self.tripwire.start()
        self.tmp = tempfile.TemporaryDirectory(prefix='bm-isolation-', dir='/private/tmp')
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.assertEqual, self.tripwire.touched, [])
        self.addCleanup(self.tripwire.stop)
        self.root = Path(self.tmp.name) / 'Fake Test.app'
        macos = self.root / 'Contents/MacOS'
        macos.mkdir(parents=True)
        (macos / 'Kodi').write_bytes(b'fake-executable')
        (macos / 'Kodi').chmod(0o755)
        (self.root / 'Contents/Info.plist').write_bytes(plistlib.dumps({
            'CFBundleIdentifier': 'org.xbmc.kodi', 'CFBundleExecutable': 'Kodi',
            'CFBundlePackageType': 'APPL'}))
        self.target = bm.TestAppTarget.for_tests(self.root)
        self.target.portable_data.mkdir(parents=True)
        self.fabricate(self.target.portable_data)
        self.process = Processes()
        self.process.exe = str(macos / 'Kodi')
        self.services = SimpleNamespace(target=self.target, process_lister=self.process)
        self.helper = p.Isolation(self.services, scratch=True)
        self.paths = self.helper.paths(OP)
        self.parent = self.target.portable_data.parent
        with p.directory(self.parent) as fd:
            self.before = p.snapshot(fd, self.paths['active'], self.helper.native)

    def fabricate(self, root):
        data = root / 'userdata/addon_data/script.build.manager'
        (data / 'private-overlays/nested').mkdir(parents=True)
        (data / 'private-overlays/nested/binary').write_bytes(PRIVATE + bytes(range(256)))
        # Retain the legacy nested binary fixture; cover the actual producer too.
        (data / 'private_overlays').mkdir()
        (data / 'private_overlays/fixture-overlay.json').write_bytes(PRIVATE + b'\x00\xff')
        (data / 'build-library').mkdir()
        for name in ('selection.json', 'registry.json', 'applied.json'):
            (data / 'build-library' / name).write_bytes(b'{"fabricated":true}')
        (root / 'addons').mkdir()
        database = root / 'userdata/Database'
        database.mkdir()
        conn = sqlite3.connect(str(database / 'fixture.db'))
        conn.execute('create table fixture(value blob)')
        conn.execute('insert into fixture values(?)', (PRIVATE,))
        conn.commit()
        conn.close()
        (database / 'fixture.db-wal').write_bytes(b'fabricated-wal\0' + PRIVATE)
        (database / 'fixture.db-shm').write_bytes(b'fabricated-shm\0' + PRIVATE)
        (data / 'private-overlays/nested/binary').chmod(0o640)
        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        result = lib.setxattr(os.fsencode(data), b'user.bm-fixture', PRIVATE, len(PRIVATE), 0, 0)
        self.assertEqual(result, 0)

    def run_phase(self, phase, **kwargs):
        return self.helper.run(phase, OP, confirm=phase, portable=True, **kwargs)

    def fresh(self):
        self.target.portable_data.mkdir()
        self.fabricate(self.target.portable_data)
        (self.target.portable_data / 'fresh').write_bytes(b'new qualification fixture')

    def test_round_trip(self):
        self.assertEqual(self.run_phase('preserve')['phase'], 'preserved')
        self.fresh()
        with p.directory(self.parent) as fd:
            fresh = p.snapshot(fd, self.paths['active'], self.helper.native)
        self.assertEqual(self.run_phase('park')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['active'], self.before, self.helper.native)
            p.verify(fd, self.paths['parked'], fresh, self.helper.native)
        self.assertEqual(p.identity(self.target.portable_data.stat()), self.before[p.digest(b'')]['id'])

    def test_preview_no_io_and_gate(self):
        with mock.patch.object(self.helper, 'safety', side_effect=AssertionError):
            self.assertEqual(self.helper.preview(OP)['state'].split(';')[0], 'unobserved')
        for confirm, portable in ((None, True), ('park', True), ('preserve', False)):
            with self.assertRaises(p.Refusal):
                self.helper.run('preserve', OP, confirm=confirm, portable=portable)
        self.assertTrue(self.target.portable_data.is_dir())

    def test_collision_and_repeat(self):
        dest = self.parent / self.paths['original']
        dest.mkdir()
        (dest / 'sentinel').write_bytes(PRIVATE)
        with self.assertRaises(p.Refusal):
            self.run_phase('preserve')
        self.assertEqual((dest / 'sentinel').read_bytes(), PRIVATE)
        dest.joinpath('sentinel').unlink()
        dest.rmdir()  # scratch fixture only
        self.run_phase('preserve')
        self.fresh()
        with self.assertRaises(p.Refusal):
            self.run_phase('preserve')
        self.run_phase('park')
        with self.assertRaises(p.Refusal):
            self.run_phase('park')
        self.run_phase('restore')
        with self.assertRaises(p.Refusal):
            self.run_phase('restore')

    def test_wrong_stale_identity(self):
        self.run_phase('preserve')
        self.fresh()
        original = self.parent / self.paths['original']
        original.rename(original.with_name('retained-original'))
        original.mkdir()
        with self.assertRaises(p.Refusal):
            self.run_phase('park')
        self.assertTrue((self.parent / 'retained-original').is_dir())

    def test_changed_bytes_report_opaque(self):
        self.run_phase('preserve')
        original = self.parent / self.paths['original']
        (original / 'userdata/addon_data/script.build.manager/private-overlays/nested/binary').write_bytes(PRIVATE)
        self.fresh()
        with self.assertRaises(p.Refusal) as error:
            self.run_phase('park')
        self.assertIn('integrity_difference', str(error.exception))
        self.assertNotIn(PRIVATE.decode(), str(error.exception))
        self.assertNotIn('private-overlays', str(error.exception))

    def test_symlink_ancestor(self):
        resources = self.parent.parent
        moved = resources.with_name('retained-resources')
        resources.rename(moved)
        resources.symlink_to(moved)
        with self.assertRaises((p.Refusal, bm.HelperError, OSError)):
            self.run_phase('preserve')
        self.assertTrue((moved / 'Kodi/portable_data').is_dir())

    def test_symlink_tree(self):
        (self.target.portable_data / 'link').symlink_to(self.tmp.name)
        with self.assertRaises(p.Refusal):
            self.run_phase('preserve')

    def test_boundaries(self):
        for op in ('../escape', 'A' * 32, '', '0' * 33):
            with self.assertRaises(p.Refusal):
                self.helper.preview(op)
        with self.assertRaises(p.Refusal):
            p.Isolation(self.services)
        services = SimpleNamespace(target=bm.TestAppTarget.for_tests(Path('/Applications/Fake.app')))
        with self.assertRaises(p.Refusal):
            p.Isolation(services, scratch=True)

    def test_running_refusal(self):
        self.process.running = True
        with self.assertRaises(bm.HelperError):
            self.run_phase('preserve')
        self.assertTrue(self.target.portable_data.exists())

    def test_cross_volume_refusal(self):
        real_exists = p.exists
        def changed(fd, name):
            st = real_exists(fd, name)
            if name == 'portable_data' and st is not None:
                return SimpleNamespace(st_mode=st.st_mode, st_dev=st.st_dev + 1)
            return st
        with mock.patch.object(p, 'exists', side_effect=changed):
            with self.assertRaisesRegex(p.Refusal, 'cross_volume'):
                self.run_phase('preserve')

    def test_hold_and_stage_refusal(self):
        for name in ('frozen_install_transaction.json', 'restart_transaction.json', 'activation_hold.json'):
            path = self.target.bm_data_dir / name
            path.write_bytes(PRIVATE)
            with self.assertRaisesRegex(p.Refusal, 'transaction_or_hold'):
                self.run_phase('preserve')
            path.unlink()
        self.target.stage_area.mkdir()
        with self.assertRaisesRegex(p.Refusal, 'stage_requires'):
            self.run_phase('preserve')

    def test_exclusive_rename_race(self):
        def collide(point):
            if point == 'before_rename_preserve':
                (self.parent / self.paths['original']).mkdir()
        self.helper.fault = collide
        with self.assertRaisesRegex(p.Refusal, 'exclusive_rename_failed'):
            self.run_phase('preserve')
        self.assertTrue(self.target.portable_data.exists())

    def test_durability_refusal_before_mutation(self):
        with mock.patch.object(self.helper.native, 'sync', side_effect=OSError):
            with self.assertRaises(OSError):
                self.run_phase('preserve')
        self.assertTrue(self.target.portable_data.exists())
        self.assertFalse((self.parent / self.paths['record']).exists())

    def test_corrupt_record(self):
        self.run_phase('preserve')
        self.fresh()
        record = self.parent / self.paths['record'] / '000.json'
        record.write_bytes(b'{broken')
        with self.assertRaises((ValueError, bm.HelperError)):
            self.run_phase('park')
        self.assertTrue(self.target.portable_data.exists())

    def test_metadata_acl_and_xattr_differences(self):
        path = self.target.bm_data_dir / 'private-overlays/nested/binary'
        subprocess.run(['/bin/chmod', '+a', 'everyone allow read', str(path)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with p.directory(self.parent) as fd:
            before = p.snapshot(fd, self.paths['active'], self.helper.native)
            self.assertTrue(any(row['attrs'][1] != 'absent' for row in before.values()))
        self.run_phase('preserve')
        self.fresh()
        path = self.parent / self.paths['original'] / path.relative_to(self.target.portable_data)
        path.chmod(0o600)
        with self.assertRaisesRegex(p.Refusal, 'mode'):
            self.run_phase('park')

    def test_acl_difference(self):
        path = self.target.bm_data_dir / 'private-overlays/nested/binary'
        subprocess.run(['/bin/chmod', '+a', 'everyone allow read', str(path)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.run_phase('preserve')
        self.fresh()
        path = self.parent / self.paths['original'] / path.relative_to(self.target.portable_data)
        subprocess.run(['/bin/chmod', '-N', str(path)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with self.assertRaisesRegex(p.Refusal, 'attrs'):
            self.run_phase('park')

    def test_xattr_failure_closed(self):
        with mock.patch.object(self.helper.native, 'attrs', side_effect=p.Refusal('xattrs_unavailable')):
            with self.assertRaisesRegex(p.Refusal, 'xattrs_unavailable'):
                self.run_phase('preserve')
        self.assertTrue(self.target.portable_data.exists())

    def test_partial_record_retained(self):
        real_write = os.write
        calls = []
        def partial(fd, data):
            if not calls:
                calls.append(True)
                return real_write(fd, data[:10])
            raise OSError('fabricated write failure')
        with mock.patch.object(os, 'write', side_effect=partial):
            with self.assertRaises(OSError):
                self.run_phase('preserve')
        record = self.parent / self.paths['record'] / '000.json'
        self.assertEqual(record.stat().st_size, 10)
        with self.assertRaises((ValueError, bm.HelperError)):
            self.run_phase('recover')
        self.assertTrue(self.target.portable_data.exists())

    def test_record_identity_binding(self):
        self.run_phase('preserve')
        self.fresh()
        record = self.parent / self.paths['record'] / '001.json'
        original = record.read_bytes()
        for field, value in (('operation', 'b' * 32), ('parent', [0, 0]),
                             ('previous', 'c' * 64), ('phase', 'restored'),
                             ('original', {PRIVATE.decode(): {}})):
            obj = json.loads(original)
            obj[field] = value
            record.write_bytes(p.encoded(obj))
            with self.assertRaises(p.Refusal) as error:
                self.run_phase('park')
            self.assertNotIn(PRIVATE.decode(), str(error.exception))
            self.assertTrue(self.target.portable_data.exists())
        record.write_bytes(original)

    def test_fresh_park_and_restore_collisions(self):
        self.run_phase('preserve')
        self.fresh()
        parked = self.parent / self.paths['parked']
        parked.mkdir()
        with self.assertRaisesRegex(p.Refusal, 'destination_collision'):
            self.run_phase('park')
        parked.rmdir()
        self.run_phase('park')
        self.target.portable_data.mkdir()
        (self.target.portable_data / 'sentinel').write_bytes(PRIVATE)
        with self.assertRaisesRegex(p.Refusal, 'destination_collision'):
            self.run_phase('restore')
        self.assertEqual((self.target.portable_data / 'sentinel').read_bytes(), PRIVATE)
        self.assertTrue(parked.exists())

    def test_ancestor_change_immediately_before_rename(self):
        def change(point):
            if point == 'before_rename_preserve':
                resources = self.parent.parent
                moved = resources.with_name('retained')
                resources.rename(moved)
                resources.symlink_to(moved)
        self.helper.fault = change
        with self.assertRaises((bm.HelperError, OSError, p.Refusal)):
            self.run_phase('preserve')
        self.assertTrue((self.parent.parent.with_name('retained') / 'Kodi/portable_data').exists())

    def test_ambiguous_recovery_retains_both(self):
        def crash(point):
            if point == 'after_record_prepared':
                raise Crash()
        self.helper.fault = crash
        with self.assertRaises(Crash):
            self.run_phase('preserve')
        (self.parent / self.paths['original']).mkdir()
        self.helper.fault = lambda point: None
        with self.assertRaisesRegex(p.Refusal, 'recovery_ambiguous'):
            self.run_phase('recover')
        self.assertTrue(self.target.portable_data.exists())
        self.assertTrue((self.parent / self.paths['original']).exists())

    def test_failure_transitions(self):
        # Every rename and durable record edge, using a new entirely synthetic
        # bundle per case. No cleanup is performed by the helper on exceptions.
        points = [('preserve', x) for x in ('before_journal_create', 'after_journal_create',
                                             'after_journal_sync')]
        for action, intent, final in (('preserve', 'prepared', 'preserved'),
                                      ('park', 'parking', 'parked'),
                                      ('restore', 'restoring', 'restored')):
            points += [(action, 'before_record_' + intent), (action, 'after_record_' + intent),
                       (action, 'after_write_' + intent), (action, 'after_file_sync_' + intent),
                       (action, 'before_rename_' + action), (action, 'after_rename_' + action),
                       (action, 'after_sync_' + action), (action, 'before_record_' + final),
                       (action, 'after_record_' + final),
                       (action, 'after_write_' + final), (action, 'after_file_sync_' + final)]
        for action, point in points:
            with self.subTest(action=action, point=point):
                # independent fixture lifecycle also enforces the tripwire
                case = IsolationTests('test_round_trip')
                case.setUp()
                try:
                    if action != 'preserve':
                        case.run_phase('preserve')
                        case.fresh()
                    fresh_evidence = None
                    if action != 'preserve':
                        with p.directory(case.parent) as fd:
                            fresh_evidence = p.snapshot(fd, case.paths['active'], case.helper.native)
                    if action == 'restore':
                        case.run_phase('park')
                    def fail(where):
                        if where == point:
                            raise Crash(point)
                    case.helper.fault = fail
                    with self.assertRaises(Crash):
                        case.run_phase(action)
                    case.helper.fault = lambda where: None
                    # Each original inode/byte tree remains at exactly one location.
                    locations = []
                    with p.directory(case.parent) as fd:
                        for name in (case.paths['active'], case.paths['original']):
                            st = p.exists(fd, name)
                            if st and p.identity(st) == case.before[p.digest(b'')]['id']:
                                p.verify(fd, name, case.before, case.helper.native)
                                locations.append(name)
                    self.assertEqual(len(locations), 1)
                    if fresh_evidence is not None:
                        with p.directory(case.parent) as fd:
                            name = (case.paths['parked'] if p.exists(fd, case.paths['parked']) else
                                    case.paths['active'])
                            p.verify(fd, name, fresh_evidence, case.helper.native)
                    # Explicit recovery either verifies intent without a rename,
                    # or refuses missing/terminal records while retaining all trees.
                    with mock.patch.object(case.helper.native, 'rename', side_effect=AssertionError):
                        record = case.parent / case.paths['record']
                        files = sorted(record.glob('*.json')) if record.exists() else []
                        if not files:
                            with self.assertRaises((p.Refusal, OSError)):
                                case.run_phase('recover')
                        else:
                            phase = json.loads(files[-1].read_bytes())['phase']
                            if phase in ('prepared', 'parking', 'restoring'):
                                result = case.run_phase('recover')
                                self.assertIn(result['phase'], ('cancelled', 'preserved', 'parked', 'restored'))
                            else:
                                with self.assertRaises(p.Refusal):
                                    case.run_phase('recover')
                finally:
                    case.doCleanups()


class CorrectionTests(unittest.TestCase):
    setUp = IsolationTests.setUp
    fabricate = IsolationTests.fabricate
    run_phase = IsolationTests.run_phase
    fresh = IsolationTests.fresh

    def torn(self, action, phase):
        original_save = self.helper.save
        def save(journal, rec, index):
            if rec['phase'] != phase:
                return original_save(journal, rec, index)
            self.torn_index = index
            self.torn_bytes = p.encoded(rec)[:len(p.encoded(rec)) // 2]
            self.torn_record = rec
            handle = os.open('%03d.json' % index, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                             dir_fd=journal)
            try:
                os.write(handle, self.torn_bytes)
                self.helper.native.sync(handle, regular=True)
            finally:
                os.close(handle)
            self.helper.native.sync(journal)
            raise Crash('fabricated torn journal')
        with mock.patch.object(self.helper, 'save', side_effect=save):
            with self.assertRaises(Crash):
                self.run_phase(action)
        self.repair = self.parent / self.paths['record'] / ('reconcile-%03d' % self.torn_index)

    def arrange_torn(self, action, phase):
        if action != 'preserve':
            self.run_phase('preserve')
            self.fresh()
        if action == 'restore':
            self.run_phase('park')
        self.torn(action, phase)

    def assert_reconciles(self, expected):
        with mock.patch.object(self.helper.native, 'rename_between', wraps=self.helper.native.rename_between) as moves:
            result = self.run_phase('reconcile')
        self.assertEqual(result['phase'], expected)
        for call in moves.call_args_list:
            self.assertFalse(call.args[1].startswith('portable_data'))
            self.assertFalse(call.args[3].startswith('portable_data'))
        self.assertEqual((self.repair / 'quarantine.bin').read_bytes(), self.torn_bytes)
        with p.directory(self.parent) as fd:
            original_name = self.paths['active'] if expected == 'restored' else self.paths['original']
            p.verify(fd, original_name, self.before, self.helper.native)
        return result

    def test_BF1_final_preserve(self):
        self.arrange_torn('preserve', 'preserved')
        self.assert_reconciles('preserved')
        self.fresh()
        self.run_phase('park')
        self.run_phase('restore')
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')

    def test_BF1_final_park(self):
        self.arrange_torn('park', 'parked')
        self.assert_reconciles('parked')
        self.run_phase('restore')

    def test_BF1_final_restore(self):
        self.arrange_torn('restore', 'restored')
        self.assert_reconciles('restored')
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')

    def test_BF1_intent_park(self):
        self.arrange_torn('park', 'parking')
        self.assert_reconciles('preserved')
        self.run_phase('park')
        self.run_phase('restore')

    def test_BF1_intent_restore(self):
        self.arrange_torn('restore', 'restoring')
        self.assert_reconciles('parked')
        self.run_phase('restore')

    def test_BF1_requires_own_confirmation(self):
        self.arrange_torn('preserve', 'preserved')
        for confirm, portable in (('recover', True), (None, True), ('reconcile', False)):
            with self.assertRaises(p.Refusal):
                self.helper.run('reconcile', OP, confirm=confirm, portable=portable)
        self.assertFalse(self.repair.exists())

    def test_BF1_first_record_manual_boundary(self):
        self.torn('preserve', 'prepared')
        with self.assertRaisesRegex(p.Refusal, 'no_trusted_prefix'):
            self.run_phase('reconcile')
        self.assertTrue(self.target.portable_data.exists())
        self.assertFalse(self.repair.exists())

    def test_BF1_bad_prefix_and_unexpected_artifacts(self):
        self.arrange_torn('park', 'parked')
        journal = self.parent / self.paths['record']
        prefix = journal / '000.json'
        original = prefix.read_bytes()
        for damaged in (b'{broken', p.encoded(dict(json.loads(original), operation='b' * 32)),
                        p.encoded(dict(json.loads(original), previous='0' * 64))):
            prefix.write_bytes(damaged)
            with self.assertRaises((p.Refusal, ValueError, bm.HelperError)):
                self.run_phase('reconcile')
            self.assertFalse(self.repair.exists())
        prefix.write_bytes(original)
        unexpected = journal / 'unclassified'
        unexpected.write_bytes(PRIVATE)
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')
        self.assertFalse(self.repair.exists())

    def test_BF1_nonprefix_and_valid_corruption_refused(self):
        self.arrange_torn('preserve', 'preserved')
        tail = self.parent / self.paths['record'] / ('%03d.json' % self.torn_index)
        for damaged in (b'{"unrelated":', b'{}'):
            tail.write_bytes(damaged)
            with self.assertRaises(p.Refusal):
                self.run_phase('reconcile')
            self.assertFalse(self.repair.exists())

    def test_BF1_ambiguous_topology_and_stale_identity(self):
        self.arrange_torn('preserve', 'preserved')
        self.target.portable_data.mkdir()
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')
        self.target.portable_data.rmdir()
        original = self.parent / self.paths['original']
        original.rename(self.parent / 'retained-original')
        original.mkdir()
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')
        self.assertFalse(self.repair.exists())

    def test_BF1_quarantine_collision_and_invalid_identity(self):
        self.arrange_torn('preserve', 'preserved')
        def collide(point):
            if point == 'before_quarantine':
                (self.repair / 'quarantine.bin').write_bytes(PRIVATE)
                (self.repair / 'quarantine.bin').chmod(0o600)
        self.helper.fault = collide
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')
        self.assertEqual((self.repair / 'quarantine.bin').read_bytes(), PRIVATE)
        self.helper.fault = lambda point: None
        with self.assertRaises(p.Refusal):
            self.run_phase('reconcile')
        self.assertTrue((self.parent / self.paths['record'] / '001.json').exists())

    def test_BF1_quarantine_altered_or_replaced_after_move(self):
        self.arrange_torn('preserve','preserved')
        def fail(point):
            if point=='after_quarantine':raise Crash(point)
        self.helper.fault=fail
        with self.assertRaises(Crash):self.run_phase('reconcile')
        self.helper.fault=lambda point:None
        quarantine=self.repair/'quarantine.bin'
        quarantine.rename(self.repair/'retained-quarantine')
        quarantine.write_bytes(self.torn_bytes);quarantine.chmod(0o600)
        # Refuse unexpected evidence AND a same-byte substitute inode.
        with self.assertRaises(p.Refusal):self.run_phase('reconcile')
        (self.repair/'retained-quarantine').rename(self.parent/'retained-quarantine')
        with self.assertRaisesRegex(p.Refusal,'quarantine_identity_invalid'):
            self.run_phase('reconcile')
        self.assertEqual((self.parent/'retained-quarantine').read_bytes(),self.torn_bytes)

    def test_BF1_multiple_torn_or_symlink_records(self):
        self.arrange_torn('park','parked')
        journal=self.parent/self.paths['record']
        earlier=journal/'001.json'
        old=earlier.read_bytes();earlier.write_bytes(old[:20])
        with self.assertRaises((p.Refusal,ValueError,bm.HelperError)):self.run_phase('reconcile')
        earlier.write_bytes(old)
        tail=journal/('%03d.json'%self.torn_index)
        tail.rename(self.parent/'retained-tail')
        tail.symlink_to(self.parent/'retained-tail')
        with self.assertRaises(OSError):self.run_phase('reconcile')
        self.assertFalse(self.repair.exists())

    def test_BF1_repair_journal_identity_and_fragments_refused(self):
        self.arrange_torn('preserve','preserved')
        def fail(point):
            if point=='after_quarantine':raise Crash(point)
        self.helper.fault=fail
        with self.assertRaises(Crash):self.run_phase('reconcile')
        self.helper.fault=lambda point:None
        plan_path=self.repair/'plan.json'
        raw=plan_path.read_bytes()
        for field in ('journal','repair','parent'):
            plan=json.loads(raw);plan[field]=[0,0];plan_path.write_bytes(p.encoded(plan))
            with self.assertRaises(p.Refusal):self.run_phase('reconcile')
        plan_path.write_bytes(raw)
        fake=self.repair/('fragment-plan.json-'+'0'*64+'-0')
        fake.write_bytes(PRIVATE);fake.chmod(0o600)
        with self.assertRaises(p.Refusal):self.run_phase('reconcile')

    def test_BF1_failure_boundaries(self):
        points = ['before_reconciliation_create', 'after_reconciliation_create',
                  'after_reconciliation_create_sync', 'before_quarantine', 'after_quarantine',
                  'after_quarantine_sync']
        for name in ('plan.json', '002.json', '003.json'):
            points += [edge + '_reconciliation_' + name for edge in
                       ('before_write', 'after_write', 'after_file_sync',
                        'before_publish', 'after_publish', 'after_sync')]
        for point in points:
            with self.subTest(point=point):
                case = CorrectionTests('test_BF1_intent_park');case.setUp()
                try:
                    case.arrange_torn('park', 'parking')  # intent index 2; replacement index 2 + 3
                    def fail(where):
                        if where == point:raise Crash(point)
                    case.helper.fault = fail
                    with self.assertRaises(Crash):case.run_phase('reconcile')
                    case.helper.fault = lambda where:None
                    # Atomic final publication may already have completed.
                    try:case.assert_reconciles('preserved')
                    except p.Refusal as e:
                        self.assertEqual(str(e), 'trailing_record_not_torn')
                        self.assertEqual((case.repair/'quarantine.bin').read_bytes(), case.torn_bytes)
                    case.run_phase('park');case.run_phase('restore')
                finally:case.doCleanups()

    def test_BF1_torn_reconciliation_stages_and_fragments(self):
        for target in ('plan.json', '001.json'):
            for fragment_point in ('before_fragment_', 'after_fragment_'):
                with self.subTest(target=target, fragment=fragment_point):
                    case=CorrectionTests('test_BF1_final_preserve');case.setUp()
                    try:
                        case.arrange_torn('preserve','preserved')
                        real_write=os.write
                        armed=[]
                        def arm(point):
                            if point == 'before_write_reconciliation_' + target:armed.append(True)
                        def partial(fd,data):
                            if armed:
                                if len(armed)==1:
                                    armed.append(True);return real_write(fd,data[:11])
                                raise OSError('fabricated torn staging write')
                            return real_write(fd,data)
                        case.helper.fault=arm
                        with mock.patch.object(os,'write',side_effect=partial):
                            with self.assertRaises(OSError):case.run_phase('reconcile')
                        def interrupt(point):
                            if point==fragment_point+target:raise Crash(point)
                        case.helper.fault=interrupt
                        with self.assertRaises(Crash):case.run_phase('reconcile')
                        case.helper.fault=lambda where:None
                        case.assert_reconciles('preserved')
                        fragments=list(case.repair.glob('fragment-*'))
                        self.assertEqual(len(fragments),1)
                        self.assertEqual(len(fragments[0].read_bytes()),11)
                    finally:case.doCleanups()

    def actual_locks(self):
        from resources.lib.transaction import TransactionStore
        from resources.lib.frozen_install import FrozenInstallStore
        from resources.lib.build_library import BuildLibrary
        from resources.lib.capture_lifecycle import CaptureStore
        return (TransactionStore(str(self.target.userdata_dir)).locked,
                FrozenInstallStore(self.target.bm_data_dir).locked,
                CaptureStore(self.target.bm_data_dir).locked,
                BuildLibrary(self.target.build_library_dir)._writer)

    def test_BF2_actual_inert_locks_round_trip(self):
        for producer in self.actual_locks():
            with producer():pass
        paths=[self.target.bm_data_dir / n for n in
               ('restart_transaction.lock','frozen_install_transaction.lock','create_capture_transaction.lock')]
        paths.append(self.target.build_library_dir/'library.lock')
        evidence=[(x.stat().st_ino,x.read_bytes()) for x in paths]
        self.run_phase('preserve');self.fresh();self.run_phase('park');self.run_phase('restore')
        self.assertEqual(evidence,[(x.stat().st_ino,x.read_bytes()) for x in paths])

    def test_BF2_BF3_actual_held_locks_refused(self):
        for producer in self.actual_locks():
            with producer():
                with self.assertRaises(BlockingIOError):self.run_phase('preserve')
        self.assertTrue(self.target.portable_data.exists())

    def test_BF2_invalid_lock_types_links_ownership_and_permissions(self):
        path=self.target.bm_data_dir/'restart_transaction.lock'
        path.symlink_to(self.tmp.name)
        with self.assertRaises(OSError):self.run_phase('preserve')
        path.unlink();path.mkdir()
        with self.assertRaises(p.Refusal):self.run_phase('preserve')
        path.rmdir();path.write_bytes(PRIVATE);path.chmod(0o666)
        with self.assertRaises(p.Refusal):self.run_phase('preserve')
        path.chmod(0o600)
        os.link(path, path.with_name('retained-hardlink'))
        with self.assertRaises(p.Refusal):self.run_phase('preserve')

    def test_BF2_lock_owner_permission_and_no_create_probe(self):
        path=self.target.bm_data_dir/'restart_transaction.lock'
        with p.directory(self.target.bm_data_dir) as fd:
            self.helper.probe_lock(fd,path.name)
        self.assertFalse(path.exists())
        from resources.lib.transaction import TransactionStore
        with TransactionStore(str(self.target.userdata_dir)).locked():pass
        with mock.patch.object(os,'getuid',return_value=os.getuid()+1):
            with self.assertRaises(p.Refusal):self.run_phase('preserve')
        real_open=os.open
        def denied(name,*args,**kwargs):
            if name==path.name:raise PermissionError('fabricated denied lock')
            return real_open(name,*args,**kwargs)
        with mock.patch.object(os,'open',side_effect=denied):
            with self.assertRaises(PermissionError):self.run_phase('preserve')
        self.assertTrue(path.exists())

    def test_BF3_actual_pending_and_acknowledged_publication_refused(self):
        from resources.lib.build_library import (BuildLibrary,AppliedPublication,
            AppliedBuildAssociation,_atomic)
        library=BuildLibrary(self.target.build_library_dir)
        for state in ('pending','acknowledged'):
            publication=AppliedPublication('12345678-1234-1234-1234-123456789abc',
                AppliedBuildAssociation('1'*64,'fixture-device','2'*64),None,state)
            with library._writer() as fd:
                _atomic(fd,'applied-publication.json',p.encoded(publication.to_dict()))
            with self.assertRaises(p.Refusal):self.run_phase('preserve')

    def test_BF3_nested_publication_and_transient_refusal(self):
        for root,name in ((self.target.build_library_dir,'applied-publication.json'),
                          (self.target.build_library_dir,'.stage-fixture'),
                          (self.target.bm_data_dir,'.frozen-install.fixture.tmp'),
                          (self.target.bm_data_dir,'create_capture_transaction.json'),
                          (self.target.bm_data_dir,'unknown.lock')):
            path=root/name;path.write_bytes(b'{"state":"completed"}')
            with self.assertRaises(p.Refusal):self.run_phase('preserve')
            path.unlink()

    def completed_resolution(self):
        from resources.lib.frozen_resolution import (FrozenInstallResolutionManifest,
            InstallResolutionRecord, InstallResolution, ResolutionState,
            _resolved_fingerprint_from_records)
        from resources.lib.frozen_install import FrozenInstallStore
        records=(InstallResolutionRecord('fixture.addon','1.0',InstallResolution.SKIPPED,
                                         ResolutionState.SKIPPED),)
        manifest=FrozenInstallResolutionManifest('fixture-build','1'*64,'2'*64,
            _resolved_fingerprint_from_records('1'*64,records),records)
        store=FrozenInstallStore(self.target.bm_data_dir)
        return store.save_resolution_manifest(manifest)

    def test_BF3_completed_resolution_and_saved_state_allowed(self):
        path=self.completed_resolution()
        evidence=path.read_bytes()
        self.run_phase('preserve');self.fresh();self.run_phase('park');self.run_phase('restore')
        self.assertEqual(path.read_bytes(),evidence)

    def test_BF3_unfinished_unknown_and_invalid_resolutions_refused(self):
        path=self.completed_resolution()
        directory=path.parent
        for name in ('.resolution.fixture.tmp','unclassified.json','unknown.lock','nested'):
            item=directory/name;item.write_bytes(PRIVATE)
            with self.assertRaises(p.Refusal):self.run_phase('preserve')
            item.unlink()
        raw=json.loads(path.read_bytes())
        raw['records'][0]['state']='selected'
        path.write_bytes(p.encoded(raw))
        with self.assertRaises(p.Refusal):self.run_phase('preserve')


class QuarantineTests(unittest.TestCase):
    """Dirty stopped disposable profile: retained byte-for-byte; original restored unchanged."""
    setUp = IsolationTests.setUp
    fabricate = IsolationTests.fabricate
    run_phase = IsolationTests.run_phase
    fresh = IsolationTests.fresh

    DIRTY = {'frozen_install_transaction.json': b'{"state":"awaiting_restart"}',
             'restart_transaction.json': b'{"state":"uncertain"}',
             'activation_hold.json': b'{"hold":"plugin.video.fabricated"}',
             'diagnostic.log': PRIVATE + b' fabricated log'}

    def dirty(self):
        self.fresh()
        data = self.target.bm_data_dir
        for name, body in self.DIRTY.items():
            (data / name).write_bytes(body)
        (data / 'build-library' / 'applied-publication.json').write_bytes(b'{"acknowledged":false}')

    def evidence_path(self):
        return self.parent / self.helper.paths(OP, True)['parked']

    def snap(self, name):
        with p.directory(self.parent) as fd:
            return p.snapshot(fd, name, self.helper.native)

    def verify_at(self, name, evidence):
        with p.directory(self.parent) as fd:
            p.verify(fd, name, evidence, self.helper.native)

    def test_clean_round_trip_and_ordinary_park_still_refuses_dirty(self):
        self.run_phase('preserve')
        self.dirty()
        with self.assertRaisesRegex(p.Refusal, 'transaction_or_hold'):
            self.run_phase('park')
        self.assertTrue((self.target.bm_data_dir / 'activation_hold.json').exists())

    def test_dirty_profile_is_retained_byte_for_byte_and_original_restored(self):
        self.run_phase('preserve')
        self.dirty()
        dirty = self.snap(self.paths['active'])
        result = self.run_phase('quarantine')
        self.assertEqual((result['phase'], result['quarantined'], result['disposable_state_resolved'],
                          result['qualification']), ('parked', True, False, 'NOT_ASSESSED'))
        evidence = self.evidence_path()
        self.assertEqual(evidence.name, 'portable_data.bm-evidence-' + OP)
        self.assertFalse((self.parent / self.paths['parked']).exists())      # never named "qualified"
        self.verify_at(evidence.name, dirty)
        for name, body in self.DIRTY.items():
            self.assertEqual((evidence / 'userdata/addon_data/script.build.manager' / name).read_bytes(), body)
        restored = self.run_phase('restore')
        self.assertEqual((restored['phase'], restored['quarantined']), ('restored', True))
        self.verify_at(self.paths['active'], self.before)
        self.assertEqual(p.identity(self.target.portable_data.stat()), self.before[p.digest(b'')]['id'])
        self.verify_at(evidence.name, dirty)                                  # still retained, unchanged
        self.assertFalse((self.target.bm_data_dir / 'activation_hold.json').exists())

    def test_refusals_leave_both_trees_untouched(self):
        self.run_phase('preserve')
        self.dirty()
        dirty = self.snap(self.paths['active'])
        self.evidence_path().mkdir()
        with self.assertRaisesRegex(p.Refusal, 'destination_collision'):
            self.run_phase('quarantine')
        self.evidence_path().rmdir()
        self.process.running = True
        with self.assertRaises(bm.HelperError):
            self.run_phase('quarantine')
        self.process.running = False
        self.verify_at(self.paths['active'], dirty)
        original = self.parent / self.paths['original']
        victim = next(f for f in original.rglob('*.json') if f.is_file())
        victim.write_bytes(victim.read_bytes() + b' ')
        with self.assertRaises((p.Refusal, bm.HelperError)):
            self.run_phase('quarantine')
        self.verify_at(self.paths['active'], dirty)
        self.assertFalse(self.evidence_path().exists())

    def test_missing_active_or_wrong_phase_refuses(self):
        with self.assertRaises(p.Refusal):
            self.run_phase('quarantine')                       # nothing preserved yet
        self.run_phase('preserve')
        with self.assertRaises((p.Refusal, OSError)):
            self.run_phase('quarantine')                       # no active profile to retain
        self.dirty()
        self.run_phase('quarantine')
        with self.assertRaises(p.Refusal):
            self.run_phase('quarantine')                       # already parked

    def test_original_is_never_relaxed(self):
        self.run_phase('preserve')
        self.dirty()
        self.run_phase('quarantine')
        original = self.parent / self.paths['original'] / 'userdata/addon_data/script.build.manager'
        (original / 'activation_hold.json').write_bytes(b'x')   # a dirty ORIGINAL is not accepted
        with self.assertRaises((p.Refusal, bm.HelperError)):
            self.run_phase('restore')
        self.assertFalse((self.target.portable_data).exists())

    def test_quarantine_record_cannot_be_downgraded_or_forged(self):
        self.run_phase('preserve')
        self.dirty()
        self.run_phase('quarantine')
        record = self.parent / self.paths['record']
        names = sorted(record.glob('*.json'))
        last = json.loads(names[-1].read_bytes())
        self.assertTrue(last['quarantine'])
        forged = dict(last); forged.pop('quarantine'); forged['paths'] = self.helper.paths(OP)
        forged['phase'] = 'restoring'; forged['previous'] = p.digest(p.encoded(last))
        forged_file = record / ('%03d.json' % len(names))
        forged_file.write_bytes(p.encoded(forged))
        os.chmod(forged_file, 0o600)
        with self.assertRaises(p.Refusal):
            self.run_phase('restore')
        self.assertTrue(self.evidence_path().is_dir())

    def test_failure_boundaries_retain_evidence_and_recover_without_rename(self):
        points = []
        for action, intent, final in (('quarantine', 'parking', 'parked'), ('restore', 'restoring', 'restored')):
            points += [(action, x + intent) for x in ('before_record_', 'after_write_', 'after_file_sync_',
                                                       'after_record_')]
            points += [(action, 'before_rename_' + ('park' if action == 'quarantine' else action)),
                       (action, 'after_rename_' + ('park' if action == 'quarantine' else action)),
                       (action, 'after_sync_' + ('park' if action == 'quarantine' else action)),
                       (action, 'before_record_' + final), (action, 'after_write_' + final),
                       (action, 'after_file_sync_' + final)]
        for action, point in points:
            with self.subTest(action=action, point=point):
                case = QuarantineTests('test_clean_round_trip_and_ordinary_park_still_refuses_dirty')
                case.setUp()
                try:
                    case.run_phase('preserve')
                    case.dirty()
                    dirty = case.snap(case.paths['active'])
                    if action == 'restore':
                        case.run_phase('quarantine')

                    def fail(where):
                        if where == point:
                            raise Crash(point)
                    case.helper.fault = fail
                    with self.assertRaises(Crash):
                        case.run_phase(action)
                    case.helper.fault = lambda where: None
                    # exactly one location each for the dirty tree and the original, all verified
                    with p.directory(case.parent) as fd:
                        where_dirty = [n for n in ('portable_data', case.evidence_path().name)
                                       if p.exists(fd, n) and p.identity(p.exists(fd, n)) == dirty[p.digest(b'')]['id']]
                        self.assertEqual(len(where_dirty), 1)
                        p.verify(fd, where_dirty[0], dirty, case.helper.native)
                        where_orig = [n for n in ('portable_data', case.paths['original'])
                                      if p.exists(fd, n) and p.identity(p.exists(fd, n)) == case.before[p.digest(b'')]['id']]
                        self.assertEqual(len(where_orig), 1)
                        p.verify(fd, where_orig[0], case.before, case.helper.native)
                    with mock.patch.object(case.helper.native, 'rename', side_effect=AssertionError):
                        files = sorted((case.parent / case.paths['record']).glob('*.json'))
                        phase = json.loads(files[-1].read_bytes())['phase']
                        if phase in ('prepared', 'parking', 'restoring'):
                            self.assertIn(case.run_phase('recover')['phase'], ('preserved', 'parked', 'restored'))
                        else:
                            with self.assertRaises(p.Refusal):
                                case.run_phase('recover')
                    for name in case.DIRTY:                       # nothing resolved or deleted
                        found = list(case.parent.glob('portable_data*/userdata/addon_data/script.build.manager/' + name))
                        self.assertEqual(len(found), 1)
                finally:
                    case.doCleanups()

    def test_interrupted_quarantine_reverts_to_preserved_and_may_not_be_downgraded_to_park(self):
        self.run_phase('preserve')
        self.dirty()
        self.helper.fault = lambda w: (_ for _ in ()).throw(Crash(w)) if w == 'before_rename_park' else None
        with self.assertRaises(Crash):
            self.run_phase('quarantine')
        self.helper.fault = lambda w: None
        self.assertEqual(self.run_phase('recover')['phase'], 'preserved')
        with self.assertRaises(p.Refusal):
            self.run_phase('park')
        self.assertTrue((self.target.bm_data_dir / 'activation_hold.json').exists())
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')

    def test_torn_final_quarantine_record_reconciles_without_moving_profiles(self):
        self.run_phase('preserve')
        self.dirty()
        dirty = self.snap(self.paths['active'])
        saved = self.helper.save

        def torn(journal, rec, index):
            if rec['phase'] != 'parked':
                return saved(journal, rec, index)
            raw = p.encoded(rec)[:len(p.encoded(rec)) // 2]
            fd = os.open('%03d.json' % index, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=journal)
            try:
                os.write(fd, raw)
                self.helper.native.sync(fd, regular=True)
            finally:
                os.close(fd)
            self.helper.native.sync(journal)
            raise Crash('torn')
        with mock.patch.object(self.helper, 'save', side_effect=torn):
            with self.assertRaises(Crash):
                self.run_phase('quarantine')
        self.assertEqual(self.run_phase('reconcile')['phase'], 'parked')
        self.verify_at(self.evidence_path().name, dirty)
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.verify_at(self.paths['active'], self.before)


class QuarantineReconcileTests(unittest.TestCase):
    """Correction round: torn quarantine intent, and role-based (identity) guard selection."""
    setUp = IsolationTests.setUp
    fabricate = IsolationTests.fabricate
    run_phase = IsolationTests.run_phase
    fresh = IsolationTests.fresh
    DIRTY = QuarantineTests.DIRTY
    dirty = QuarantineTests.dirty
    snap = QuarantineTests.snap
    verify_at = QuarantineTests.verify_at
    evidence_path = QuarantineTests.evidence_path

    def torn_run(self, action, phase, cut):
        """Run ``action`` but leave its ``phase`` record torn at ``cut`` (int, or marker bytes + extra)."""
        saved = self.helper.save

        def torn(journal, rec, index):
            if rec['phase'] != phase:
                return saved(journal, rec, index)
            raw = p.encoded(rec)
            n = cut if isinstance(cut, int) else raw.index(cut[0]) + cut[1]
            self.torn_bytes = raw[:n]
            self.torn_index = index
            fd = os.open('%03d.json' % index, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=journal)
            try:
                os.write(fd, self.torn_bytes)
                self.helper.native.sync(fd, regular=True)
            finally:
                os.close(fd)
            self.helper.native.sync(journal)
            raise Crash('torn')
        with mock.patch.object(self.helper, 'save', side_effect=torn):
            with self.assertRaises(Crash):
                self.run_phase(action)

    def trees(self):
        names = [n.name for n in self.parent.glob('portable_data*') if n.is_dir()]
        with p.directory(self.parent) as fd:
            return {n: p.snapshot(fd, n, self.helper.native) for n in names}

    def assert_refused_untouched(self, action, code=None):
        before = self.trees()
        with mock.patch.object(self.helper.native, 'rename', side_effect=AssertionError('profile moved')):
            with self.assertRaises((p.Refusal, bm.HelperError, ValueError, OSError)) as ctx:
                self.run_phase(action)
        if code:
            self.assertRegex(str(ctx.exception), code)
        self.assertEqual(self.trees(), before)

    def arrange_torn_intent(self, cut=64):
        self.run_phase('preserve')
        self.dirty()
        self.dirty_ev = self.snap(self.paths['active'])
        self.torn_run('quarantine', 'parking', cut)

    # ---- blocker 1 --------------------------------------------------------------------------
    def test_torn_quarantine_intent_64_bytes_reconciles_only_with_explicit_selection(self):
        self.arrange_torn_intent(64)
        self.assertEqual(len(self.torn_bytes), 64)
        self.assert_refused_untouched('reconcile')                    # unselected: dirty tree refused
        self.assert_refused_untouched('recover')
        moves = []
        real = self.helper.native.rename_between
        with mock.patch.object(self.helper.native, 'rename', side_effect=AssertionError('profile moved')), \
                mock.patch.object(self.helper.native, 'rename_between',
                                  side_effect=lambda *a: (moves.append(a[1:4:2]), real(*a))[1]):
            result = self.run_phase('reconcile-quarantine')
        self.assertEqual(result['phase'], 'preserved')
        self.assertTrue(result['quarantined'])
        for src, dst in moves:                                         # only journal/reconcile files moved
            self.assertFalse(src.startswith('portable_data') or dst.startswith('portable_data'))
        self.verify_at(self.paths['active'], self.dirty_ev)            # nothing moved
        self.verify_at(self.paths['original'], self.before)
        fragment = next((self.parent / self.paths['record']).glob('reconcile-*')) / 'quarantine.bin'
        self.assertEqual(fragment.read_bytes(), self.torn_bytes)       # fragment retained
        with self.assertRaises(p.Refusal):
            self.run_phase('park')                                     # not downgradable
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')   # separate confirmed retry
        self.verify_at(self.evidence_path().name, self.dirty_ev)
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.verify_at(self.paths['active'], self.before)

    def test_fragment_matching_only_the_other_intent_refuses(self):
        # quarantine-only fragment (cut inside the evidence path) vs the ordinary action
        self.arrange_torn_intent((b'bm-evidence', 12))
        self.assert_refused_untouched('reconcile')
        result = self.run_phase('reconcile-quarantine')
        self.assertEqual(result['phase'], 'preserved')

    def test_ordinary_park_fragment_is_never_reinterpreted_as_quarantine(self):
        self.run_phase('preserve')
        self.fresh()                                                   # clean disposable
        self.torn_run('park', 'parking', (b'bm-qualified', 12))
        self.assert_refused_untouched('reconcile-quarantine')
        self.assertEqual(self.run_phase('reconcile')['phase'], 'preserved')
        self.assertNotIn('quarantine', json.loads(sorted((self.parent / self.paths['record']).glob('*.json'))[-1]
                                                  .read_bytes()))

    def test_malformed_mismatched_or_ambiguous_topology_refuses(self):
        self.arrange_torn_intent(64)
        record = self.parent / self.paths['record'] / ('%03d.json' % self.torn_index)
        record.write_bytes(b'{"bundle":"zzzz')                         # not a prefix of any proposed intent
        self.assert_refused_untouched('reconcile-quarantine')
        record.write_bytes(self.torn_bytes)
        (self.parent / self.helper.paths(OP, True)['parked']).mkdir()  # destination appeared
        self.assert_refused_untouched('reconcile-quarantine', 'destination_collision')
        (self.parent / self.helper.paths(OP, True)['parked']).rmdir()
        (self.parent / self.paths['parked']).mkdir()
        self.assert_refused_untouched('reconcile-quarantine')
        (self.parent / self.paths['parked']).rmdir()
        victim = next(f for f in (self.parent / self.paths['original']).rglob('*.json') if f.is_file())
        victim.write_bytes(victim.read_bytes() + b' ')                 # original evidence changed
        self.assert_refused_untouched('reconcile-quarantine')

    def test_selection_is_refused_for_non_preserved_or_already_flagged_records(self):
        self.run_phase('preserve')
        self.dirty()
        self.run_phase('quarantine')
        self.assert_refused_untouched('reconcile-quarantine')          # latest record is not a torn preserved

    # ---- identity binding of the relaxed tree (final correction) ------------------------------
    def replace_active(self):
        import shutil
        shutil.rmtree(self.target.portable_data)          # scratch fixture only
        self.dirty()                                      # a different dirty disposable tree

    def test_replacing_the_tree_right_after_the_final_reconciliation_snapshot_stops(self):
        self.arrange_torn_intent(64)
        real, calls = p.snapshot, []

        def swapping(parent, name, native, **kw):
            result = real(parent, name, native, **kw)
            if name == 'portable_data':
                calls.append(1)
                if len(calls) == 4:                       # the last derivation of this reconcile
                    self.replace_active()
            return result
        before = self.snap(self.paths['original'])
        with mock.patch.object(p, 'snapshot', swapping):
            with self.assertRaises((p.Refusal, bm.HelperError, OSError)):
                self.run_phase('reconcile-quarantine')    # baseline reported "preserved"
        self.assertEqual(len(calls), 4)
        self.assertEqual(self.snap(self.paths['original']), before)
        self.verify_at(self.paths['original'], self.before)

    def retry_ready(self):
        self.arrange_torn_intent(64)
        self.assertEqual(self.run_phase('reconcile-quarantine')['phase'], 'preserved')
        self.records_before = sorted((self.parent / self.paths['record']).glob('*.json'))

    def assert_retry_refused_before_any_write(self):
        trees = self.trees()
        with mock.patch.object(self.helper.native, 'rename', side_effect=AssertionError('profile moved')):
            with self.assertRaises((p.Refusal, bm.HelperError)):
                self.run_phase('quarantine')
        self.assertEqual(sorted((self.parent / self.paths['record']).glob('*.json')), self.records_before)
        self.assertEqual(self.trees(), trees)
        self.verify_at(self.paths['original'], self.before)
        self.assertFalse(self.evidence_path().exists())

    def test_retry_with_replaced_active_tree_refuses_before_intent_or_rename(self):
        self.retry_ready()
        self.replace_active()
        self.assert_retry_refused_before_any_write()

    def test_retry_with_changed_bytes_and_same_directory_inode_refuses(self):
        self.retry_ready()
        inode = self.target.portable_data.stat().st_ino
        hold = self.target.bm_data_dir / 'activation_hold.json'
        hold.write_bytes(b'{"hold":"changed"}')
        self.assertEqual(self.target.portable_data.stat().st_ino, inode)
        self.assert_retry_refused_before_any_write()

    def test_retry_after_substituted_original_identity_refuses(self):
        self.retry_ready()
        import shutil
        orig = self.parent / self.paths['original']
        shutil.copytree(orig, self.parent / 'copy-of-original', symlinks=True)
        shutil.rmtree(orig)
        (self.parent / 'copy-of-original').rename(orig)  # same content, different identity
        trees = self.trees()
        with self.assertRaises((p.Refusal, bm.HelperError)):
            self.run_phase('quarantine')
        self.assertEqual(self.trees(), trees)

    def test_unchanged_disposable_profile_completes_the_whole_chain(self):
        self.retry_ready()
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')
        self.verify_at(self.evidence_path().name, self.dirty_ev)
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.verify_at(self.paths['active'], self.before)

    # ---- blocker 2 --------------------------------------------------------------------------
    def original_lock(self):
        lock = self.target.bm_data_dir / 'restart_transaction.lock'
        lock.write_bytes(b'')
        lock.chmod(0o600)

    def hold(self, path):
        import fcntl
        fd = os.open(str(path), os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)

    def test_torn_restore_completion_with_held_original_lock_refuses(self):
        self.original_lock()
        self.run_phase('preserve')
        self.dirty()
        self.run_phase('quarantine')
        self.torn_run('restore', 'restored', 40)
        self.assertTrue((self.parent / self.paths['active']).is_dir())     # ORIGINAL now at the active path
        self.hold(self.target.bm_data_dir / 'restart_transaction.lock')
        self.assert_refused_untouched('reconcile', 'lock|transaction|temporarily')
        self.assertFalse(list((self.parent / self.paths['record']).glob('reconcile-*/plan.json')))

    def test_strict_original_checks_at_preserved_and_active_paths(self):
        self.original_lock()
        self.run_phase('preserve')
        self.dirty()
        self.torn_run('quarantine', 'parking', 64)
        # original at its PRESERVED path with a held lock: reconcile-quarantine must refuse
        self.hold(self.parent / self.paths['original'] / 'userdata/addon_data/script.build.manager/'
                  / 'restart_transaction.lock')
        self.assert_refused_untouched('reconcile-quarantine', 'lock|transaction|temporarily')

    def test_relaxation_follows_verified_identity_not_pathname(self):
        self.run_phase('preserve')
        self.dirty()
        self.run_phase('quarantine')
        self.torn_run('restore', 'restoring', 64)
        # an unknown dirty tree appears at the active path: ambiguous, refuse, retain everything
        self.fresh()
        (self.target.bm_data_dir / 'activation_hold.json').write_bytes(b'unknown')
        self.assert_refused_untouched('reconcile')
        self.assert_refused_untouched('recover')
        # the verified disposable evidence is still relaxed: a clean active absent -> reconciles
        import shutil
        shutil.rmtree(self.target.portable_data)                       # scratch fixture only
        self.assertEqual(self.run_phase('reconcile')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.verify_at(self.paths['active'], self.before)


def install_completed_publication(case, data_dir):
    """Generate a REAL completed+acknowledged publication with the production library, then place it in
    ``data_dir`` (a fabricated profile's script.build.manager directory)."""
    from tests import test_build_library as tbl
    helper = tbl.LibraryTests('test_applied_durable_distinct_selection_and_bridges')
    helper.setUp()
    case.addCleanup(helper.doCleanups)
    entry = helper.register()
    helper.library.select(entry.entry_id, 'desk')
    helper.record_applied(entry)
    source = helper.base / 'bm'
    data_dir = Path(data_dir)
    shutil.rmtree(data_dir / 'build-library', ignore_errors=True)       # scratch fixture only
    shutil.copytree(source / 'build-library', data_dir / 'build-library')
    shutil.copytree(source / 'install_resolutions', data_dir / 'install_resolutions')
    return helper


class PublicationGateTests(unittest.TestCase):
    """The ONLY relaxation: a genuinely completed, acknowledged publication in the ORIGINAL profile."""
    setUp = IsolationTests.setUp
    fabricate = IsolationTests.fabricate
    run_phase = IsolationTests.run_phase
    fresh = IsolationTests.fresh

    def lib(self, root=None):
        return (root or self.target.portable_data) / 'userdata/addon_data/script.build.manager/build-library'

    def completed(self):
        install_completed_publication(self, self.target.bm_data_dir)
        with p.directory(self.parent) as fd:
            self.before = p.snapshot(fd, self.paths['active'], self.helper.native)   # evidence incl. new state
        self.pub_bytes = (self.lib() / 'applied-publication.json').read_bytes()

    def assert_refused_in_place(self, code='publication|transaction'):
        with self.assertRaisesRegex((p.Refusal, bm.HelperError), code):
            self.run_phase('preserve')
        self.assertTrue(self.target.portable_data.is_dir())
        self.assertEqual(list(self.parent.glob('.bm-profile-isolation-*')), [])
        self.assertEqual(list(self.parent.glob('portable_data.bm-original-*')), [])

    def test_completed_materialized_acknowledged_publication_permits_preserve(self):
        self.completed()
        self.assertEqual(self.run_phase('preserve')['phase'], 'preserved')
        kept = self.parent / self.paths['original']
        self.assertEqual((self.lib(kept)).joinpath('applied-publication.json').read_bytes(), self.pub_bytes)

    def test_publication_bytes_and_identity_survive_preserve_park_restore(self):
        self.completed()
        self.run_phase('preserve')
        self.fresh()
        self.run_phase('park')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.assertEqual(self.lib().joinpath('applied-publication.json').read_bytes(), self.pub_bytes)
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['active'], self.before, self.helper.native)
        self.assertEqual(p.identity(self.target.portable_data.stat()), self.before[p.digest(b'')]['id'])

    def test_dirty_disposable_quarantine_then_restore_of_a_publication_bearing_original(self):
        self.completed()
        self.run_phase('preserve')
        self.fresh()
        (self.target.bm_data_dir / 'activation_hold.json').write_bytes(b'{}')
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.assertEqual(self.lib().joinpath('applied-publication.json').read_bytes(), self.pub_bytes)
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['active'], self.before, self.helper.native)

    def edit_publication(self, **changes):
        path = self.lib() / 'applied-publication.json'
        value = json.loads(path.read_bytes())
        value.update(changes)
        path.write_text(json.dumps(value))

    def test_pending_publication_refuses(self):
        self.completed()
        self.edit_publication(state='pending')
        self.assert_refused_in_place('publication_not_completed')

    def test_acknowledged_but_unmaterialized_publication_refuses(self):
        self.completed()
        (self.lib() / 'applied.json').unlink()                  # ACK visible, candidate not materialized
        self.assert_refused_in_place('publication_not_completed')

    def test_contradictory_applied_state_refuses(self):
        self.completed()
        other = json.loads((self.lib() / 'applied.json').read_bytes())
        other['entry_id'] = 'f' * 64
        (self.lib() / 'applied.json').write_text(json.dumps(other))
        self.assert_refused_in_place('publication_unverifiable|publication_not_completed')

    def test_malformed_publication_refuses(self):
        for body in (b'{"garbage":', b'[]', b'{"schema_version":2}'):
            with self.subTest(body=body):
                self.completed() if not (self.lib() / 'applied-publication.json').exists() else None
                (self.lib() / 'applied-publication.json').write_bytes(body)
                self.assert_refused_in_place('publication_unverifiable|publication_not_completed')

    def test_missing_or_invalid_resolution_evidence_refuses(self):
        self.completed()
        resolutions = self.target.bm_data_dir / 'install_resolutions'
        record = next(resolutions.glob('*.json'))
        original = record.read_bytes()
        record.write_bytes(b'{"tampered":true}')
        self.assert_refused_in_place('publication_unverifiable|publication_not_completed')
        record.unlink()
        self.assert_refused_in_place('publication_unverifiable|publication_not_completed')
        record.write_bytes(original)

    def test_other_guards_stay_strict_with_a_completed_publication_present(self):
        self.completed()
        for name in ('restart_transaction.json', 'activation_hold.json'):
            with self.subTest(name):
                (self.target.bm_data_dir / name).write_bytes(b'{}')
                self.assert_refused_in_place('transaction_or_hold')
                (self.target.bm_data_dir / name).unlink()

    # ---- authority binding: a substituted library must never supply the completion evidence ------
    def substitute_library(self):
        """Replace the guarded library with a different one holding a valid completed ACK; the outer
        portable profile directory keeps its identity."""
        data = self.target.bm_data_dir
        if not hasattr(self, 'spare'):
            self.spare = Path(self.tmp.name) / 'spare'
            (self.spare / 'data').mkdir(parents=True)
            install_completed_publication(self, self.spare / 'data')
        shutil.move(str(data / 'build-library'), str(Path(self.tmp.name) / ('swapped-away-%d' % len(os.listdir(self.tmp.name)))))
        shutil.copytree(self.spare / 'data' / 'build-library', data / 'build-library')

    def test_substituted_library_at_initial_admission_is_refused_before_a_journal_exists(self):
        self.completed()
        self.edit_publication(state='pending')                  # the ACTUAL guarded library is pending
        outer = p.identity(self.target.portable_data.stat())
        real = self.helper.completed_publication
        swapped = []

        def swap_then_verify(*args):
            if not swapped:
                swapped.append(True)
                self.substitute_library()                       # path now holds a completed library
            return real(*args)
        with mock.patch.object(self.helper, 'completed_publication', swap_then_verify):
            self.assert_refused_in_place('publication_not_completed|publication_identity')
        self.assertTrue(swapped)
        self.assertEqual(p.identity(self.target.portable_data.stat()), outer)

    def test_substituted_library_before_the_pre_rename_guard_is_refused_before_movement(self):
        self.completed()
        outer = p.identity(self.target.portable_data.stat())
        real, calls = self.helper.clear_transactions, []

        def guard(fd, name, relaxed=False, original=False):
            if original:
                calls.append(1)
                if len(calls) == 2:                             # rename()'s own guard
                    self.substitute_library()
            return real(fd, name, relaxed, original)
        with mock.patch.object(self.helper, 'clear_transactions', guard):
            with self.assertRaises((p.Refusal, bm.HelperError)) as ctx:
                self.run_phase('preserve')
        self.assertEqual(len(calls), 2)
        self.assertTrue(self.target.portable_data.is_dir())      # nothing moved
        self.assertEqual(list(self.parent.glob('portable_data.bm-original-*')), [])
        self.assertIn('publication_identity_changed', str(ctx.exception))
        self.assertEqual(p.identity(self.target.portable_data.stat()), outer)
        phases = [json.loads(f.read_bytes())['phase'] for f in sorted((self.parent / self.paths['record']).glob('*.json'))]
        self.assertEqual(phases, ['prepared'])                   # no preserved/restored success recorded

    def test_substituted_original_library_at_restore_is_refused_before_movement(self):
        self.completed()
        self.run_phase('preserve')
        self.fresh()
        self.run_phase('park')
        real, calls = self.helper.clear_transactions, []

        def guard(fd, name, relaxed=False, original=False):
            if original:
                calls.append(1)
                with_original = self.parent / self.paths['original']
                shutil.rmtree(with_original / 'userdata/addon_data/script.build.manager/build-library')
                shutil.copytree(self.spare / 'data' / 'build-library',
                                with_original / 'userdata/addon_data/script.build.manager/build-library')
            return real(fd, name, relaxed, original)
        self.spare = Path(self.tmp.name) / 'spare'
        (self.spare / 'data').mkdir(parents=True)
        install_completed_publication(self, self.spare / 'data')
        with mock.patch.object(self.helper, 'clear_transactions', guard):
            with self.assertRaises((p.Refusal, bm.HelperError)):
                self.run_phase('restore')                       # integrity/identity mismatch before rename
        self.assertFalse(self.target.portable_data.exists())     # the original was NOT moved back
        self.assertTrue((self.parent / self.paths['original']).is_dir())

    def test_a_disposable_profile_carrying_publication_state_is_never_admitted(self):
        self.run_phase('preserve')
        self.fresh()
        install_completed_publication(self, self.target.bm_data_dir)
        with self.assertRaisesRegex(p.Refusal, 'transaction_or_hold'):
            self.run_phase('park')                              # ordinary park stays strict
        from tools import bm_redlight_admission as bridge
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(
            '<settings><setting id="services.deviceuuid">22222222-2222-4222-8222-222222222222</setting></settings>')
        with self.assertRaises((p.Refusal, bm.HelperError)):
            bridge.admit(self.helper, OP, expected_device_uuid='22222222-2222-4222-8222-222222222222')

    def test_admission_accepts_a_completed_publication_only_in_the_original(self):
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(
            '<settings><setting id="services.deviceuuid">11111111-1111-4111-8111-111111111111</setting></settings>')
        self.completed()
        self.run_phase('preserve')
        minimal = self.target.portable_data / 'userdata'      # a minimal, AF3-disjoint disposable profile
        (minimal / 'addon_data/script.build.manager/build-library').mkdir(parents=True)
        (minimal / 'addon_data/script.build.manager/build-library/registry.json').write_text('{"e":[]}')
        (minimal / 'guisettings.xml').write_text(
            '<settings><setting id="services.deviceuuid">22222222-2222-4222-8222-222222222222</setting></settings>')
        from tools import bm_redlight_admission as bridge
        adm = bridge.admit(self.helper, OP, expected_device_uuid='22222222-2222-4222-8222-222222222222')
        self.assertIsNotNone(adm)                               # strict clean disposable + completed original
        self.assertEqual((self.lib(self.parent / self.paths['original']) / 'applied-publication.json'
                          ).read_bytes(), self.pub_bytes)


class BF4Tests(unittest.TestCase):
    setUp = IsolationTests.setUp
    fabricate = IsolationTests.fabricate
    run_phase = IsolationTests.run_phase
    fresh = IsolationTests.fresh
    completed_resolution = CorrectionTests.completed_resolution

    @contextlib.contextmanager
    def external_private_writer(self):
        # Actual producer, explicit scratch userdata root, separate OS process.
        source = """import sys
from resources.lib.private_overlay import PrivateOverlayStore
with PrivateOverlayStore(sys.argv[1]).create_commit():
 print('locked', flush=True)
 sys.stdin.readline()
"""
        child = subprocess.Popen([sys.executable, '-u', '-c', source, str(self.target.userdata_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'locked')
            yield
        finally:
            try:
                child.communicate(input='release\n', timeout=10)
            except subprocess.TimeoutExpired:
                child.kill();child.communicate()
            self.assertEqual(child.returncode, 0)

    def test_P03_external_private_writer_refuses_then_released_lock_allows(self):
        path = self.target.bm_data_dir / 'private_overlays/create.lock'
        with self.external_private_writer():
            before = (path.stat().st_ino, path.read_bytes())
            with self.assertRaises(BlockingIOError):
                self.run_phase('preserve')
            self.assertEqual((path.stat().st_ino, path.read_bytes()), before)
            self.assertFalse((self.parent / self.paths['record']).exists())
        self.assertEqual((path.stat().st_ino, path.read_bytes()), before)
        self.assertEqual(self.run_phase('preserve')['phase'], 'preserved')
        self.fresh();self.run_phase('park');self.run_phase('restore')
        self.assertEqual((path.stat().st_ino, path.read_bytes()), before)

    def test_P04_nested_build_stage_refuses_without_cleanup(self):
        builds = self.target.build_library_dir / 'builds'
        builds.mkdir()
        path = builds / ('.stage-' + 'a' * 32)
        path.write_bytes(PRIVATE)
        before = (path.stat().st_ino, path.read_bytes())
        with self.assertRaises(p.Refusal):self.run_phase('preserve')
        self.assertEqual((path.stat().st_ino, path.read_bytes()), before)
        self.assertFalse((self.parent / self.paths['record']).exists())

    def test_private_overlay_temp_patterns_refuse_and_remain(self):
        directory = self.target.bm_data_dir / 'private_overlays'
        for name in ('.create-' + 'a' * 32, '.private-overlay.fabricated.tmp'):
            path = directory / name;path.write_bytes(PRIVATE)
            before = (path.stat().st_ino, path.read_bytes())
            with self.assertRaises(p.Refusal) as caught:self.run_phase('preserve')
            self.assertNotIn(PRIVATE.decode(), str(caught.exception))
            self.assertEqual((path.stat().st_ino, path.read_bytes()), before)
            path.unlink()  # fabricated test fixture only

    def test_artifact_temp_patterns_refuse_and_remain(self):
        directory = self.target.bm_data_dir / 'frozen-artifacts/artifacts'
        directory.mkdir(parents=True)
        for name in ('.' + 'a' * 64 + '.fabricated.tmp', '.' + 'a' * 64 + '.fabricated.json.tmp'):
            path=directory/name;path.write_bytes(PRIVATE)
            before=(path.stat().st_ino,path.read_bytes())
            with self.assertRaises(p.Refusal):self.run_phase('preserve')
            self.assertEqual((path.stat().st_ino,path.read_bytes()),before)
            path.unlink()

    def test_completed_state_round_trip_and_no_private_or_zip_decoding(self):
        from resources.lib.private_overlay import PrivateOverlayStore, PrivateOverlay
        from resources.lib.artifacts import ArtifactStore
        from resources.lib.build_library import BuildLibrary
        from tests.test_private_overlay import _overlay
        from tests.test_artifacts import _zip, _xml
        from tests.test_build_library import LibraryTests
        import zipfile
        store=PrivateOverlayStore(self.target.userdata_dir)
        store.save(_overlay(token=PRIVATE.decode()))
        opaque=store.directory/'opaque-overlay.json'
        opaque.write_bytes(PRIVATE+b'\x00\xffnot-json')
        library_fixture=LibraryTests();library_fixture.setUp()
        self.addCleanup(library_fixture.doCleanups)
        (self.target.build_library_dir/'registry.json').write_bytes(p.encoded({'schema_version':1,'entries':{}}))
        library=BuildLibrary(self.target.build_library_dir)
        entry=library.register(library_fixture.manifest_path,library_fixture.frozen_path,library_fixture.packages)
        self.assertEqual(library.get(entry.entry_id).entry_id,entry.entry_id)
        artifacts=ArtifactStore(self.target.bm_data_dir/'frozen-artifacts')
        metadata=artifacts.import_zip(_zip({'plugin.example/addon.xml':_xml()}),
                                      expected_addon_id='plugin.example',expected_version='1.2.3')
        resolution=self.completed_resolution()
        with p.directory(self.parent) as fd:
            before=p.snapshot(fd,self.paths['active'],self.helper.native)
        with mock.patch.object(PrivateOverlayStore,'load',side_effect=AssertionError('private decode prohibited')), \
             mock.patch.object(PrivateOverlay,'from_dict',side_effect=AssertionError('private decode prohibited')), \
             mock.patch.object(zipfile,'ZipFile',side_effect=AssertionError('ZIP decode prohibited')):
            self.run_phase('preserve');self.fresh()
            with p.directory(self.parent) as fd:
                fresh=p.snapshot(fd,self.paths['active'],self.helper.native)
            self.run_phase('park');self.run_phase('restore')
            with p.directory(self.parent) as fd:
                p.verify(fd,self.paths['active'],before,self.helper.native)
                p.verify(fd,self.paths['parked'],fresh,self.helper.native)
        self.assertEqual(opaque.read_bytes(),PRIVATE+b'\x00\xffnot-json')
        self.assertTrue(artifacts.artifact_path(metadata.sha256).is_file())
        self.assertTrue(resolution.is_file())

    def test_directory_symlinks_and_invalid_nodes_refuse(self):
        builds=self.target.build_library_dir/'builds';builds.mkdir()
        artifacts=self.target.bm_data_dir/'frozen-artifacts/artifacts';artifacts.mkdir(parents=True)
        for i,path in enumerate((self.target.bm_data_dir/'private_overlays',builds,
                                 artifacts,artifacts.parent)):
            retained=self.parent/('retained-fixture-'+str(i))
            path.rename(retained);path.symlink_to(retained)
            with self.assertRaises((p.Refusal,OSError)):self.run_phase('preserve')
            path.unlink();path.write_bytes(PRIVATE)
            with self.assertRaises((p.Refusal,OSError)):self.run_phase('preserve')
            path.unlink();retained.rename(path)
        self.assertFalse((self.parent/self.paths['record']).exists())

    def test_private_directory_substitution_refuses_before_traversal(self):
        directory=self.target.bm_data_dir/'private_overlays'
        retained=self.parent/'retained-private-fixture'
        real_open=os.open
        def swap(name,*args,**kwargs):
            if name=='private_overlays':
                directory.rename(retained);directory.mkdir()
                (directory/'untrusted.json').symlink_to(retained/'fixture-overlay.json')
            return real_open(name,*args,**kwargs)
        with mock.patch.object(os,'open',side_effect=swap):
            with self.assertRaisesRegex(p.Refusal,'coordinator_directory_changed'):
                self.run_phase('preserve')
        self.assertEqual((retained/'fixture-overlay.json').read_bytes(),PRIVATE+b'\x00\xff')

    def test_private_lock_symlink_directory_fifo_and_permission_refuse(self):
        path=self.target.bm_data_dir/'private_overlays/create.lock'
        path.symlink_to(self.target.bm_data_dir/'private_overlays/fixture-overlay.json')
        with self.assertRaises(OSError):self.run_phase('preserve')
        path.unlink();path.mkdir()
        with self.assertRaises(p.Refusal):self.run_phase('preserve')
        path.rmdir();os.mkfifo(path)
        with self.assertRaises(p.Refusal):self.run_phase('preserve')
        path.unlink();path.write_bytes(PRIVATE);path.chmod(0o600)
        real_open=os.open
        def denied(name,*args,**kwargs):
            if name=='create.lock':raise PermissionError('fabricated permission failure')
            return real_open(name,*args,**kwargs)
        with mock.patch.object(os,'open',side_effect=denied):
            with self.assertRaises(PermissionError):self.run_phase('preserve')
        self.assertEqual(path.read_bytes(),PRIVATE)

    def test_private_lock_replacement_refuses(self):
        path=self.target.bm_data_dir/'private_overlays/create.lock'
        path.write_bytes(PRIVATE);path.chmod(0o600)
        retained=self.parent/'retained-create-lock'
        real_open=os.open
        def swap(name,*args,**kwargs):
            if name=='create.lock':
                path.rename(retained);path.write_bytes(PRIVATE);path.chmod(0o600)
            return real_open(name,*args,**kwargs)
        with mock.patch.object(os,'open',side_effect=swap):
            with self.assertRaisesRegex(p.Refusal,'lock_identity_invalid'):self.run_phase('preserve')
        self.assertEqual(retained.read_bytes(),PRIVATE)

    def test_unexpected_coordinator_entries_refuse_secret_blind(self):
        builds=self.target.build_library_dir/'builds';builds.mkdir()
        artifacts=self.target.bm_data_dir/'frozen-artifacts/artifacts';artifacts.mkdir(parents=True)
        cases=((self.target.bm_data_dir/'private_overlays','unknown.lock'),
               (self.target.bm_data_dir/'private_overlays','.unknown-fence'),
               (builds,'unexpected.lock'),(builds,'create_transaction.json'),
               (builds,'applied-publication.json'),(artifacts,'malformed.zip'),
               (artifacts,'unknown.lock'),(artifacts.parent,'unknown-fence'))
        for directory,name in cases:
            path=directory/name;path.write_bytes(PRIVATE)
            with self.assertRaises(p.Refusal) as caught:self.run_phase('preserve')
            self.assertNotIn(PRIVATE.decode(),str(caught.exception))
            self.assertEqual(path.read_bytes(),PRIVATE)
            path.unlink()
        path=self.target.bm_data_dir/'private_overlays'/(PRIVATE.decode()+'.lock')
        path.write_bytes(PRIVATE)
        out=io.StringIO()
        with mock.patch.object(p,'Isolation',return_value=self.helper), \
             mock.patch.object(bm.Services,'production',return_value=self.services), contextlib.redirect_stdout(out):
            self.assertEqual(p.main(['preserve','--operation',OP,'--confirm','preserve','--portable']),1)
        self.assertNotIn(PRIVATE.decode(),out.getvalue())
        self.assertFalse((self.parent/self.paths['record']).exists())

    def test_guard_cannot_mutate_product_coordinator_files(self):
        from resources.lib.private_overlay import PrivateOverlayStore
        with PrivateOverlayStore(self.target.userdata_dir).create_commit():pass
        builds=self.target.build_library_dir/'builds';builds.mkdir()
        (builds/('a'*64+'.json')).write_bytes(PRIVATE)
        artifacts=self.target.bm_data_dir/'frozen-artifacts/artifacts';artifacts.mkdir(parents=True)
        (artifacts/('a'*64+'.zip')).write_bytes(PRIVATE)
        (artifacts/('a'*64+'.json')).write_bytes(PRIVATE)
        self.completed_resolution()
        with p.directory(self.parent) as fd:
            before=p.snapshot(fd,self.paths['active'],self.helper.native)
            real_open=os.open
            def readonly_open(name,flags,*args,**kwargs):
                self.assertFalse(flags & (os.O_CREAT|os.O_TRUNC|os.O_WRONLY|os.O_RDWR))
                return real_open(name,flags,*args,**kwargs)
            with contextlib.ExitStack() as patches:
                patches.enter_context(mock.patch.object(os,'open',side_effect=readonly_open))
                for name in ('write','rename','replace','unlink','remove','rmdir','mkdir','chmod',
                             'fchmod','link','symlink','utime','truncate','ftruncate'):
                    patches.enter_context(mock.patch.object(os,name,side_effect=AssertionError('guard mutation prohibited')))
                patches.enter_context(mock.patch.object(self.helper.native,'rename_between',
                    side_effect=AssertionError('guard mutation prohibited')))
                self.helper.clear_transactions(fd,self.paths['active'])
            p.verify(fd,self.paths['active'],before,self.helper.native)

    def test_completed_looking_symlink_and_directory_nodes_refuse(self):
        builds=self.target.build_library_dir/'builds';builds.mkdir()
        artifacts=self.target.bm_data_dir/'frozen-artifacts/artifacts';artifacts.mkdir(parents=True)
        for directory,name in ((self.target.bm_data_dir/'private_overlays','opaque.json'),
                               (builds,'b'*64+'.json'),(artifacts,'b'*64+'.zip')):
            path=directory/name;path.symlink_to(self.target.bm_data_dir/'private_overlays/fixture-overlay.json')
            with self.assertRaises(p.Refusal):self.run_phase('preserve')
            path.unlink();path.mkdir()
            with self.assertRaises(p.Refusal):self.run_phase('preserve')
            path.rmdir()


class RootProvenanceDriftTests(IsolationTests):
    """Controlled metadata seam: macOS rewrites the root com.apple.provenance
    VALUE on rename. The seam injects that attribute on the profile roots and
    changes its value after a rename. Real verification/recovery logic runs."""
    PROV = b'com.apple.provenance'

    def setUp(self):
        self.drift = {}      # root inode -> value generation
        self.extra = {}      # root inode -> extra mutation callable(rows, acl)
        self.roots = set()
        real = p.Native.attrs
        outer = self

        def seam(native, fd):
            rows, acl = real(native, fd)
            st = os.fstat(fd)
            if st.st_ino in outer.drift:
                rows = [r for r in rows if r[0] != p.PROVENANCE]
                if outer.drift[st.st_ino] is not None:
                    rows.append([p.PROVENANCE, p.digest(b'v%d' % outer.drift[st.st_ino])])
                rows.sort(key=lambda r: r[0])
                if st.st_ino in outer.extra:
                    rows, acl = outer.extra[st.st_ino](rows, acl)
            return [rows, acl]
        patcher = mock.patch.object(p.Native, 'attrs', seam)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._setup_base()

    def _setup_base(self):
        # replicate IsolationTests.setUp but register drift before snapshot
        orig_snapshot = p.snapshot
        outer = self

        def register(parent, name, native, **kw):
            if not outer.drift:
                outer.drift[os.stat(name, dir_fd=parent).st_ino] = 1
            return orig_snapshot(parent, name, native, **kw)
        with mock.patch.object(p, 'snapshot', register):
            IsolationTests.setUp(self)

    def bump(self):
        for ino in self.drift:
            self.drift[ino] += 1

    def original_root_ino(self):
        return self.before[p.digest(b'')]['id'][1]

    def preserved_with_drift(self):
        """Simulate the live incident: exclusive rename done, then drift."""
        real = self.helper.native.rename_between
        def rename(*a, **k):
            real(*a, **k)
            self.bump()                       # macOS rewrote the root value
        with mock.patch.object(self.helper.native, 'rename_between', rename):
            try:
                self.run_phase('preserve')
            except p.Refusal as exc:
                return exc
        return None

    def journal_phase(self):
        with p.directory(self.parent) as fd:
            journal = os.open(self.paths['record'], p.DIR, dir_fd=fd)
            try:
                return self.helper.load(journal, OP, fd)[0]['phase']
            finally:
                os.close(journal)

    def strict_would_refuse(self):
        with p.directory(self.parent) as fd:
            with self.assertRaises(p.Refusal) as ctx:
                p.verify(fd, self.paths['original'], self.before, self.helper.native)
        self.assertIn('integrity_difference', str(ctx.exception))
        self.assertIn('"attrs"', str(ctx.exception))

    def test_reproduces_incident_with_strict_policy(self):
        """Previous behaviour: every verification strict. Same state, real logic."""
        strict = p.verify
        def old_policy(*a, renamed=False, **k):
            return strict(*a, **k)
        with mock.patch.object(p, 'verify', old_policy):
            exc = self.preserved_with_drift()
        self.assertIsNotNone(exc)
        self.assertIn('integrity_difference', str(exc))
        self.assertIn('"attrs"', str(exc))
        self.assertEqual(self.journal_phase(), 'prepared')       # the live topology
        self.assertFalse((self.parent / 'portable_data').exists())
        with mock.patch.object(p, 'verify', old_policy):
            with self.assertRaises(p.Refusal) as ctx:             # old prepared-phase recovery refusal
                self.run_phase('recover')
        self.assertIn('integrity_difference', str(ctx.exception))
        # corrected policy: the same state recovers
        self.assertEqual(self.run_phase('recover')['phase'], 'preserved')

    def test_corrected_preserve_completes_despite_drift(self):
        real = self.helper.native.rename_between
        def rename(*a, **k):
            real(*a, **k)
            self.bump()
        with mock.patch.object(self.helper.native, 'rename_between', rename):
            self.assertEqual(self.run_phase('preserve')['phase'], 'preserved')

    def interrupted(self):
        """Rename completed, drift applied, process died before the journal advanced."""
        real = self.helper.native.rename_between
        def die(*a, **k):
            real(*a, **k)
            self.bump()
            raise KeyboardInterrupt
        with mock.patch.object(self.helper.native, 'rename_between', die):
            with self.assertRaises(KeyboardInterrupt):
                self.run_phase('preserve')
        self.assertEqual(self.journal_phase(), 'prepared')

    def test_recover_prepared_to_preserved_without_moving_original(self):
        self.interrupted()
        self.strict_would_refuse()
        with p.directory(self.parent) as fd:
            before_stat = os.stat(self.paths['original'], dir_fd=fd)
        with mock.patch.object(self.helper.native, 'rename', side_effect=AssertionError('moved')), \
                mock.patch.object(self.helper.native, 'rename_between', side_effect=AssertionError('moved')):
            self.assertEqual(self.run_phase('recover')['phase'], 'preserved')
        self.assertEqual(self.journal_phase(), 'preserved')
        self.assertFalse((self.parent / 'portable_data').exists())
        with p.directory(self.parent) as fd:
            after_stat = os.stat(self.paths['original'], dir_fd=fd)
            self.assertEqual(p.identity(before_stat), p.identity(after_stat))
            p.verify(fd, self.paths['original'], self.before, self.helper.native, renamed=True)
        # journal evidence is the unchanged original snapshot
        with p.directory(self.parent) as fd:
            journal = os.open(self.paths['record'], p.DIR, dir_fd=fd)
            try:
                self.assertEqual(self.helper.load(journal, OP, fd)[0]['original'], self.before)
            finally:
                os.close(journal)

    def test_park_then_restore_with_drift(self):
        self.assertEqual(self.run_phase('preserve')['phase'], 'preserved')
        self.fresh()
        self.drift[os.stat(self.target.portable_data).st_ino] = 1
        real = self.helper.native.rename_between
        def drifting(*a, **k):
            real(*a, **k)
            self.bump()
        with mock.patch.object(self.helper.native, 'rename_between', drifting):
            self.assertEqual(self.run_phase('park')['phase'], 'parked')
            self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['active'], self.before, self.helper.native, renamed=True)

    def test_quarantine_with_drift(self):
        self.assertEqual(self.run_phase('preserve')['phase'], 'preserved')
        self.fresh()
        self.drift[os.stat(self.target.portable_data).st_ino] = 1
        real = self.helper.native.rename_between
        def drifting(*a, **k):
            real(*a, **k)
            self.bump()
        with mock.patch.object(self.helper.native, 'rename_between', drifting):
            self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')

    # -- F: drift alone never excuses anything else --------------------------
    def refuses_after_drift(self, mutate, expect=None):
        self.interrupted()
        mutate()
        with self.assertRaises(p.Refusal) as ctx:
            self.run_phase('recover')
        self.assertEqual(self.journal_phase(), 'prepared')
        if expect:
            self.assertIn(expect, str(ctx.exception))

    def original(self):
        return self.parent / self.paths['original']

    def test_changed_file_bytes_refused(self):
        def m():
            f = self.original() / 'userdata/addon_data/script.build.manager/build-library/registry.json'
            f.write_bytes(b'{"fabricated":false}')
        self.refuses_after_drift(m, 'integrity_difference')

    def test_changed_nested_xattr_refused(self):
        def m():
            lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
            d = os.fsencode(self.original() / 'userdata/addon_data/script.build.manager')
            self.assertEqual(lib.setxattr(d, b'user.bm-fixture', b'other', 5, 0, 0), 0)
        self.refuses_after_drift(m, 'integrity_difference')

    def test_changed_root_mode_refused(self):
        self.refuses_after_drift(lambda: os.chmod(self.original(), 0o750), 'integrity_difference')

    def test_changed_root_flags_refused(self):
        self.refuses_after_drift(lambda: os.chflags(self.original(), 0x8000 if False else 0x10), 'integrity_difference')

    def test_added_unexpected_root_xattr_refused(self):
        def m():
            lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
            self.assertEqual(lib.setxattr(os.fsencode(self.original()), b'user.extra', b'x', 1, 0, 0), 0)
        self.refuses_after_drift(m, 'integrity_difference')

    def test_changed_other_root_xattr_value_refused(self):
        def m():
            lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
            self.assertEqual(lib.setxattr(os.fsencode(self.original()), b'user.bm-root', b'y', 1, 0, 0), 0)
        self.refuses_after_drift(m, 'integrity_difference')

    def test_removed_provenance_refused(self):
        self.interrupted()
        self.drift[self.original_root_ino()] = None
        with self.assertRaises(p.Refusal):
            self.run_phase('recover')
        self.assertEqual(self.journal_phase(), 'prepared')

    def test_added_provenance_refused(self):
        self.interrupted()
        stripped = {k: dict(v) for k, v in self.before.items()}
        root = stripped[p.digest(b'')]
        root['attrs'] = [[r for r in root['attrs'][0] if r[0] != p.PROVENANCE], root['attrs'][1]]
        with p.directory(self.parent) as fd:
            with self.assertRaises(p.Refusal):
                p.verify(fd, self.paths['original'], stripped, self.helper.native, renamed=True)

    def test_changed_acl_refused(self):
        self.interrupted()
        self.extra[self.original_root_ino()] = lambda rows, acl: (rows, p.digest(b'acl'))
        with self.assertRaises(p.Refusal):
            self.run_phase('recover')
        self.assertEqual(self.journal_phase(), 'prepared')

    def test_nested_provenance_drift_not_tolerated(self):
        self.interrupted()
        nested = self.original() / 'userdata'
        self.drift[os.stat(nested).st_ino] = 5
        with self.assertRaises(p.Refusal):
            self.run_phase('recover')

    def test_drift_not_tolerated_before_the_rename(self):
        # pre-rename admission of the active tree stays strict
        self.helper.fault = lambda point: self.bump() if point == 'before_journal_create' else None
        with self.assertRaises(p.Refusal) as ctx:
            self.run_phase('preserve')
        self.assertIn('integrity_difference', str(ctx.exception))
        self.assertTrue(self.target.portable_data.is_dir())

    def test_altered_journal_refused(self):
        self.interrupted()
        with p.directory(self.parent) as fd:
            journal = os.open(self.paths['record'], p.DIR, dir_fd=fd)
            try:
                os.unlink('000.json', dir_fd=journal)
                fh = os.open('000.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=journal)
                os.write(fh, b'{}')
                os.close(fh)
            finally:
                os.close(journal)
        with self.assertRaises(p.Refusal):
            self.run_phase('recover')

    def test_wrong_topology_refused(self):
        self.interrupted()
        (self.parent / 'portable_data').mkdir()       # both source and destination exist
        with self.assertRaises(p.Refusal) as ctx:
            self.run_phase('recover')
        self.assertIn('recovery_ambiguous', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
