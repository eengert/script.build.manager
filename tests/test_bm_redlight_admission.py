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
        with mock.patch.object(bridge, 'production_isolation', return_value=self.helper):
            self.assertEqual(launcher.ProductionOperations(OP, UUID_FRESH).admission(), a)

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
        real = bridge.DisposableAdmission.recheck.__get__(adm)
        with mock.patch.object(bridge.DisposableAdmission, 'recheck',
                               lambda self_, fd: (calls.append(1), real(fd))[1]):
            transfer._stage(self.src, self.target.portable_data / 'userdata', journal, admission=adm, **kw)
        self.assertTrue(calls)                                 # checked before writes
        # same verified identity still admits the launcher after staging; second stage is one-shot
        self.assertIsInstance(adm.launcher_admission(), launcher.Admission)
        with self.assertRaisesRegex(transfer.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            transfer._stage(self.src, self.target.portable_data / 'userdata', Path(self.tmp.name) / 'tj2',
                            admission=adm, **kw)

    # ---- production-equivalent bypass attempts ------------------------------------------------
    def patched(self):
        return mock.patch.object(bridge, 'production_isolation', return_value=self.helper)

    def test_production_launcher_has_no_callback_and_refuses_without_evidence(self):
        import inspect
        self.assertEqual(list(inspect.signature(launcher.ProductionOperations).parameters),
                         ['operation', 'device_uuid', 'build_id', 'overlay_id'])
        self.run_phase('preserve')
        self.fresh_profile()
        ops = launcher.ProductionOperations(OP, '99999999-9999-4999-8999-999999999999')   # wrong uuid
        with self.patched(), mock.patch.object(launcher.subprocess, 'Popen') as popen:
            r = launcher.launch(ops)
        self.assertEqual((r.status, r.code), ('STOP', 'ADMISSION_UNAVAILABLE'))
        popen.assert_not_called()

    @unittest.skipUnless(fixture_base.ARCHIVE.exists() and fixture_base.PIL_XML.exists(), 'pinned inputs unavailable')
    def test_public_stage_verifies_the_profile_itself_and_writes_nothing_when_refused(self):
        journal = Path(self.tmp.name) / 'pj'
        with self.patched():
            before = self.tree_state()
            with self.assertRaises((p.Refusal, bm.HelperError, ValueError, OSError)):
                transfer.stage(self.src, journal, operation=OP, expected_device_uuid=UUID_FRESH)   # not preserved
            self.assertFalse(journal.exists())
            self.run_phase('preserve')
            self.fresh_profile()
            (self.target.portable_data / 'userdata/addon_data/script.build.manager/build-library/registry.json'
             ).write_bytes(tt.EMPTY_REGISTRY)
            with mock.patch.object(transfer, '_kodi_running', return_value=False):
                result = transfer.stage(self.src, journal, operation=OP, expected_device_uuid=UUID_FRESH)
        self.assertEqual(result['policy'], 'sentinel-only')
        del before

    # ---- required relaunch ----------------------------------------------------------------------
    BUILD, OVERLAY, ENTRY = 'bm-item8-authored', 'item8-authored-unauthenticated', 'a' * 64

    def staged_entry(self, lib, build_id, overlay_id, profiles, name='Demo'):
        """Register a REAL entry through the product library API (replacing the placeholder registry)."""
        from resources.lib.build_library import BuildLibrary
        from resources.lib.frozen import CaptureStatus, FrozenBuildManifest
        src = self.parent / ('src-%s' % os.urandom(4).hex())
        pk = src / 'packages' / 'shared'
        pk.mkdir(parents=True)
        raw = {'schema_version': 1, 'build': {'id': build_id, 'version': '1.0.0', 'name': name},
               'addons': [{'addon_id': 'plugin.video.demo', 'state': 'enabled'}],
               'config': {'packages': ['shared'],
                          'managed_settings': [{'addon_id': 'plugin.video.demo', 'keys': ['quality']}],
                          'managed_files': ['userdata/keymaps/demo.xml']},
               'platform_profiles': {'macos': {}},
               'device_profiles': {n: {'extends': 'macos'} for n in profiles},
               'private_overlay': {'type': 'local_file', 'overlay_id': overlay_id, 'required': True}}
        frozen = FrozenBuildManifest(1, build_id, name, '2026-10-06T00:00:00Z', '21.0', 'macos',
                                     CaptureStatus.COMPLETE, (), ('shared',))
        (src / 'manifest.json').write_text(json.dumps(raw))
        (src / 'frozen.json').write_text(frozen.to_json())
        (pk / 'package.json').write_text(json.dumps({
            'schema_version': 1, 'id': 'shared',
            'settings': [{'addon_id': 'plugin.video.demo', 'key': 'quality', 'type': 'string', 'value': 'high'}],
            'files': [{'source': 'keys.xml', 'destination': 'userdata/keymaps/demo.xml'}]}))
        (pk / 'keys.xml').write_bytes(b'<keymap/>')
        reg = lib / 'registry.json'
        if reg.exists() and not (lib / 'library.lock').exists():
            reg.unlink()                                       # the fabricated placeholder is not a registry
        try:
            return BuildLibrary(str(lib)).register(str(src / 'manifest.json'), str(src / 'frozen.json'),
                                                   str(src / 'packages')).entry_id
        finally:
            shutil.rmtree(src, ignore_errors=True)

    def pending(self, **over):
        import resources.lib.frozen_install as fi
        from resources.lib.build_library import (BuildLibrary, LibraryInstallTarget, LibrarySource,
                                                 isolated_library_install_authority)
        profile = over.pop('profile', 'devprofile')
        data = self.target.bm_data_dir
        lib = data / 'build-library'
        entry = self.staged_entry(lib, over.pop('entry_build', self.BUILD), over.pop('entry_overlay', self.OVERLAY),
                                  over.pop('entry_profiles', ('devprofile',)), over.pop('entry_name', 'Demo'))
        self.ENTRY_ID = entry
        fields = dict(transaction_id='11111111-1111-4111-8111-111111111111', build_id=self.BUILD, manifest_path='',
                      device_profile_id=profile, manifest_fingerprint='a' * 64,
                      phase=fi.FrozenInstallPhase.AWAITING_RESTART,
                      originating_kodi_session_id='22222222-2222-4222-8222-222222222222',
                      original_update_policy=fi.AddonUpdatePolicy(1), created_at='2026-12-01T00:00:00Z',
                      updated_at='2026-12-01T00:00:00Z', status_code=bridge.PENDING_STATUS, status_message='m',
                      private_overlay_id=self.OVERLAY, private_overlay_required=True,
                      lifecycle_stage=fi.FrozenLifecycleStage.QUIESCENCE_AWAITING_RESTART,
                      activation_hold_ids=bridge.REDLIGHT_HOLD, activation_hold_released=False,
                      lifecycle_restart_count=1)
        fields.update(over)
        with isolated_library_install_authority(BuildLibrary(str(lib))):
            fields.setdefault('library_target', LibraryInstallTarget(LibrarySource(str(lib), entry), profile))
            tx = fi.FrozenInstallTransaction(**fields)
        (data / 'frozen_install_transaction.json').write_text(json.dumps(tx.to_dict()))

    def relaunch_ops(self, helper=None):
        """A launcher double whose ONLY difference from production is spawn/process access."""
        from tests import test_bm_sandbox_launch as sl
        parent = self

        class Ops(sl.FakeOps):
            def admission(self, prior=None):
                return bridge.launch_admission(
                    parent.helper, OP, UUID_FRESH,
                    prior_identity=None if prior is None else prior.profile_identity,
                    build_id=parent.BUILD, overlay_id=parent.OVERLAY)
        ops = Ops()
        ops.ids[launcher.TARGET_EXE] = launcher.FileId(bridge.PINNED_EXECUTABLE_SHA256, 10, 1, 2, 3)
        return ops, sl

    def first_launch(self):
        self.ready()
        ops, sl = self.relaunch_ops()
        c = sl.Clock()
        r = launcher.launch(ops, clock=c, sleep=c.sleep)
        self.assertEqual(r.status, 'OK', r.code)
        return r

    def relaunch(self, prior):
        ops, sl = self.relaunch_ops()
        c = sl.Clock()
        r = launcher.launch(ops, prior=prior, clock=c, sleep=c.sleep)
        return r, ops

    def test_initial_launch_stays_strict_and_rejects_pending_state(self):
        self.ready()
        self.pending()
        self.refused(lambda: bridge.launch_admission(self.helper, OP, UUID_FRESH))

    def test_genuine_pending_red_light_restart_is_admitted_for_relaunch(self):
        first = self.first_launch()
        self.pending()
        before = self.tree_state()
        r, ops = self.relaunch(first.record)
        self.assertEqual((r.status, r.code), ('OK', 'OK'))
        self.assertEqual(len(ops.spawned), 1)
        self.assertEqual(self.tree_state(), before)            # nothing cleared, released or advanced
        self.assertTrue((self.target.bm_data_dir / 'frozen_install_transaction.json').exists())

    def test_fabricated_prior_record_or_identity_refuses_without_spawn(self):
        first = self.first_launch()
        self.pending()
        for forged in (launcher.LaunchRecord(profile_identity=first.record.profile_identity,
                                             executable_sha256=first.record.executable_sha256),
                       {'profile_identity': first.record.profile_identity}):
            r, ops = self.relaunch(forged)
            self.assertEqual((r.status, r.code), ('STOP', 'RELAUNCH_NOT_ADMITTED'))
            self.assertEqual(ops.spawned, [])

    def stop_without_spawn(self, first):
        r, ops = self.relaunch(first.record)
        self.assertEqual(r.status, 'STOP')
        self.assertEqual(ops.spawned, [])
        return r

    def test_wrong_profile_uuid_or_executable_refuses(self):
        first = self.first_launch()
        self.pending()
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % '33333333-3333-4333-8333-333333333333')
        self.assertEqual(self.stop_without_spawn(first).code, 'ADMISSION_UNAVAILABLE')
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_FRESH)
        ops, sl = self.relaunch_ops()
        ops.ids[launcher.TARGET_EXE] = launcher.FileId('0' * 64, 10, 1, 2, 3)         # wrong executable
        c = sl.Clock()
        r = launcher.launch(ops, prior=first.record, clock=c, sleep=c.sleep)
        self.assertEqual((r.status, r.code), ('STOP', 'ADMISSION_MISMATCH'))
        self.assertEqual(ops.spawned, [])

    def test_substituted_disposable_tree_refuses_relaunch(self):
        first = self.first_launch()
        shutil.rmtree(self.target.portable_data)
        self.fresh_profile()
        self.pending()
        self.assertEqual(self.stop_without_spawn(first).code, 'ADMISSION_UNAVAILABLE')

    def test_corrupt_unrelated_or_unexpected_coordinator_state_refuses(self):
        import resources.lib.frozen_install as fi
        first = self.first_launch()
        data = self.target.bm_data_dir
        cases = {
            'corrupt': lambda: (data / 'frozen_install_transaction.json').write_bytes(b'{"garbage":'),
            'other_build': lambda: self.pending(build_id='some-other-build'),
            'other_hold': lambda: self.pending(activation_hold_ids=('plugin.video.other',)),
            'released_hold': lambda: self.pending(activation_hold_released=True),
            'wrong_phase': lambda: self.pending(phase=fi.FrozenInstallPhase.NEEDS_ATTENTION),
            'wrong_stage': lambda: self.pending(lifecycle_stage=fi.FrozenLifecycleStage.NONE),
            'restart_count': lambda: self.pending(lifecycle_restart_count=2),
            'other_overlay': lambda: self.pending(private_overlay_id='someone-elses-overlay'),
        }
        for name, make in cases.items():
            with self.subTest(name):
                make()
                self.stop_without_spawn(first)
        self.pending()
        for extra in ('restart_transaction.json', 'activation_hold.json', 'create_capture_transaction.json',
                      '.frozen-install.tmp', 'applied-publication.json'):
            with self.subTest(extra):
                target = data / extra if extra != 'applied-publication.json' else data / 'build-library' / extra
                target.write_bytes(b'{}')
                self.stop_without_spawn(first)
                target.unlink()
        (self.target.portable_data / '.bm-stage').mkdir()
        self.stop_without_spawn(first)
        (self.target.portable_data / '.bm-stage').rmdir()
        r, ops = self.relaunch(first.record)                   # control: still admitted when clean
        self.assertEqual(r.status, 'OK')

    def test_original_profile_keeps_strict_guards_during_relaunch(self):
        first = self.first_launch()
        self.pending()
        import fcntl
        lock = self.parent / self.paths['original'] / 'userdata/addon_data/script.build.manager/restart_transaction.lock'
        lock.write_bytes(b'')
        os.chmod(lock, 0o600)
        r, ops = self.relaunch(first.record)                   # modified original: integrity refuses
        self.assertEqual(r.status, 'STOP')
        self.assertEqual(ops.spawned, [])

    def test_logical_device_profile_must_belong_to_the_referenced_staged_entry(self):
        first = self.first_launch()
        data = self.target.bm_data_dir
        self.pending()                                          # control: valid entry + matching profile
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')
        cases = {
            'profile_absent_from_entry': dict(profile='not-in-entry'),
            'profile_belongs_to_another_entry': dict(profile='other-only', entry_profiles=('devprofile',)),
            'malformed_profile': dict(profile='../devprofile'),
            'entry_has_other_build': dict(entry_build='some-other-build'),
            'entry_declares_other_overlay': dict(entry_overlay='someone-elses-overlay'),
        }
        for name, over in cases.items():
            with self.subTest(name):
                shutil.rmtree(data / 'build-library')
                self.pending(**over)
                tx, lib = (data / 'frozen_install_transaction.json').read_bytes(), self.tree_state()
                self.stop_without_spawn(first)
                self.assertEqual((data / 'frozen_install_transaction.json').read_bytes(), tx)
                self.assertEqual(self.tree_state(), lib)
        shutil.rmtree(data / 'build-library')                    # profile exists only on a DIFFERENT entry
        self.pending()
        other = self.staged_entry(data / 'build-library', 'another-build', 'another-overlay', ('only-here',))
        self.assertNotEqual(other, self.ENTRY_ID)
        self.repoint_profile('only-here')
        self.stop_without_spawn(first)

    def repoint_profile(self, profile):
        data = self.target.bm_data_dir
        raw = json.loads((data / 'frozen_install_transaction.json').read_text())
        raw['device_profile_id'] = raw['library_target']['device_profile_id'] = profile
        (data / 'frozen_install_transaction.json').write_text(json.dumps(raw))

    def test_relaunch_still_requires_issued_record_and_unchanged_identity(self):
        first = self.first_launch()
        self.pending()
        forged = launcher.LaunchRecord(profile_identity=first.record.profile_identity,
                                       executable_sha256=first.record.executable_sha256)
        r, ops = self.relaunch(forged)
        self.assertEqual((r.status, r.code, ops.spawned), ('STOP', 'RELAUNCH_NOT_ADMITTED', []))

    def test_documented_launcher_construction_admits_the_pending_relaunch(self):
        first = self.first_launch()
        self.pending()
        ops = launcher.ProductionOperations(OP, UUID_FRESH, self.BUILD, self.OVERLAY)   # as documented
        with mock.patch.object(bridge, 'production_isolation', return_value=self.helper):
            self.assertEqual(ops.admission(first.record).profile_identity, first.record.profile_identity)
        bare = launcher.ProductionOperations(OP, UUID_FRESH)                              # the old documentation
        with mock.patch.object(bridge, 'production_isolation', return_value=self.helper):
            self.refused(lambda: bare.admission(first.record))

    def test_staging_one_shot_marker_is_not_a_pending_state_exception(self):
        first = self.first_launch()
        self.pending()
        (self.target.bm_data_dir / '.bm-transfer-attempted').write_bytes(b'{}')   # ignored by guards, kept
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')


    # ---- restart / completion UX runtime footprint (real production creators, fabricated profile) -------
    UX_SESSION = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    UX_LOCKS = ('kodi_session.lock', 'completion_presentation.lock', 'completion_presentation.claim')

    class _Window:
        def __init__(self): self.properties = {}
        def getProperty(self, key): return self.properties.get(key, '')
        def setProperty(self, key, value): self.properties[key] = value

    def ux_session(self):
        """Kodi's service startup: the REAL session initialization creates ``kodi_session.lock``."""
        from resources.lib.session import get_current_kodi_session_id
        data = self.target.bm_data_dir
        get_current_kodi_session_id(window=self._Window(), token_factory=lambda: self.UX_SESSION,
                                    lock_path=str(data / 'kodi_session.lock'))

    def ux_store(self):
        from resources.lib.completion_presentation import PresentationStore
        return PresentationStore(str(self.target.bm_data_dir))

    def ux_startup_recovery(self):
        """Service startup recovery: the REAL store takes (and so creates) its mutation lock."""
        self.ux_store().recover_reservations(self.UX_SESSION, None, lambda *a: None)

    def ux_install_sequence(self):
        """The supported Install: reserve a result, then release it because a restart is required."""
        from resources.lib.completion_presentation import ResultRecorder
        recorder = ResultRecorder(self.ux_store(), session=lambda: self.UX_SESSION)
        token = recorder.reserve('a' * 64, 'devprofile')
        self.assertTrue(self.ux_store().path.exists())
        recorder.release(token)
        self.assertFalse(self.ux_store().path.exists())          # no result record remains pending

    def ux_present(self):
        """A completion dialog: the REAL presenter's claim creates ``completion_presentation.claim``."""
        with self.ux_store().claim() as owned:
            self.assertTrue(owned)

    def ux_files(self):
        return sorted(n for n in os.listdir(self.target.bm_data_dir)
                      if n.startswith(('kodi_session', 'completion_presentation', '.completion_presentation')))

    def pending_with_first_launch(self):
        first = self.first_launch()
        self.pending()
        return first

    def test_the_real_install_ux_footprint_is_admitted_for_relaunch(self):
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_install_sequence()
        self.assertEqual(self.ux_files(), ['completion_presentation.lock', 'kodi_session.lock'])
        before = self.tree_state()
        r, ops = self.relaunch(first.record)
        self.assertEqual((r.status, r.code), ('OK', 'OK'))
        self.assertEqual(len(ops.spawned), 1)
        self.assertEqual(self.tree_state(), before)              # nothing deleted, released or advanced
        self.assertEqual(self.ux_files(), ['completion_presentation.lock', 'kodi_session.lock'])

    def test_each_product_lock_alone_and_the_presentation_claim_are_admitted_when_safe_and_unheld(self):
        first = self.pending_with_first_launch()
        steps = {'kodi_session.lock': self.ux_session, 'completion_presentation.lock': self.ux_startup_recovery,
                 'completion_presentation.claim': self.ux_present}
        for name, make in steps.items():
            with self.subTest(name):
                make()
                self.assertIn(name, self.ux_files())
                self.assertEqual(self.relaunch(first.record)[0].status, 'OK')
                (self.target.bm_data_dir / name).unlink()           # test hygiene only; admission never deletes
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_present()
        self.assertEqual(self.ux_files(), list(sorted(self.UX_LOCKS)))
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')     # the whole footprint together

    def test_a_held_product_lock_refuses_and_is_admitted_again_once_released(self):
        import fcntl
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_present()
        for name in self.UX_LOCKS:
            with self.subTest(name):
                handle = os.open(self.target.bm_data_dir / name, os.O_RDWR)
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)       # an active writer
                    self.stop_without_spawn(first)
                finally:
                    os.close(handle)
                self.assertEqual(self.relaunch(first.record)[0].status, 'OK')

    def test_unsafe_product_locks_refuse(self):
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_present()
        data = self.target.bm_data_dir
        for name in self.UX_LOCKS:
            lock = data / name
            with self.subTest(name + ' symlink'):
                saved = lock.read_bytes()
                lock.unlink()
                other = data / 'other-target'
                other.write_bytes(b'')
                os.chmod(other, 0o600)
                lock.symlink_to(other)
                self.stop_without_spawn(first)
                lock.unlink()
                other.unlink()
                lock.write_bytes(saved)
                os.chmod(lock, 0o600)
            with self.subTest(name + ' hardlink'):
                alias = data / 'hardlink-alias'
                os.link(lock, alias)
                self.stop_without_spawn(first)
                alias.unlink()
            for mode in (0o666, 0o620, 0o602):
                with self.subTest('%s mode %o' % (name, mode)):
                    os.chmod(lock, mode)
                    self.stop_without_spawn(first)
                    os.chmod(lock, 0o600)
            with self.subTest(name + ' directory'):
                lock.unlink()
                lock.mkdir()
                self.stop_without_spawn(first)
                lock.rmdir()
                lock.write_bytes(b'')
                os.chmod(lock, 0o600)
            with self.subTest(name + ' fifo'):
                lock.unlink()
                os.mkfifo(lock, 0o600)
                self.stop_without_spawn(first)
                lock.unlink()
                lock.write_bytes(b'')
                os.chmod(lock, 0o600)
            with self.subTest(name + ' wrong owner'):
                target_ino = os.stat(lock).st_ino
                real = os.fstat
                def foreign(fd, _real=real, _ino=target_ino):
                    st = _real(fd)
                    if st.st_ino == _ino:
                        values = list(st)
                        values[4] = st.st_uid + 1
                        return os.stat_result(values)
                    return st
                with mock.patch.object(os, 'fstat', foreign):
                    self.stop_without_spawn(first)
            with self.subTest(name + ' identity replaced during the probe'):
                import fcntl
                real_flock = fcntl.flock
                ino = os.stat(lock).st_ino
                def replace_while_probed(fd, op, _real=real_flock, _ino=ino, _lock=lock):
                    result = _real(fd, op)
                    if os.fstat(fd).st_ino == _ino:
                        _lock.unlink()
                        _lock.write_bytes(b'')
                        os.chmod(_lock, 0o600)
                    return result
                with mock.patch.object(p.fcntl, 'flock', replace_while_probed):
                    self.stop_without_spawn(first)
        for name in self.UX_LOCKS:                                   # control: restored safe state admits again
            (data / name).unlink()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_present()
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')

    def test_unknown_lock_like_files_and_result_records_still_refuse(self):
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        data = self.target.bm_data_dir
        for name in ('other.lock', 'completion_presentation.lock.bak', 'kodi_session.lock2', 'session.lock',
                     'completion_presentation.claim2', 'presentation.claim', 'completion_presentation.json',
                     '.completion_presentation.json.0a1b2c3d.tmp', '.completion_presentation.lock.tmp',
                     'Completion_Presentation.json', 'Completion_Presentation.claim'):
            with self.subTest(name):
                path = data / name
                path.write_bytes(b'')
                os.chmod(path, 0o600)
                self.stop_without_spawn(first)
                path.unlink()
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')      # control

    CASE_VARIANTS = ('other.lock', 'other.LOCK', 'other.Lock', 'OTHER.lOcK', 'Other.LOCK',
                     'Restart_Transaction.lock', 'FROZEN_INSTALL_TRANSACTION.LOCK',
                     'Create_Capture_Transaction.Lock', 'Activation_HOLD.x', 'Applied-Publication.JSON',
                     '.STAGE-x', '.Frozen-Install.tmp')

    def hold_lock(self, path):
        import fcntl
        handle = open(path, 'rb')
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle

    def test_unknown_lock_names_refuse_in_every_case_held_or_unheld_at_pending_admission(self):
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        data = self.target.bm_data_dir
        for name in self.CASE_VARIANTS:
            for held in (False, True):
                with self.subTest(name=name, held=held):
                    path = data / name
                    path.write_bytes(b'')
                    os.chmod(path, 0o600)
                    handle = self.hold_lock(path) if held else None
                    try:
                        self.stop_without_spawn(first)
                    finally:
                        if handle:
                            handle.close()
                        path.unlink()
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')      # control

    def test_unknown_lock_names_refuse_in_every_case_held_or_unheld_at_initial_admission(self):
        self.ready()
        data = self.target.bm_data_dir
        for name in self.CASE_VARIANTS:
            for held in (False, True):
                with self.subTest(name=name, held=held):
                    path = data / name
                    path.write_bytes(b'')
                    os.chmod(path, 0o600)
                    handle = self.hold_lock(path) if held else None
                    try:
                        self.refused(lambda: bridge.launch_admission(self.helper, OP, UUID_FRESH))
                    finally:
                        if handle:
                            handle.close()
                        path.unlink()

    def test_admitted_lock_names_remain_exact_and_case_sensitive(self):
        import tools.bm_profile_isolation as iso
        for name in iso.UX_LOCKS:
            self.assertFalse(iso.unexpected_state_name(name) and name not in iso.UX_LOCKS)
            self.assertTrue(iso.unexpected_state_name(name.upper()))
            self.assertTrue(iso.unexpected_state_name(name.title()))
        for name in ('restart_transaction.lock', 'frozen_install_transaction.lock',
                     'create_capture_transaction.lock'):
            self.assertTrue(iso.unexpected_state_name(name.upper()))
        for benign in ('addon.xml', 'settings.xml', 'Thumbnails'):
            self.assertFalse(iso.unexpected_state_name(benign))

    def test_a_pending_result_record_is_not_the_supported_pending_install_state(self):
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_store().add_result('complete')                     # a result awaiting acknowledgement
        self.stop_without_spawn(first)
        self.ux_store().discard()
        self.assertEqual(self.relaunch(first.record)[0].status, 'OK')

    def test_existing_invalid_pending_state_still_refuses_beside_the_ux_footprint(self):
        first = self.pending_with_first_launch()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_install_sequence()
        data = self.target.bm_data_dir
        for extra in ('restart_transaction.json', 'activation_hold.json', 'create_capture_transaction.json',
                      '.frozen-install.tmp'):
            with self.subTest(extra):
                (data / extra).write_bytes(b'{}')
                self.stop_without_spawn(first)
                (data / extra).unlink()
        self.pending(activation_hold_released=True)
        self.stop_without_spawn(first)

    def test_the_initial_clean_admission_still_refuses_any_product_runtime_file(self):
        self.ready()
        data = self.target.bm_data_dir
        for make in (self.ux_session, self.ux_startup_recovery, self.ux_present,
                     lambda: self.ux_store().add_result('complete')):
            make()
            self.refused(lambda: bridge.launch_admission(self.helper, OP, UUID_FRESH))
            for name in self.ux_files():
                (data / name).unlink()
        self.assertTrue(bridge.launch_admission(self.helper, OP, UUID_FRESH))

    def test_the_complete_intended_native_sequence_is_compatible_at_every_boundary(self):
        """Initial admission -> install + exit -> pending admission -> relaunch -> acknowledgement -> exit
        -> quarantine -> AF3 restoration, driven by the real session, presentation and admission code."""
        from resources.lib.completion_presentation import present_pending_result
        first = self.first_launch()                                   # initial admission passed on a clean tree
        self.assertEqual(self.ux_files(), [])                          # nothing of the UX exists before launch
        self.pending()                                                # first run: Install, then graceful Exit Kodi
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_install_sequence()
        second, ops = self.relaunch(first.record)                     # pending-restart admission
        self.assertEqual((second.status, len(ops.spawned)), ('OK', 1))
        store = self.ux_store()                                       # second run: continuation, acknowledgement
        store.begin_continuation()
        store.settle('complete')
        shown = []
        self.assertEqual(present_pending_result(store, text=lambda i: str(i),
                                                ok_dialog=lambda h, b: shown.append(h) or True), 'acknowledged')
        self.assertEqual(len(shown), 1)
        self.assertEqual(self.ux_files(), sorted(self.UX_LOCKS))      # the terminal footprint: three lock carriers
        original_id = tuple(p.identity(os.lstat(self.parent / self.paths['original'])))
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.assertEqual(tuple(p.identity(os.lstat(self.target.portable_data))), original_id)

    def test_the_terminal_ux_footprint_does_not_obstruct_quarantine_and_af3_restoration(self):
        self.ready()
        self.pending()
        self.ux_session()
        self.ux_startup_recovery()
        self.ux_present()
        self.ux_store().add_result('complete')                     # even an unacknowledged record: retained evidence
        (self.target.bm_data_dir / '.completion_presentation.json.deadbeef.tmp').write_bytes(b'')
        original_id = tuple(p.identity(os.lstat(self.parent / self.paths['original'])))
        self.assertEqual(self.run_phase('quarantine')['phase'], 'parked')
        self.assertEqual(self.run_phase('restore')['phase'], 'restored')
        self.assertEqual(tuple(p.identity(os.lstat(self.target.portable_data))), original_id)
        retained = (self.parent / self.helper.paths(OP, quarantine=True)['parked']
                    / 'userdata/addon_data/script.build.manager')
        self.assertTrue((retained / 'kodi_session.lock').exists())             # evidence retained, never deleted
        self.assertTrue((retained / 'completion_presentation.json').exists())

    # ---- consumers ---------------------------------------------------------------------------
    def test_launcher_refuses_when_the_provider_fails(self):
        self.ready()
        (self.target.bm_data_dir / 'activation_hold.json').write_bytes(b'{}')   # evidence no longer clean
        ops = launcher.ProductionOperations(OP, UUID_FRESH)
        with mock.patch.object(launcher.subprocess, 'Popen') as popen, \
                mock.patch.object(bridge, 'production_isolation', return_value=self.helper):
            r = launcher.launch(ops)
        self.assertEqual((r.status, r.code), ('STOP', 'ADMISSION_UNAVAILABLE'))
        popen.assert_not_called()


