"""Fabricated-profile tests for the fresh-profile bootstrap. No Kodi, no real profile."""
import json
import os
import shutil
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
                        case.target.portable_data.mkdir()                            # documented manual step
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


if __name__ == '__main__':
    unittest.main()
