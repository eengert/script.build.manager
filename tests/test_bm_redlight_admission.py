"""Fabricated-profile tests for the minimum Red Light admission bridge. No Kodi, no real profile."""
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from tests import test_item8_transfer as tt
from tools import bm_item8_fixture as fixture_base
from tools import bm_item8_transfer as transfer

from tools import bm_profile_isolation as p
from tools import bm_redlight_admission as bridge
from tools import bm_sandbox_launch as launcher
from tests import test_bm_profile_isolation as iso

OP, bm = iso.OP, iso.bm

UUID_ORIGINAL = '11111111-1111-4111-8111-111111111111'
UUID_FRESH = '22222222-2222-4222-8222-222222222222'
GUI = '<settings version="2"><setting id="services.deviceuuid">%s</setting></settings>'


class BridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = None
        if fixture_base.ARCHIVE.exists() and fixture_base.PIL_XML.exists():
            cls.src = Path('/private/tmp/bm-item8-bridge-%s' % os.urandom(6).hex())
            fixture_base.prepare(archive=fixture_base.ARCHIVE, pil_xml=fixture_base.PIL_XML, output=cls.src)

    @classmethod
    def tearDownClass(cls):
        if cls.src:
            shutil.rmtree(cls.src, ignore_errors=True)

    fabricate = iso.IsolationTests.fabricate
    run_phase = iso.IsolationTests.run_phase

    def setUp(self):                                           # noqa: F811 (extend the shared fixture)
        iso.IsolationTests.setUp(self)
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_ORIGINAL)
        with p.directory(self.parent) as fd:                   # original evidence must include the uuid file
            self.before = p.snapshot(fd, self.paths['active'], self.helper.native)

    def fresh_profile(self, uuid=UUID_FRESH):
        root = self.target.portable_data
        (root / 'userdata/addon_data/script.build.manager/build-library').mkdir(parents=True)
        (root / 'userdata/addon_data/script.build.manager/build-library/registry.json').write_text('{"e":[]}')
        (root / 'userdata/guisettings.xml').write_text(GUI % uuid)

    def ready(self):
        self.run_phase('preserve')
        self.fresh_profile()
        return bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH)

    def refused(self, fn, code=None):
        with self.assertRaises((p.Refusal, bm.HelperError, ValueError)) as ctx:
            fn()
        if code:
            self.assertRegex(str(ctx.exception), code)

    def tree_state(self):
        with p.directory(self.parent) as fd:
            return {n: p.snapshot(fd, n, self.helper.native)
                    for n in (self.paths['active'], self.paths['original']) if p.exists(fd, n)}

    # ---- valid admission ------------------------------------------------------------------
    def test_valid_admission_binds_staging_and_launch_to_one_identity(self):
        adm = self.ready()
        before = self.tree_state()
        with p.directory(self.target.portable_data.parent) as fd:
            portable = os.open(self.paths['active'], p.DIR, dir_fd=fd)
        try:
            adm.recheck(portable)
        finally:
            os.close(portable)
        a = adm.launcher_admission()
        self.assertIsInstance(a, launcher.Admission)
        self.assertEqual((a.policy_sha256, a.executable_sha256),
                         (launcher.PINNED_POLICY_SHA256, bridge.PINNED_EXECUTABLE_SHA256))
        self.assertEqual(a, adm.launcher_admission())          # same identity every time
        self.assertEqual(self.tree_state(), before)            # the bridge writes nothing
        self.assertEqual(launcher.ProductionOperations(adm.launcher_admission).admission(), a)
        self.assertIsNone(launcher.ProductionOperations().admission())

    # ---- false admission --------------------------------------------------------------------
    def test_no_preserved_operation_or_wrong_phase_is_refused(self):
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH))
        self.run_phase('preserve')
        self.fresh_profile()
        self.run_phase('park')
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH), 'phase|identity')

    def test_clone_of_the_original_is_refused_as_carrying_af3_content(self):
        self.run_phase('preserve')
        shutil.copytree(self.parent / self.paths['original'], self.target.portable_data, symlinks=True)
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_FRESH)
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH),
                     'carried_over')

    def test_caller_assertions_cannot_substitute_for_evidence(self):
        self.run_phase('preserve')
        self.fresh_profile()
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_ORIGINAL), 'uuid')
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=''))
        # a self-written transfer marker is not authority for the bridge
        (self.target.portable_data / '.bm-disposable-profile.json').write_text('{"forged":true}')
        self.assertIsNotNone(bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH))
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_ORIGINAL)
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_ORIGINAL), 'uuid|carried_over')

    def test_dirty_or_running_or_symlinked_disposable_is_refused(self):
        self.run_phase('preserve')
        self.fresh_profile()
        hold = self.target.bm_data_dir / 'activation_hold.json'
        hold.write_bytes(b'{}')
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH), 'transaction')
        hold.unlink()
        self.process.running = True
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH))
        self.process.running = False
        link = self.target.portable_data / 'userdata/link'
        link.symlink_to('/nonexistent')
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH))

    # ---- substituted identities and stale records ---------------------------------------------
    def test_substituted_active_tree_is_refused_at_every_use(self):
        adm = self.ready()
        shutil.rmtree(self.target.portable_data)
        self.fresh_profile()                                    # same content, new identity
        self.refused(adm.verify_full, 'identity')
        self.refused(adm.launcher_admission, 'identity')
        with p.directory(self.parent) as fd:
            portable = os.open(self.paths['active'], p.DIR, dir_fd=fd)
        try:
            self.refused(lambda: adm.recheck(portable), 'identity')
        finally:
            os.close(portable)

    def test_substituted_or_modified_original_is_refused(self):
        adm = self.ready()
        orig = self.parent / self.paths['original']
        victim = next(f for f in orig.rglob('*.json') if f.is_file())
        victim.write_bytes(victim.read_bytes() + b' ')
        self.refused(adm.launcher_admission, 'integrity|difference')
        victim.write_bytes(victim.read_bytes()[:-1])

    def test_stale_admission_after_the_journal_advances_is_refused(self):
        adm = self.ready()
        self.run_phase('park')                                  # journal moves on
        self.refused(adm.verify_full, 'phase|stale|identity')
        self.refused(adm.launcher_admission)

    def test_interrupted_or_torn_journal_state_is_refused(self):
        adm = self.ready()
        record = self.parent / self.paths['record']
        torn = record / ('%03d.json' % len(list(record.glob('*.json'))))
        torn.write_bytes(b'{"bundle":"zz')
        os.chmod(torn, 0o600)
        self.refused(adm.verify_full)
        self.refused(lambda: bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH))

    @unittest.skipUnless(fixture_base.ARCHIVE.exists() and fixture_base.PIL_XML.exists(), 'pinned inputs unavailable')
    def test_one_admission_authorizes_staging_then_launch_and_staging_stays_one_shot(self):
        adm = self.ready()
        reg = self.target.portable_data / 'userdata/addon_data/script.build.manager/build-library/registry.json'
        reg.write_bytes(tt.EMPTY_REGISTRY)
        journal = Path(self.tmp.name) / 'tj'
        kw = dict(expected_device_uuid=UUID_FRESH, isolated_root=self.target.portable_data,
                  process_probe=lambda: False)
        # no admission on the real-style path: refused (a marker is never accepted there)
        # (isolated roots still accept the offline marker; production passes isolated_root=None)
        calls = []
        real = adm.recheck
        adm_spy = mock.Mock(wraps=adm)
        adm_spy.recheck = lambda fd: (calls.append(1), real(fd))[1]
        transfer.stage(self.src, self.target.portable_data / 'userdata', journal, admission=adm_spy, **kw)
        self.assertTrue(calls)                                 # checked before writes
        # same verified identity still admits the launcher after staging; second stage is one-shot
        self.assertIsInstance(adm.launcher_admission(), launcher.Admission)
        with self.assertRaisesRegex(transfer.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            transfer.stage(self.src, self.target.portable_data / 'userdata', Path(self.tmp.name) / 'tj2',
                           admission=adm_spy, **kw)

    # ---- consumers ---------------------------------------------------------------------------
    def test_launcher_refuses_when_the_provider_fails(self):
        adm = self.ready()
        shutil.rmtree(self.target.portable_data)
        self.fresh_profile()
        ops = launcher.ProductionOperations(adm.launcher_admission)
        with mock.patch.object(launcher.subprocess, 'Popen') as popen:
            r = launcher.launch(ops)
        self.assertEqual((r.status, r.code), ('STOP', 'ADMISSION_UNAVAILABLE'))
        popen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