class PostStageAdmissionTests(unittest.TestCase):
    """Admission of a fresh profile that holds the pinned, Git-verified Build Manager installation,
    whose files legitimately coincide with the preserved original (which already held Build Manager)."""

    @classmethod
    def setUpClass(cls):
        from tests import test_bm_test_app as tba
        cls.tba = tba
        tba.setUpModule()

    @classmethod
    def tearDownClass(cls):
        cls.tba.tearDownModule()

    fabricate = iso.IsolationTests.fabricate
    run_phase = iso.IsolationTests.run_phase

    def stage(self, services, evidence, **kw):
        return bm.run_stage(services, candidate_id=self.tba.FIXTURE.good, config={'adapter': dict(self.tba.ADAPTER_VALUES), 'rpc': {}},
                            repo=self.tba.FIXTURE.repo, evidence_dir=evidence, dry_run=False, **kw)

    def setUp(self):
        iso.IsolationTests.setUp(self)
        self.scratch = Path(self.tmp.name) / 'scratch'
        self.scratch.mkdir()
        self.services = self.tba.make_services(self.target, process_lister=self.process, tmp_root=self.scratch)
        self.helper = p.Isolation(self.services, scratch=True)
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_ORIGINAL)
        ev1 = Path(self.tmp.name) / 'ev1'
        ev1.mkdir()
        self.stage(self.services, ev1)                          # the original already holds Build Manager
        self.seed_original()
        with p.directory(self.parent) as fd:
            self.before = p.snapshot(fd, self.paths['active'], self.helper.native)
        self.run_phase('preserve')
        root = self.target.portable_data
        root.mkdir()
        (root / 'userdata/addon_data/script.build.manager/build-library').mkdir(parents=True)
        (root / 'userdata/addon_data/script.build.manager/build-library/registry.json').write_text('{"e":[]}')
        (root / 'userdata/guisettings.xml').write_text(GUI % UUID_FRESH)
        ev2 = Path(self.tmp.name) / 'ev2'
        ev2.mkdir()
        result = self.stage(self.services, ev2, create_addons_dir=True)
        self.manifest = Path(result['evidence']['manifest_path'])
        pin = dict(commit=self.tba.FIXTURE.good,
                   manifest_sha256=bm.sha256_hex(self.manifest.read_bytes()), manifest_path=str(self.manifest))
        for patcher in (mock.patch.object(bridge, 'POST_STAGE_PIN', pin),
                        mock.patch.object(bridge, 'POST_STAGE_REPO', self.tba.FIXTURE.repo)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def seed_original(self):
        """Hook: extra files of the original before it is preserved (none by default)."""

    def admit(self):
        return bridge.admit(self.helper, OP, expected_device_uuid=UUID_FRESH)

    def refused(self, code=None):
        with self.assertRaises(p.Refusal) as ctx:
            self.admit()
        if code:
            self.assertRegex(str(ctx.exception), code)

    def tree_state(self):
        with p.directory(self.parent) as fd:
            return {n: p.snapshot(fd, n, self.helper.native)
                    for n in (self.paths['active'], self.paths['original']) if p.exists(fd, n)}

    def addons(self):
        return self.target.portable_data / 'addons'

    def test_installed_profile_is_admitted_and_the_verifier_writes_nothing(self):
        before = self.tree_state()
        adm = self.admit()
        self.assertIsInstance(adm.launcher_admission(), launcher.Admission)
        self.assertEqual(self.tree_state(), before)

    def test_production_launcher_route_obtains_the_post_stage_admission(self):
        with mock.patch.object(bridge, 'production_isolation', return_value=self.helper):
            ops = launcher.ProductionOperations(OP, UUID_FRESH)
            adm = ops.admission()
            self.assertIsInstance(adm, launcher.Admission)
            exe = launcher.FileId(bridge.PINNED_EXECUTABLE_SHA256, 1, 1, 1, 1)
            spawned = []
            with mock.patch.object(ops, 'file_id', return_value=exe), \
                    mock.patch.object(ops, 'preflight_stopped'), \
                    mock.patch.object(ops, 'spawn', side_effect=lambda argv: spawned.append(argv) or (_ for _ in ()).throw(OSError())):
                result = launcher.launch(ops)
        self.assertEqual(result.code, 'SPAWN_FAILED')            # past admission; nothing was launched
        self.assertEqual(len(spawned), 1)

    def test_clone_of_af3_with_a_changed_uuid_is_still_refused(self):
        shutil.rmtree(self.target.portable_data)
        shutil.copytree(self.parent / self.paths['original'], self.target.portable_data, symlinks=True)
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_FRESH)
        self.refused('carried_over')

    def test_overlapping_af3_file_outside_the_verified_trees_is_refused(self):
        src = self.parent / self.paths['original'] / 'userdata/addon_data/script.build.manager/build-library/selection.json'
        shutil.copy(src, self.target.portable_data / 'userdata/addon_data/script.build.manager/build-library/selection.json')
        self.refused('carried_over')

    def test_tampered_missing_extra_or_symlinked_installed_files_are_refused(self):
        bmdir = self.addons() / bm.BUILD_MANAGER_ID
        victim = sorted(f for f in bmdir.rglob('*') if f.is_file())[0]
        original = victim.read_bytes()
        cases = {}
        def tamper(): victim.write_bytes(original + b'x')
        def missing(): victim.unlink()
        def extra(): (bmdir / 'extra.txt').write_bytes(b'e')
        def link(): os.symlink('/etc/hosts', bmdir / 'link')
        def extra_driver(): (self.addons() / bm.DRIVER_ID / 'extra.py').write_bytes(b'e')
        for label, mutate in (('tamper', tamper), ('missing', missing), ('extra', extra),
                              ('symlink', link), ('extra driver', extra_driver)):
            mutate()
            with self.subTest(label):
                self.refused('post_stage|carried|unsupported_node')
            for extra_path in (bmdir / 'extra.txt', bmdir / 'link', self.addons() / bm.DRIVER_ID / 'extra.py'):
                if os.path.lexists(extra_path):
                    os.unlink(extra_path)
            victim.write_bytes(original)
        self.admit()                                               # restored: admitted again

    def _cache_cases(self):
        bmdir, drv = self.addons() / bm.BUILD_MANAGER_ID, self.addons() / bm.DRIVER_ID
        def pyc(root):
            (root / '__pycache__').mkdir(exist_ok=True)
            (root / '__pycache__' / 'x.cpython-310.pyc').write_bytes(b'unmanifested')
        return {
            'build manager pyc': [lambda: pyc(bmdir)],
            'driver pyc': [lambda: pyc(drv)],
            'empty pycache build manager': [lambda: (bmdir / '__pycache__').mkdir()],
            'empty pycache driver': [lambda: (drv / '__pycache__').mkdir()],
            'both': [lambda: pyc(bmdir), lambda: pyc(drv)],
        }

    def test_ignored_python_caches_refuse_post_stage_admission_and_are_never_removed(self):
        for label, mutations in self._cache_cases().items():
            for mutate in mutations:
                mutate()
            before = self.tree_state()
            with self.subTest(label):
                self.refused('post_stage_cache_present')
                self.assertEqual(self.tree_state(), before)       # never cleaned or normalized
            for root in (self.addons() / bm.BUILD_MANAGER_ID, self.addons() / bm.DRIVER_ID):
                shutil.rmtree(root / '__pycache__', ignore_errors=True)
        self.admit()                                               # exact staged trees, no caches: admitted

    def test_missing_or_malformed_cache_counters_fail_closed(self):
        from tools import bm_test_app as app
        real = app.verify_installed
        def variant(mutate):
            def patched(*a, **k):
                report = real(*a, **k)
                mutate(report['trees'])
                return report
            return patched
        cases = {
            'missing counter': lambda t: t[bm.BUILD_MANAGER_ID].pop('ignored_pyc_files'),
            'missing tree': lambda t: t.pop(bm.DRIVER_ID),
            'non-int': lambda t: t[bm.DRIVER_ID].__setitem__('ignored_pycache_dirs', '0'),
            'bool': lambda t: t[bm.DRIVER_ID].__setitem__('ignored_pycache_dirs', False),
            'none': lambda t: t[bm.BUILD_MANAGER_ID].__setitem__('ignored_pycache_dirs', None),
            'nonzero': lambda t: t[bm.BUILD_MANAGER_ID].__setitem__('ignored_pyc_files', 1),
        }
        for label, mutate in cases.items():
            with self.subTest(label), mock.patch.object(app, 'verify_installed', variant(mutate)):
                self.refused('post_stage_cache_present')

    def test_ordinary_verify_installed_still_ignores_caches_and_reports_counts(self):
        from tools import bm_test_app as app
        (self.addons() / bm.BUILD_MANAGER_ID / '__pycache__').mkdir()
        (self.addons() / bm.BUILD_MANAGER_ID / '__pycache__' / 'x.pyc').write_bytes(b'c')
        manifest, _ = app.load_manifest(str(self.manifest), self.services)
        report = app.verify_installed(self.services, manifest, git_repo=self.tba.FIXTURE.repo)
        self.assertTrue(report['installed_equals_candidate'])
        tree = report['trees'][bm.BUILD_MANAGER_ID]
        self.assertEqual((tree['ignored_pycache_dirs'], tree['ignored_pyc_files']), (1, 1))

    def test_production_launcher_rejects_a_cache_bearing_profile_without_spawning(self):
        (self.addons() / bm.DRIVER_ID / '__pycache__').mkdir()
        with mock.patch.object(bridge, 'production_isolation', return_value=self.helper):
            ops = launcher.ProductionOperations(OP, UUID_FRESH)
            with mock.patch.object(ops, 'spawn', side_effect=AssertionError('spawned')):
                result = launcher.launch(ops)
        self.assertEqual((result.status, result.code), ('STOP', 'ADMISSION_UNAVAILABLE'))

    def test_wrong_candidate_manifest_or_untrusted_evidence_is_refused(self):
        pin = dict(bridge.POST_STAGE_PIN)
        for label, change in (('commit', {'commit': '0' * 40}), ('manifest hash', {'manifest_sha256': '0' * 64}),
                              ('missing manifest', {'manifest_path': str(self.manifest) + '.absent'})):
            with self.subTest(label), mock.patch.object(bridge, 'POST_STAGE_PIN', dict(pin, **change)):
                self.refused('post_stage')
        forged = self.manifest.with_name('forged.json')            # altered manifest, even self-consistent
        forged.write_bytes(self.manifest.read_bytes() + b'\n')
        with mock.patch.object(bridge, 'POST_STAGE_PIN', dict(pin, manifest_path=str(forged))):
            self.refused('post_stage')
        (self.target.portable_data / '.bm-disposable-profile.json').write_text('{"forged":true}')
        self.admit()                                               # a self-written marker is neither authority nor harm


