"""Fabricated-profile tests for the fresh-profile bootstrap. No Kodi, no real profile."""
import json
import os
import shutil
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from tests import test_bm_profile_isolation as iso
from tests import test_item8_transfer as tt
from tools import bm_fresh_profile as fresh
from tools import bm_item8_fixture as fixture_base
from tools import bm_item8_transfer as transfer
from tools import bm_profile_isolation as p
from tools import bm_redlight_admission as bridge

OP, bm, Crash = iso.OP, iso.bm, iso.Crash
ORIGINAL_UUID = '11111111-1111-4111-8111-111111111111'
NEW_UUID = '55555555-5555-4555-8555-555555555555'
GUI = '<settings version="2"><setting id="services.deviceuuid">%s</setting></settings>'


class FreshProfileTests(unittest.TestCase):
    fabricate = iso.IsolationTests.fabricate
    run_phase = iso.IsolationTests.run_phase

    def setUp(self):
        iso.IsolationTests.setUp(self)
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % ORIGINAL_UUID)
        with p.directory(self.parent) as fd:
            self.before = p.snapshot(fd, self.paths['active'], self.helper.native)

    def preserved(self):
        self.run_phase('preserve')

    def boot(self, **kw):
        return fresh._bootstrap(self.helper, OP, uuid_factory=lambda: NEW_UUID, **kw)

    def refused(self, fn, code=None):
        with self.assertRaises((p.Refusal, bm.HelperError, ValueError)) as ctx:
            fn()
        if code:
            self.assertRegex(str(ctx.exception), code)

    def original_intact(self):
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['original'], self.before, self.helper.native)

    def files_under(self, root):
        return sorted(str(f.relative_to(root)) for f in root.rglob('*'))

    # ---- valid creation -------------------------------------------------------------------------
    def test_valid_preserved_operation_creates_a_fresh_minimal_profile(self):
        self.preserved()
        result = self.boot()
        self.assertEqual((result['created'], result['admission']), (True, 'NOT_GRANTED'))
        root = self.target.portable_data
        self.assertEqual(self.files_under(root), [
            'userdata', 'userdata/addon_data', 'userdata/addon_data/script.build.manager',
            'userdata/addon_data/script.build.manager/build-library',
            'userdata/addon_data/script.build.manager/build-library/registry.json', 'userdata/guisettings.xml'])
        self.assertEqual((root / 'userdata/addon_data/script.build.manager/build-library/registry.json'
                          ).read_bytes(), tt.EMPTY_REGISTRY)
        settings = {s.get('id'): s.text for s in ET.parse(root / 'userdata/guisettings.xml').getroot().iter('setting')}
        self.assertEqual(settings['services.deviceuuid'], NEW_UUID)
        self.assertNotEqual(NEW_UUID, ORIGINAL_UUID)
        self.assertEqual(settings['lookandfeel.skin'], 'skin.estuary')
        for name in fresh.DISABLED:
            self.assertEqual(settings[name], 'false', name)
        self.assertNotEqual(p.identity(root.stat()), self.before[p.digest(b'')]['id'])
        self.original_intact()

    def test_bootstrap_accepts_preserved_original_with_root_provenance_drift(self):
        """Admission after a rename that rewrote the root provenance VALUE."""
        real = p.Native.attrs
        state = {'gen': 1}
        root_ino = self.before[p.digest(b'')]['id'][1]
        def seam(native, fd):
            rows, acl = real(native, fd)
            if os.fstat(fd).st_ino == root_ino:
                rows = sorted(rows + [[p.PROVENANCE, p.digest(b'v%d' % state['gen'])]])
            return [rows, acl]
        with mock.patch.object(p.Native, 'attrs', seam):
            with p.directory(self.parent) as fd:
                self.before = p.snapshot(fd, self.paths['active'], self.helper.native)
            self.preserved()
            state['gen'] = 2                                   # drift after the authorized rename
            self.boot()
            self.assertTrue((self.target.portable_data / 'userdata/guisettings.xml').is_file())
            # drift alone must not excuse a real change
            state['gen'] = 3
            with p.directory(self.parent) as fd:
                p.verify(fd, self.paths['original'], self.before, self.helper.native, renamed=True)

    # ---- services-off prelaunch gate ------------------------------------------------------------
    def _gate(self):
        return fresh.verify_services_off(OP, NEW_UUID, helper=self.helper)

    def _settings(self):
        return self.target.portable_data / 'userdata/guisettings.xml'

    def test_services_off_gate_accepts_the_bootstrap_baseline_and_changes_nothing(self):
        self.preserved()
        self.boot()
        before = self._settings().read_bytes()
        self.assertTrue(self._gate()['services_off'])
        self.assertEqual(self._settings().read_bytes(), before)

    def test_services_off_gate_refuses_every_enabled_missing_duplicate_or_unexpected_setting(self):
        self.preserved()
        self.boot()
        good = self._settings().read_text()
        cases = {}
        for name in fresh.DISABLED:
            cases['enabled ' + name] = good.replace('id="%s">false' % name, 'id="%s">true' % name)
            cases['missing ' + name] = '\n'.join(l for l in good.split('\n') if name not in l)
        cases['duplicate'] = good.replace('</settings>', '    <setting id="services.webserver">false</setting>\n</settings>')
        cases['unexpected'] = good.replace('</settings>', '    <setting id="services.something">false</setting>\n</settings>')
        cases['malformed'] = good[:-20]
        cases['wrong uuid'] = good.replace(NEW_UUID, ORIGINAL_UUID)
        cases['wrong skin'] = good.replace('skin.estuary', 'skin.arctic.fuse.3')
        cases['nested'] = good.replace('false</setting>', 'false<x/></setting>', 1)
        cases['wrong root'] = good.replace('settings', 'other')
        for label, text in cases.items():
            self.assertNotEqual(text, good, label)
            self._settings().write_text(text)
            with self.subTest(label), self.assertRaises(p.Refusal):
                self._gate()
            self.assertEqual(self._settings().read_text(), text)      # never repaired
        self._settings().unlink()
        with self.assertRaises(p.Refusal):
            self._gate()

    def test_services_off_gate_requires_the_exact_generated_bytes(self):
        self.preserved()
        self.boot()
        good = self._settings().read_text()
        self.assertEqual(good.encode(), fresh.guisettings(NEW_UUID))
        cases = {
            'root version': good.replace('<settings version="2">', '<settings version="3">'),
            'root attribute': good.replace('<settings version="2">', '<settings version="2" extra="1">'),
            'setting attribute': good.replace('id="services.webserver"', 'id="services.webserver" default="true"'),
            'stray text': good.replace('<settings version="2">', '<settings version="2">stray'),
            'stray tail': good.replace('</setting>\n    <setting id="lookandfeel', '</setting>tail\n    <setting id="lookandfeel', 1),
            'trailing bytes': good + 'x',
        }
        for label, text in cases.items():
            self.assertNotEqual(text, good, label)
            self._settings().write_text(text)
            with self.subTest(label), self.assertRaises(p.Refusal):
                self._gate()

    def test_no_af3_content_inherited_and_no_self_authorizing_marker(self):
        self.preserved()
        self.boot()
        blob = b''.join(f.read_bytes() for f in self.target.portable_data.rglob('*') if f.is_file())
        self.assertNotIn(iso.PRIVATE, blob)
        self.assertFalse((self.target.portable_data / '.bm-disposable-profile.json').exists())
        evidence = self.parent / fresh.evidence_name(OP)
        self.assertEqual(sorted(f.name for f in evidence.iterdir()), ['created.json', 'intent.json'])
        created = json.loads((evidence / 'created.json').read_text())
        self.assertIn('never read by admission', created['note'])
        self.assertEqual(oct(os.stat(evidence / 'created.json').st_mode & 0o777), '0o600')

    def test_created_tree_meets_the_admission_bridge_and_staging_preconditions(self):
        self.preserved()
        self.boot()
        adm = bridge.admit(self.helper, OP, expected_device_uuid=NEW_UUID)        # strict, AF3-disjoint
        self.assertIsNotNone(adm)

    @unittest.skipUnless(fixture_base.ARCHIVE.exists() and fixture_base.PIL_XML.exists(), 'pinned inputs unavailable')
    def test_created_profile_accepts_one_staging_attempt(self):
        src = Path('/private/tmp/bm-item8-fresh-%s' % os.urandom(6).hex())
        fixture_base.prepare(archive=fixture_base.ARCHIVE, pil_xml=fixture_base.PIL_XML, output=src)
        self.addCleanup(shutil.rmtree, src, ignore_errors=True)
        self.preserved()
        self.boot()
        adm = bridge.admit(self.helper, OP, expected_device_uuid=NEW_UUID)
        transfer._stage(src, self.target.portable_data / 'userdata', Path(self.tmp.name) / 'tj',
                        expected_device_uuid=NEW_UUID, isolated_root=self.target.portable_data,
                        process_probe=lambda: False, admission=adm)
        with self.assertRaisesRegex(transfer.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            transfer._stage(src, self.target.portable_data / 'userdata', Path(self.tmp.name) / 'tj2',
                            expected_device_uuid=NEW_UUID, isolated_root=self.target.portable_data,
                            process_probe=lambda: False, admission=adm)

    # ---- refusals ---------------------------------------------------------------------------------
    def test_active_collision_refuses_without_overwrite_or_evidence(self):
        self.preserved()
        victim = self.target.portable_data
        victim.mkdir()
        (victim / 'keep').write_bytes(b'precious')
        self.refused(self.boot, 'bootstrap_state_ambiguous')
        self.assertEqual((victim / 'keep').read_bytes(), b'precious')
        self.assertFalse((self.parent / fresh.evidence_name(OP)).exists())

    def test_missing_wrong_phase_or_invalid_journal_refuses(self):
        self.refused(self.boot)                                    # nothing preserved: not even a journal
        self.preserved()
        shutil.rmtree(self.target.portable_data, ignore_errors=True)
        iso.IsolationTests.fresh(self)
        self.run_phase('park')                                     # phase parked
        self.refused(self.boot, 'bootstrap_phase_invalid|bootstrap_state_ambiguous')

    def test_changed_original_refuses_before_any_creation(self):
        self.preserved()
        victim = next(f for f in (self.parent / self.paths['original']).rglob('*.json') if f.is_file())
        victim.write_bytes(victim.read_bytes() + b' ')
        self.refused(self.boot)
        self.assertFalse(self.target.portable_data.exists())
        self.assertFalse((self.parent / fresh.evidence_name(OP)).exists())

    def test_running_kodi_refuses(self):
        self.preserved()
        self.process.running = True
        self.refused(self.boot)
        self.assertFalse(self.target.portable_data.exists())

    def test_reused_original_uuid_is_refused(self):
        self.preserved()
        self.refused(lambda: fresh._bootstrap(self.helper, OP, uuid_factory=lambda: ORIGINAL_UUID), 'uuid')
        self.assertFalse(self.target.portable_data.exists())

    def test_second_run_after_success_refuses(self):
        self.preserved()
        self.boot()
        self.refused(self.boot, 'bootstrap_state_ambiguous')

    # ---- interruption and bounded recovery ----------------------------------------------------------
    POINTS = ('after_intent', 'after_mkdir_active', 'after_dir_userdata', 'after_dir_addon_data',
              'after_dir_script.build.manager', 'after_dir_build-library', 'after_guisettings', 'after_registry')

    def test_interrupted_creation_retains_evidence_refuses_retry_and_recovers_via_quarantine_restore(self):
        for point in self.POINTS:
            with self.subTest(point=point):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()

                    def fail(where, _p=point):
                        if where == _p:
                            raise Crash(where)
                    with self.assertRaises(Crash):
                        case.boot(fault=fail)
                    evidence = case.parent / fresh.evidence_name(OP)
                    self.assertTrue((evidence / 'intent.json').is_file())          # evidence retained
                    case.refused(case.boot, 'bootstrap_state_ambiguous')             # no ambiguous retry
                    case.original_intact()
                    if not case.target.portable_data.exists():                       # failed before first mkdir
                        fresh._recover_vacant(case.helper, OP, confirm=fresh.CONFIRM)  # gated recovery entry
                    partial = case.files_under(case.target.portable_data)
                    self.assertEqual(case.run_phase('quarantine')['phase'], 'parked')
                    self.assertEqual(case.run_phase('restore')['phase'], 'restored')
                    with p.directory(case.parent) as fd:
                        p.verify(fd, case.paths['active'], case.before, case.helper.native)
                    kept = case.parent / case.helper.paths(OP, True)['parked']
                    self.assertEqual(case.files_under(kept), partial)               # partial tree retained
                    self.assertTrue((evidence / 'intent.json').is_file())
                finally:
                    case.doCleanups()


    # ---- correction: substitution, evidence writes, vacant recovery, ws-discovery ---------------------
    def swap(self, path):
        """Detach the tree at path and put a different, empty directory in its place."""
        os.rename(path, str(path) + '.moved')
        os.mkdir(path)

    def test_root_substitution_is_refused_and_never_populated_or_reported(self):
        self.preserved()
        root = self.target.portable_data
        self.refused(lambda: self.boot(fault=lambda w: self.swap(root) if w == 'after_mkdir_active' else None),
                     'bootstrap_substituted')
        self.assertEqual(os.listdir(root), [])                                  # replacement untouched
        self.assertFalse((self.parent / fresh.evidence_name(OP) / 'created.json').exists())
        self.refused(self.boot, 'bootstrap_state_ambiguous')
        self.original_intact()

    def test_child_directory_and_file_substitution_is_refused(self):
        for point, rel in (('after_dir_userdata', 'userdata'), ('after_dir_addon_data', 'userdata/addon_data'),
                           ('after_dir_build-library', 'userdata/addon_data/script.build.manager/build-library'),
                           ('after_guisettings', 'userdata/guisettings.xml'), ('after_registry', ''),
                           ('after_registry', 'userdata/addon_data/script.build.manager/build-library/registry.json')):
            with self.subTest(point=point, rel=rel):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()
                    root = case.target.portable_data
                    target = root / rel if rel else root

                    def attack(w, _t=target, _p=point):
                        if w != _p:
                            return
                        if _t.is_dir():
                            case.swap(_t)
                        else:
                            os.rename(_t, str(_t) + '.moved')
                            _t.write_bytes(b'substitute')
                    case.refused(lambda: case.boot(fault=attack), 'bootstrap_substituted|bootstrap_inventory_mismatch')
                    self.assertFalse((case.parent / fresh.evidence_name(OP) / 'created.json').exists())
                    case.original_intact()
                finally:
                    case.doCleanups()

    def test_extra_node_in_created_tree_is_refused(self):
        self.preserved()
        root = self.target.portable_data
        self.refused(lambda: self.boot(fault=lambda w: (root / 'extra').write_bytes(b'x')
                                       if w == 'after_registry' else None), 'bootstrap_inventory_mismatch')
        self.assertFalse((self.parent / fresh.evidence_name(OP) / 'created.json').exists())

    def attack_mkdir(self, name, variant):
        """A _mkdir that substitutes the just-created directory before the caller can open it."""
        real = os.mkdir

        def mk(path, mode=0o777, *, dir_fd=None):
            real(path, mode, dir_fd=dir_fd)
            if path != name:
                return
            if variant == 'aside':                       # ours renamed away, a fresh one put in its place
                os.rename(path, path + '.moved', src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                real(path, 0o755, dir_fd=dir_fd)
            elif variant == 'older':                     # ours removed; a pre-existing (older) directory moved in
                os.rmdir(path, dir_fd=dir_fd)
                os.rename('decoy', path, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            elif variant == 'writable':                  # ours removed; a group/other-writable one created
                os.rmdir(path, dir_fd=dir_fd)
                real(path, 0o777, dir_fd=dir_fd)
                os.chmod(path, 0o777, dir_fd=dir_fd)
            elif variant == 'conforming':                # ours removed; an indistinguishable empty one created
                os.rmdir(path, dir_fd=dir_fd)
                real(path, 0o755, dir_fd=dir_fd)
        return mk

    def test_directory_substituted_between_mkdir_and_first_open_is_refused_when_detectable(self):
        for name, variant in (('portable_data', 'aside'), ('portable_data', 'older'), ('portable_data', 'writable'),
                              ('userdata', 'aside'), ('addon_data', 'aside'), ('script.build.manager', 'aside'),
                              ('build-library', 'aside'), ('userdata', 'writable'), ('build-library', 'older')):
            with self.subTest(name=name, variant=variant):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()
                    holder = case.target.portable_data.parent
                    (holder / 'decoy').mkdir()
                    time.sleep(0.2)                                  # genuinely older than the operation
                    if variant == 'older' and name != 'portable_data':
                        continue                                      # decoy lives beside the root only
                    with mock.patch.object(fresh, '_mkdir', case.attack_mkdir(name, variant)):
                        case.refused(case.boot, 'bootstrap_substituted')
                    ev = case.parent / fresh.evidence_name(OP)
                    self.assertFalse((ev / 'created.json').exists())
                    self.assertFalse((ev / 'invalidated.json').exists())              # no result was ever claimed
                    case.original_intact()
                finally:
                    case.doCleanups()

    def test_documented_limit_conforming_substitute_in_the_mkdir_open_window_is_not_detectable(self):
        """Not a security property: records what supported primitives cannot detect, and what still holds."""
        self.preserved()
        with mock.patch.object(fresh, '_mkdir', self.attack_mkdir('portable_data', 'conforming')):
            result = self.boot()
        self.assertTrue(result['created'])
        # Whatever tree is at the path is nonetheless exactly the expected inventory with expected bytes...
        self.assertEqual(self.files_under(self.target.portable_data), [
            'userdata', 'userdata/addon_data', 'userdata/addon_data/script.build.manager',
            'userdata/addon_data/script.build.manager/build-library',
            'userdata/addon_data/script.build.manager/build-library/registry.json', 'userdata/guisettings.xml'])
        # ...and admission re-derives its own checks on it independently.
        self.assertIsNotNone(bridge.admit(self.helper, OP, expected_device_uuid=NEW_UUID))

    def test_result_boundary_substitution_never_yields_success(self):
        for point in ('before_created', 'after_created'):
            with self.subTest(point=point):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()
                    root = case.target.portable_data
                    case.refused(lambda: case.boot(fault=lambda w: case.swap(root) if w == point else None),
                                 'bootstrap_substituted')
                    ev = case.parent / fresh.evidence_name(OP)
                    self.assertEqual(os.listdir(root), [])                               # replacement retained, untouched
                    self.assertTrue((root.parent / (root.name + '.moved')).exists())       # detached tree retained
                    self.assertTrue((ev / 'invalidated.json').exists())                  # failure evidence recorded
                    self.assertTrue((ev / 'created.json').exists())                      # never overwritten or deleted
                    self.assertIn('NOT valid', (ev / 'invalidated.json').read_text())
                    case.refused(case.boot, 'bootstrap_state_ambiguous')
                    case.refused(case.recover, 'recovery_state_ambiguous')
                finally:
                    case.doCleanups()

    def vanish_after_created(self, path_name, err=None):
        """Patch os.stat so a node disappears (or errors) during the post-created.json verification."""
        state, real = {'armed': False}, os.stat

        def st(path, *a, **k):
            if state['armed'] and path == path_name and k.get('dir_fd') is not None:
                state['armed'] = False
                if err:
                    raise err
                os.unlink(path, dir_fd=k['dir_fd'])
            return real(path, *a, **k)
        return state, st

    def test_post_created_verification_errors_invalidate_and_never_succeed(self):
        for label, name, err in (('vanished file', 'registry.json', None), ('vanished dir child', 'guisettings.xml', None),
                                 ('permission', 'registry.json', PermissionError(13, 'denied')),
                                 ('io error', 'userdata', OSError(5, 'io'))):
            with self.subTest(label):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()
                    state, st = case.vanish_after_created(name, err)
                    with mock.patch.object(os, 'stat', st):
                        case.refused(lambda: case.boot(fault=lambda w: state.update(armed=True)
                                                       if w == 'after_created' else None), 'bootstrap_')
                    ev = case.parent / fresh.evidence_name(OP)
                    self.assertEqual(sorted(f.name for f in ev.iterdir()),
                                     ['created.json', 'intent.json', 'invalidated.json'])
                    created = json.loads((ev / 'created.json').read_bytes())
                    self.assertTrue(created['provisional'])
                    self.assertIn('PROVISIONAL', created['note'])
                    case.refused(case.boot, 'bootstrap_state_ambiguous')
                    case.refused(case.recover, 'recovery_state_ambiguous')
                    case.original_intact()
                finally:
                    case.doCleanups()

    def test_failure_writing_invalidation_or_interruption_after_created_never_succeeds(self):
        real = fresh._evidence_write

        def no_invalidation(d, n, rec):
            if n == 'invalidated.json':
                raise OSError(28, 'full')
            real(d, n, rec)
        for label in ('invalidation write fails', 'interrupted after created'):
            with self.subTest(label):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()
                    root = case.target.portable_data
                    ev = case.parent / fresh.evidence_name(OP)
                    if label.startswith('invalidation'):
                        with mock.patch.object(fresh, '_evidence_write', no_invalidation):
                            case.refused(lambda: case.boot(fault=lambda w: case.swap(root) if w == 'after_created'
                                                           else None), 'bootstrap_substituted')
                        self.assertFalse((ev / 'invalidated.json').exists())
                    else:
                        def crash(w):
                            if w == 'after_created':
                                raise Crash(w)
                        with self.assertRaises(Crash):
                            case.boot(fault=crash)
                    self.assertTrue((ev / 'created.json').is_file())                # provisional evidence retained
                    self.assertTrue(json.loads((ev / 'created.json').read_bytes())['provisional'])
                    case.refused(case.boot, 'bootstrap_state_ambiguous')
                    case.refused(case.recover, 'recovery_state_ambiguous')
                    case.original_intact()
                finally:
                    case.doCleanups()

    def test_stable_creation_writes_no_invalidation(self):
        self.preserved()
        self.boot()
        self.assertFalse((self.parent / fresh.evidence_name(OP) / 'invalidated.json').exists())

    def short_writes(self, nth, mode):
        real, count = os.write, [0]

        def fake(fd, data):
            if len(data) > 500 and 'device_uuid' in bytes(data).decode('ascii', 'ignore'):   # evidence records
                count[0] += 1
                if count[0] == nth:
                    if mode == 'short':
                        return real(fd, bytes(data)[:10])
                    if mode == 'lie':
                        real(fd, bytes(data)[:10])
                        return len(data)
                    if mode == 'zero':
                        return 0
                    raise OSError(28, 'full')
            return real(fd, data)
        return fake

    def test_short_lying_zero_or_failing_evidence_writes_refuse_and_leave_evidence(self):
        for nth, name in ((1, 'intent.json'), (2, 'created.json')):
            for mode in ('lie', 'zero', 'error'):
                with self.subTest(record=name, mode=mode):
                    case = FreshProfileTests('test_second_run_after_success_refuses')
                    case.setUp()
                    try:
                        case.preserved()
                        with mock.patch.object(fresh, '_write', case.short_writes(nth, mode)):
                            case.refused(case.boot, 'bootstrap_write')
                        ev = case.parent / fresh.evidence_name(OP)
                        self.assertTrue((ev / name).exists())                       # partial evidence left intact
                        self.assertEqual((ev / 'created.json').exists(), nth == 2)
                        self.assertEqual(case.target.portable_data.exists(), nth == 2)   # no tree before intent
                        case.refused(case.boot, 'bootstrap_state_ambiguous')
                        case.original_intact()
                    finally:
                        case.doCleanups()

    def test_genuinely_short_writes_are_completed_not_truncated(self):
        self.preserved()
        real = os.write
        with mock.patch.object(fresh, '_write', lambda fd, data: real(fd, bytes(data)[:7])):
            self.assertTrue(self.boot()['created'])
        ev = self.parent / fresh.evidence_name(OP)
        for name in ('intent.json', 'created.json'):
            self.assertEqual(json.loads((ev / name).read_bytes())['operation'], OP)   # complete, parseable
        self.original_intact()

    def vacant(self, case=None):
        case = case or self
        case.preserved()

        def fail(w):
            if w == 'after_intent':
                raise Crash(w)
        with self.assertRaises(Crash):
            case.boot(fault=fail)
        self.assertFalse(case.target.portable_data.exists())
        return case

    def recover(self, **kw):
        return fresh._recover_vacant(self.helper, OP, confirm=kw.pop('confirm', fresh.CONFIRM), **kw)

    def test_vacant_recovery_creates_only_empty_placeholder_then_quarantine_restore_returns_original(self):
        self.vacant()
        result = self.recover()
        self.assertEqual((result['placeholder'], result['created'], result['admission']),
                         (True, False, 'NOT_GRANTED'))
        self.assertEqual(os.listdir(self.target.portable_data), [])
        ev = self.parent / fresh.evidence_name(OP)
        self.assertEqual(sorted(f.name for f in ev.iterdir()), ['intent.json', 'recovery.json'])
        self.assertIn('not an admission', (ev / 'recovery.json').read_text())
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['active'], self.before, self.helper.native)
        self.assertTrue((ev / 'intent.json').is_file())
        self.refused(self.boot, 'bootstrap_state_ambiguous')

    def test_vacant_recovery_needs_the_confirmation_and_refuses_repeats(self):
        self.vacant()
        self.refused(lambda: self.recover(confirm='yes'), 'explicit_gate_required')
        self.assertFalse(self.target.portable_data.exists())
        self.recover()
        self.refused(self.recover, 'recovery_state_ambiguous')

    def test_vacant_recovery_refuses_contradictory_or_unrecognizable_intent(self):
        self.vacant()
        ev = self.parent / fresh.evidence_name(OP)
        raw = (ev / 'intent.json').read_bytes()
        other = NEW_UUID.replace('5', '6').encode()
        cases = {'garbage': b'not json', 'binary': bytes(range(40)), 'wrong uuid': raw.replace(NEW_UUID.encode(), ORIGINAL_UUID.encode()),
                 'wrong head': raw.replace(b'"journal_head":"', b'"journal_head":"0'),
                 'wrong operation': raw.replace(OP.encode(), b'b' * 32),
                 'extra key': raw.replace(b'"version":1', b'"version":1,"x":1'),
                 'wrong note': raw.replace(b'creation evidence', b'something else'),
                 'torn but altered': raw[:70][:55] + b'X' + raw[:70][56:],
                 'torn with wrong head': raw.replace(b'"journal_head":"', b'"journal_head":"0')[:-30],
                 'complete plus junk': raw + b'junk', 'array': b'[]', 'null': b'null',
                 'uuid prefix not hex': b'{"device_uuid":"zz',
                 'hyphen first': b'{"device_uuid":"-', 'hyphen at 3': b'{"device_uuid":"55-',
                 'hyphen at 9': b'{"device_uuid":"55555555x-', 'uppercase': b'{"device_uuid":"5555555A',
                 'extra hyphen late': b'{"device_uuid":"55555555-5555-4555-8555-5555-',
                 'version true': raw.replace(b'"version":1', b'"version":true'),
                 'version 1.0': raw.replace(b'"version":1', b'"version":1.0'),
                 'non canonical': raw.replace(b'{"device_uuid"', b'{ "device_uuid"', 1)}
        for label, data in cases.items():
            with self.subTest(label):
                (ev / 'intent.json').write_bytes(data)
                self.refused(self.recover, 'recovery_intent_invalid')
                self.assertFalse(self.target.portable_data.exists())
                self.assertEqual((ev / 'intent.json').read_bytes(), data)               # evidence untouched
        (ev / 'intent.json').write_bytes(raw)
        (ev / 'extra').write_bytes(b'')
        self.refused(self.recover, 'recovery_state_ambiguous')                          # conflicting evidence
        (ev / 'extra').unlink()
        (ev / 'intent.json').unlink()
        self.refused(self.recover, 'recovery_state_ambiguous')
        shutil.rmtree(ev)
        self.refused(self.recover, 'recovery_intent_missing')
        self.assertFalse(self.target.portable_data.exists())

    def test_valid_complete_intent_with_integer_version_is_accepted(self):
        self.vacant()
        self.recover()
        ev = self.parent / fresh.evidence_name(OP)
        self.assertEqual(json.loads((ev / 'recovery.json').read_bytes())['intent_state'], 'valid')
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        with p.directory(self.parent) as fd:
            p.verify(fd, self.paths['active'], self.before, self.helper.native)

    def test_torn_or_empty_intent_recovers_only_as_untrusted_evidence_then_quarantine_restore(self):
        raw = None
        for cut in (0, 1, 10, 16, 30, 52, 60, 120, 'minus1'):
            with self.subTest(cut=cut):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.vacant()
                    ev = case.parent / fresh.evidence_name(OP)
                    raw = (ev / 'intent.json').read_bytes()
                    torn = raw[:-1] if cut == 'minus1' else raw[:cut]
                    (ev / 'intent.json').write_bytes(torn)
                    case.refused(case.boot, 'bootstrap_state_ambiguous')               # never a silent retry
                    case.refused(lambda: case.recover(confirm='yes'), 'explicit_gate_required')
                    self.assertFalse(case.target.portable_data.exists())
                    result = case.recover()
                    self.assertEqual((result['placeholder'], result['created'], result['admission']),
                                     (True, False, 'NOT_GRANTED'))
                    self.assertEqual((ev / 'intent.json').read_bytes(), torn)           # torn bytes retained unchanged
                    recovery = json.loads((ev / 'recovery.json').read_bytes())
                    self.assertEqual((recovery['intent_state'], recovery['intent_bytes']), ('torn', len(torn)))
                    self.assertFalse((ev / 'created.json').exists())
                    case.refused(case.recover, 'recovery_state_ambiguous')               # repeated recovery
                    case.refused(case.boot, 'bootstrap_state_ambiguous')
                    self.assertEqual(os.listdir(case.target.portable_data), [])
                    self.assertEqual(case.run_phase('quarantine')['phase'], 'parked')
                    self.assertEqual(case.run_phase('restore')['phase'], 'restored')
                    with p.directory(case.parent) as fd:
                        p.verify(fd, case.paths['active'], case.before, case.helper.native)
                    self.assertEqual((ev / 'intent.json').read_bytes(), torn)
                finally:
                    case.doCleanups()

    def test_interrupted_intent_write_leaves_a_recoverable_state(self):
        real = os.write
        for mode in ('error', 'lie'):
            with self.subTest(mode=mode):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.preserved()

                    def fake(fd, data):
                        if len(data) > 500:
                            real(fd, bytes(data)[:45])
                            if mode == 'error':
                                raise OSError(5, 'io')
                            return len(data)
                        return real(fd, data)
                    with mock.patch.object(fresh, '_write', fake):
                        case.refused(case.boot, 'bootstrap_write')
                    self.assertFalse(case.target.portable_data.exists())
                    self.assertEqual(len((case.parent / fresh.evidence_name(OP) / 'intent.json').read_bytes()), 45)
                    for step in (lambda: case.boot(), lambda: case.run_phase('quarantine'), lambda: case.run_phase('restore')):
                        case.refused(step)                                              # stranded as reported
                    case.recover()
                    self.assertEqual(case.run_phase('quarantine')['phase'], 'parked')
                    self.assertEqual(case.run_phase('restore')['phase'], 'restored')
                    with p.directory(case.parent) as fd:
                        p.verify(fd, case.paths['active'], case.before, case.helper.native)
                finally:
                    case.doCleanups()

    def test_vacant_recovery_refuses_created_evidence_wrong_phase_changed_original_and_collision(self):
        self.vacant()
        ev = self.parent / fresh.evidence_name(OP)
        (ev / 'created.json').write_bytes(b'{}')
        self.refused(self.recover, 'recovery_state_ambiguous')
        (ev / 'created.json').unlink()
        victim = next(f for f in (self.parent / self.paths['original']).rglob('*.json') if f.is_file())
        old = victim.read_bytes()
        victim.write_bytes(old + b' ')
        self.refused(self.recover)
        victim.write_bytes(old)
        self.target.portable_data.mkdir()                                            # collision
        self.refused(self.recover, 'recovery_state_ambiguous')
        self.assertEqual(os.listdir(self.target.portable_data), [])
        self.target.portable_data.rmdir()
        self.process.running = True
        self.refused(self.recover)
        self.assertFalse(self.target.portable_data.exists())

    def test_vacant_recovery_refuses_wrong_phase(self):
        self.refused(self.recover)                                                   # no operation at all
        self.preserved()
        self.assertFalse(self.target.portable_data.exists())
        self.refused(self.recover, 'recovery_intent_missing')                        # preserved but no intent

    def test_interrupted_vacant_recovery_is_recoverable_and_never_silently_retried(self):
        for point in ('before_placeholder', 'after_placeholder'):
            with self.subTest(point=point):
                case = FreshProfileTests('test_second_run_after_success_refuses')
                case.setUp()
                try:
                    case.vacant()

                    def fail(w, _p=point):
                        if w == _p:
                            raise Crash(w)
                    with self.assertRaises(Crash):
                        case.recover(fault=fail)
                    ev = case.parent / fresh.evidence_name(OP)
                    self.assertTrue((ev / 'intent.json').is_file())
                    if point == 'before_placeholder':
                        self.assertFalse(case.target.portable_data.exists())
                        case.recover()                                              # nothing had changed: gated rerun
                    else:
                        case.refused(case.recover, 'recovery_state_ambiguous')        # placeholder present, no repeat
                    self.assertEqual(os.listdir(case.target.portable_data), [])
                    self.assertEqual(case.run_phase('quarantine')['phase'], 'parked')
                    self.assertEqual(case.run_phase('restore')['phase'], 'restored')
                    with p.directory(case.parent) as fd:
                        p.verify(fd, case.paths['active'], case.before, case.helper.native)
                finally:
                    case.doCleanups()

    def test_ws_discovery_is_disabled_in_the_xml(self):
        self.preserved()
        self.boot()
        raw = (self.target.portable_data / 'userdata/guisettings.xml').read_text()
        self.assertIn('<setting id="services.wsdiscovery">false</setting>', raw)
        self.assertEqual(len(raw.split('services.wsdiscovery')), 2)
        for name in ('services.zeroconf', 'services.webserver', 'services.esenabled', 'services.esallinterfaces',
                     'services.upnp', 'services.upnpserver', 'services.upnpannounce', 'services.airplay'):
            self.assertIn('<setting id="%s">false</setting>' % name, raw)


if __name__ == '__main__':
    unittest.main()