if __name__ == '__main__':
    unittest.main()


class FixtureArtifactOverlapTests(PostStageAdmissionTests):
    """The six pinned public fixture ZIPs may coincide with the preserved original; nothing else may.

    The allowance is about disjointness only; package integrity is authenticated by the transfer."""

    ART = 'userdata/addon_data/script.build.manager/frozen-artifacts/artifacts/'
    UNPINNED = __import__('hashlib').sha256(b'PK not a pinned package').hexdigest()     # valid name, not a fixture pin

    def setUp(self):
        self.blobs = {'pkg.%d' % i: b'PK public fixture package %d' % i for i in range(6)}
        self.pins = {aid: ('1.0.%d' % i, bridge.p.digest and __import__('hashlib').sha256(b).hexdigest())
                     for i, (aid, b) in enumerate(self.blobs.items())}
        patcher = mock.patch.dict(fixture_base.PACKAGES, self.pins, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def sha(self, aid):
        return self.pins[aid][1]

    def put(self, root, rel, data):
        path = Path(root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def seed_original(self):
        root = self.target.portable_data                        # still the original here
        for aid, data in self.blobs.items():
            self.put(root, self.ART + self.sha(aid) + '.zip', data)
            self.put(root, self.ART + self.sha(aid) + '.json', b'{"sidecar":true}')
        self.put(root, 'userdata/addon_data/plugin.video.redlight/settings.xml', b'<settings>af3-private</settings>')
        self.put(root, 'userdata/addon_data/skin.estuary/settings.xml', b'<settings>af3-skin</settings>')
        self.put(root, 'addons/packages/unrelated.zip', self.blobs['pkg.0'])
        self.put(root, self.ART + self.UNPINNED + '.zip', b'PK not a pinned package')

    def install(self, aids=None, **extra):
        root = self.target.portable_data
        for aid in (aids if aids is not None else self.blobs):
            self.put(root, self.ART + self.sha(aid) + '.zip', self.blobs[aid])
        for rel, data in extra.items():
            self.put(root, rel.replace('__', '/'), data)

    def test_current_revision_refused_exact_pinned_zip_overlap_before_the_allowance(self):
        self.install()
        with mock.patch.object(bridge, '_fixture_artifact_files', return_value={}):
            self.refused('carried_over')                          # the reported blocker, reproduced

    def test_every_exact_pinned_public_zip_overlap_is_admitted_and_nothing_is_written(self):
        self.install()
        before = self.tree_state()
        adm = self.admit()
        adm.verify_full()
        self.assertIsInstance(adm.launcher_admission(), launcher.Admission)
        self.assertEqual(self.tree_state(), before)

    def test_each_pinned_zip_is_admitted_on_its_own(self):
        for aid in self.blobs:
            with self.subTest(aid):
                root = self.target.portable_data
                for other in self.blobs:
                    (root / (self.ART + self.sha(other) + '.zip')).unlink(missing_ok=True)
                self.install([aid])
                self.admit().verify_full()

    def test_no_overlap_means_clean_admission_is_unchanged(self):
        self.admit().verify_full()

    def refuse_with(self, label, mutate, code='carried_over'):
        self.install()
        mutate()
        with self.subTest(label):
            self.refused(code)

    def test_af3_configuration_credentials_and_library_state_still_refuse(self):
        root = self.target.portable_data
        orig = self.parent / self.paths['original']
        for rel in ('userdata/addon_data/plugin.video.redlight/settings.xml', 'userdata/addon_data/skin.estuary/settings.xml',
                    'userdata/addon_data/script.build.manager/build-library/selection.json',
                    'userdata/addon_data/script.build.manager/build-library/applied.json',
                    'userdata/addon_data/script.build.manager/private_overlays/fixture-overlay.json'):
            with self.subTest(rel):
                self.install()
                self.put(root, rel, (orig / rel).read_bytes())
                self.refused('carried_over')
                (root / rel).unlink()
        self.install(); self.admit()                              # restored: admitted again

    def test_pinned_zip_at_unrelated_or_nested_location_still_refuses(self):
        root = self.target.portable_data
        for rel, data in (('addons/packages/unrelated.zip', self.blobs['pkg.0']),):
            with self.subTest(rel):
                self.install()
                self.put(root, rel, data)
                self.refused('carried_over')
                (root / rel).unlink()

    def test_non_pinned_digest_zip_at_the_canonical_directory_refuses(self):
        self.install()
        self.put(self.target.portable_data, self.ART + self.UNPINNED + '.zip', b'PK not a pinned package')
        self.refused('carried_over')

    def test_a_pinned_path_holding_other_bytes_gets_no_exception(self):
        # The original holds the genuine bytes. Other bytes at the pinned name do not overlap AF3, so the
        # allowance is not used; and a non-pinned AF3-identical file next to it still refuses.
        self.install([a for a in self.blobs if a != 'pkg.2'])
        self.put(self.target.portable_data, self.ART + self.sha('pkg.2') + '.zip', b'forged other bytes')
        self.admit().verify_full()
        table = bridge._fixture_artifact_files()
        key = p.digest(('/' + self.ART + self.sha('pkg.2') + '.zip').encode())
        self.assertEqual(table[key], self.sha('pkg.2'))
        self.assertNotEqual(__import__('hashlib').sha256(b'forged other bytes').hexdigest(), table[key])
        self.put(self.target.portable_data, self.ART + self.UNPINNED + '.zip', b'PK not a pinned package')
        self.refused('carried_over')

    def test_json_sidecars_and_other_extensions_are_not_exempt(self):
        root = self.target.portable_data
        for rel in (self.ART + self.sha('pkg.0') + '.json', self.ART + self.sha('pkg.5') + '.json'):
            with self.subTest(rel):
                self.install()
                self.put(root, rel, b'{"sidecar":true}')
                self.refused('carried_over')
                (root / rel).unlink()

    def test_symlinked_or_unsafe_entries_remain_refused(self):
        self.install()
        victim = self.target.portable_data / (self.ART + self.sha('pkg.3') + '.zip')
        victim.unlink()
        os.symlink('/etc/hosts', victim)
        self.refused()

    def test_allowance_needs_the_verified_pinned_installation(self):
        self.install()
        shutil.rmtree(self.addons() / bm.BUILD_MANAGER_ID)
        self.refused()
        shutil.rmtree(self.addons() / bm.DRIVER_ID)                    # no installation at all: no allowance
        self.refused('carried_over')

    def test_tampered_pin_or_cache_still_refuses_with_valid_zips(self):
        self.install()
        bmdir = self.addons() / bm.BUILD_MANAGER_ID
        victim = sorted(f for f in bmdir.rglob('*') if f.is_file())[0]
        original = victim.read_bytes()
        victim.write_bytes(original + b'x')
        self.refused('post_stage|carried')
        victim.write_bytes(original)
        cache = bmdir / '__pycache__'
        cache.mkdir()
        (cache / 'x.cpython-311.pyc').write_bytes(b'c')
        self.refused('post_stage_cache_present')

    def test_copied_af3_profile_and_mixed_valid_and_copied_files_refuse(self):
        self.install()
        self.put(self.target.portable_data, 'userdata/addon_data/plugin.video.redlight/settings.xml',
                 b'<settings>af3-private</settings>')
        self.refused('carried_over')
        shutil.rmtree(self.target.portable_data)
        shutil.copytree(self.parent / self.paths['original'], self.target.portable_data, symlinks=True)
        (self.target.portable_data / 'userdata/guisettings.xml').write_text(GUI % UUID_FRESH)
        self.refused('carried_over')

    def test_markers_and_caller_assertions_grant_no_exception(self):
        self.install()
        self.put(self.target.portable_data, 'userdata/addon_data/script.build.manager/.bm-transfer-attempted',
                 b'{"approved": true, "pinned": ["unpinned.zip"]}')
        self.put(self.target.portable_data, self.ART + self.UNPINNED + '.zip', b'PK not a pinned package')
        self.refused('carried_over')

    def test_allowance_table_is_exactly_the_six_pinned_canonical_zip_paths(self):
        table = bridge._fixture_artifact_files()
        self.assertEqual(len(table), 6)
        want = {p.digest(('/' + self.ART + self.sha(a) + '.zip').encode()): self.sha(a) for a in self.blobs}
        self.assertEqual(table, want)


for _name in [n for n in dir(PostStageAdmissionTests) if n.startswith('test_')]:
    setattr(FixtureArtifactOverlapTests, _name, None)        # inherit the fixture, not the parent's tests


class AlteredOriginalArtifactTests(FixtureArtifactOverlapTests):
    """The original holds other bytes under a pinned name: copying them is AF3 content, not the pinned package."""
    ALTERED = b'altered AF3 bytes under a pinned name'

    def seed_original(self):
        super().seed_original()
        self.put(self.target.portable_data, self.ART + self.sha('pkg.5') + '.zip', self.ALTERED)

    def test_copying_altered_af3_bytes_under_a_pinned_name_refuses(self):
        self.install([a for a in self.blobs if a != 'pkg.5'])
        self.put(self.target.portable_data, self.ART + self.sha('pkg.5') + '.zip', self.ALTERED)
        self.refused('carried_over')
        self.put(self.target.portable_data, self.ART + self.sha('pkg.5') + '.zip', self.blobs['pkg.5'])
        self.admit().verify_full()                                   # the genuine pinned bytes are fine


for _name in [n for n in dir(FixtureArtifactOverlapTests) if n.startswith('test_')
              and n != 'test_copying_altered_af3_bytes_under_a_pinned_name_refuses']:
    setattr(AlteredOriginalArtifactTests, _name, None)
