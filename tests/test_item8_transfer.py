"""Offline tests for tools/bm_item8_transfer.py on isolated disposable directories only."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from resources.lib.build_library import BuildLibrary
from resources.lib.private_overlay import PrivateOverlayStore
from tools import bm_item8_fixture as base
from tools import bm_item8_fixture_variant as variant
from tools import bm_item8_transfer as t

UUID = '00000000-1111-4222-8333-444444444444'
EMPTY_REGISTRY = b'{"schema_version":1,"entries":{}}'
SELECTION = b'{"opaque":"selection-bytes"}'
APPLIED = b'{"opaque":"applied-bytes"}'
PUBLICATION = b'{"opaque":"publication-bytes"}'


@unittest.skipUnless(base.ARCHIVE.exists() and base.PIL_XML.exists(), 'pinned inputs unavailable')
class TransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.names = []
        cls.base_src = cls._prepare(base.prepare)
        cls.var_src = cls._prepare(variant.prepare)

    @classmethod
    def _prepare(cls, fn):
        out = Path('/private/tmp/bm-item8-test-%s' % os.urandom(6).hex())
        cls.names.append(out)
        fn(archive=base.ARCHIVE, pil_xml=base.PIL_XML, output=out)
        return out

    @classmethod
    def tearDownClass(cls):
        for p in cls.names:
            shutil.rmtree(p, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.portable = self.tmp / 'portable_data'
        self.user = self.portable / 'userdata'
        lib = self.user / 'addon_data' / t.ADDON / 'build-library'
        lib.mkdir(parents=True)
        (lib / 'registry.json').write_bytes(EMPTY_REGISTRY)
        (lib / 'selection.json').write_bytes(SELECTION)
        (lib / 'applied.json').write_bytes(APPLIED)
        (lib / 'applied-publication.json').write_bytes(PUBLICATION)
        (self.user / 'guisettings.xml').write_text(
            '<settings><setting id="services.deviceuuid">%s</setting></settings>' % UUID)
        (self.portable / t.DISPOSABLE_MARKER).write_text('{}')
        self.lib = lib
        self.kw = dict(expected_device_uuid=UUID, isolated_root=self.portable, process_probe=lambda: False)

    def stage(self, src=None, name='j', **extra):
        kw = dict(self.kw, **extra)
        return t.stage(src or self.base_src, self.user, self.tmp / name, **kw)

    def tree(self):
        return {str(p.relative_to(self.user)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.user.rglob('*')) if p.is_file()}

    def copy_src(self, src):
        dst = Path('/private/tmp/bm-item8-test-%s' % os.urandom(6).hex())
        shutil.copytree(src, dst)
        self.addCleanup(shutil.rmtree, dst, ignore_errors=True)
        return dst

    # ---- success and preservation ------------------------------------------------
    def test_stage_registers_entry_overlay_and_artifacts_and_preserves_protected_state(self):
        result = self.stage()
        self.assertEqual(result['policy'], 'sentinel-only')
        entries = BuildLibrary(str(self.lib)).list_builds()
        self.assertEqual([e.build_id for e in entries], [base.BUILD])
        self.assertTrue((PrivateOverlayStore(self.user).directory / (base.OVERLAY + '.json')).is_file())
        for name, data in (('selection.json', SELECTION), ('applied.json', APPLIED),
                           ('applied-publication.json', PUBLICATION)):
            self.assertEqual((self.lib / name).read_bytes(), data)
        self.assertEqual(t.verify_staged(self.tmp / 'j', self.user), [])

    def test_journal_and_results_carry_no_private_value(self):
        self.stage(self.var_src, admit_variant=True)
        blob = ''.join(p.read_text() for p in (self.tmp / 'j').rglob('*.json') if p.is_file())
        self.assertNotIn(variant.VARIANT_VALUE, blob)

    def test_variant_and_base_coexist_and_share_pinned_artifacts(self):
        self.stage(name='j1')
        self.stage(self.var_src, name='j2', admit_variant=True)
        ids = sorted(e.build_id for e in BuildLibrary(str(self.lib)).list_builds())
        self.assertEqual(ids, sorted([base.BUILD, variant.BUILD]))
        intent = json.loads((self.tmp / 'j2' / 'stage-intent.json').read_text())
        self.assertEqual(len(intent['preexisting_artifacts']), 6)

    # ---- admission -----------------------------------------------------------------
    def test_variant_is_refused_unless_explicitly_admitted_and_base_policy_is_unchanged(self):
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_OVERLAY_NOT_ADMITTED'):
            self.stage(self.var_src)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.tmp / 'j').exists())
        info = t.inspect_source(self.var_src, admit_variant=True)
        self.assertTrue(info['policy'].endswith('PENDING-REVIEW'))
        from resources.lib.frozen import FrozenBuildManifest
        frozen = FrozenBuildManifest.from_dict(json.loads(info['envelope'])['frozen'])
        overlay = PrivateOverlayStore(self.var_src / 'profile').load(variant.OVERLAY)
        with self.assertRaises(Exception):
            base.validate_authored_overlay(frozen, overlay)      # sentinel-only policy rejects it
        self.assertEqual(
            [(v.field_id, v.value) for r in overlay.resources for v in r.values],
            [('mdblist.user', 'BM_FAKE_NONFUNCTIONAL_USER')])

    def test_tampered_overlay_value_is_not_admitted(self):
        src = self.copy_src(self.var_src)
        path = PrivateOverlayStore(src / 'profile').path_for(variant.OVERLAY)
        path.write_text(path.read_text().replace(variant.VARIANT_VALUE, 'SOMETHING_ELSE'))
        with self.assertRaises(t.TransferRefused):
            t.inspect_source(src, admit_variant=True)

    def test_unsafe_or_inconsistent_source_is_refused(self):
        for mutate, code in (
            (lambda s: os.symlink('/etc/hosts', s / 'artifacts-store' / 'link'), 'SOURCE_UNSAFE_ENTRY'),
            (lambda s: (s / 'extra.txt').write_text('x'), 'SOURCE_UNEXPECTED_LAYOUT'),
            (lambda s: (s / 'provenance.json').write_text(json.dumps(
                dict(json.loads((s / 'provenance.json').read_text()), runtime_performed=True))),
             'SOURCE_PROVENANCE_NOT_AUTHORED'),
        ):
            src = self.copy_src(self.base_src)
            mutate(src)
            with self.assertRaisesRegex(t.TransferRefused, code):
                t.inspect_source(src)
        src = self.copy_src(self.base_src)
        digest = base.PACKAGES['plugin.video.redlight'][1]
        (src / 'artifacts-store' / 'artifacts' / (digest + '.zip')).write_bytes(b'tampered')
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_ARTIFACT_BYTES_MISMATCH'):
            t.inspect_source(src)
        src = self.copy_src(self.base_src)
        (src / 'artifacts-store' / 'artifacts' / 'stray.json').write_text('{}')
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_ARTIFACT_SET_MISMATCH'):
            t.inspect_source(src)

    # ---- destination authentication -------------------------------------------------
    def test_destination_must_be_authenticated_disposable_idle_and_transaction_free(self):
        before = self.tree()
        cases = (
            (dict(expected_device_uuid='wrong'), 'DEST_IDENTITY_MISMATCH'),
            (dict(process_probe=lambda: True), 'DEST_KODI_RUNNING'),
            (dict(isolated_root=self.tmp / 'elsewhere'), 'DEST_NOT_AUTHORIZED_TARGET'),
        )
        for extra, code in cases:
            with self.assertRaisesRegex(t.TransferRefused, code):
                self.stage(**extra)
        (self.user / 'addon_data' / t.ADDON / 'frozen_install_transaction.json').write_text('{}')
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_TRANSACTION_ACTIVE'):
            self.stage()
        (self.user / 'addon_data' / t.ADDON / 'frozen_install_transaction.json').unlink()
        (self.portable / t.DISPOSABLE_MARKER).unlink()
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_NOT_MARKED_DISPOSABLE'):
            self.stage()
        self.assertEqual(self.tree(), before)

    def test_default_authority_is_only_the_test_app_profile_and_it_must_be_marked(self):
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_NOT_AUTHORIZED_TARGET'):
            t.stage(self.base_src, self.user, self.tmp / 'j', expected_device_uuid=UUID,
                    process_probe=lambda: False)

    def test_symlinked_destination_is_refused(self):
        link = self.tmp / 'link'
        os.symlink(self.portable, link)
        with self.assertRaises(t.TransferRefused):
            t.authenticate_destination(link / 'userdata', expected_device_uuid=UUID,
                                       isolated_root=link, process_probe=lambda: False)

    # ---- collisions -------------------------------------------------------------------
    def test_second_stage_of_same_fixture_is_refused_without_changes(self):
        self.stage()
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'COLLISION'):
            self.stage(name='j2')
        self.assertEqual(self.tree(), before)

    def test_preexisting_overlay_is_never_overwritten(self):
        d = PrivateOverlayStore(self.user).directory
        d.mkdir(parents=True)
        (d / (base.OVERLAY + '.json')).write_text('{"keep":"me"}')
        with self.assertRaisesRegex(t.TransferRefused, 'OVERLAY_EXISTS'):
            self.stage()
        self.assertEqual((d / (base.OVERLAY + '.json')).read_text(), '{"keep":"me"}')

    def test_artifact_with_different_bytes_collides(self):
        art = self.user / 'addon_data' / t.ADDON / 'frozen-artifacts' / 'artifacts'
        art.mkdir(parents=True)
        digest = base.PACKAGES['script.module.certifi'][1]
        (art / (digest + '.zip')).write_bytes(b'different')
        with self.assertRaisesRegex(t.TransferRefused, 'ARTIFACT_DIFFERS'):
            self.stage()
        self.assertEqual((art / (digest + '.zip')).read_bytes(), b'different')

    # ---- failure evidence ----------------------------------------------------------------
    def test_mid_stage_failure_retains_journal_and_partial_state(self):
        with patch.object(BuildLibrary, 'register', side_effect=RuntimeError('boom')):
            with self.assertRaises(t.StagingIncomplete):
                self.stage()
        j = self.tmp / 'j'
        self.assertTrue((j / 'stage-intent.json').is_file())
        self.assertTrue(any(p.name.startswith('stage-failed') for p in j.iterdir()))
        art = self.user / 'addon_data' / t.ADDON / 'frozen-artifacts' / 'artifacts'
        self.assertEqual(len(list(art.glob('*.zip'))), 6)           # kept, not cleaned up
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    # ---- reversal ---------------------------------------------------------------------------
    def test_unstage_restores_registry_exactly_and_moves_added_files_to_evidence(self):
        self.stage()
        t.unstage(self.tmp / 'j', self.user, self.tmp / 'evidence')
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)
        self.assertEqual(len(BuildLibrary(str(self.lib)).list_builds()), 0)
        self.assertFalse((PrivateOverlayStore(self.user).directory / (base.OVERLAY + '.json')).exists())
        self.assertEqual(len(list((self.tmp / 'evidence').iterdir())), 14)   # 6 zips + 6 json + entry + overlay
        for name, data in (('selection.json', SELECTION), ('applied.json', APPLIED)):
            self.assertEqual((self.lib / name).read_bytes(), data)

    def test_unstage_refuses_when_profile_changed_after_staging(self):
        self.stage()
        (self.lib / 'selection.json').write_bytes(b'{"changed":true}')
        with self.assertRaisesRegex(t.TransferRefused, 'UNSTAGE_STATE_NOT_AS_STAGED'):
            t.unstage(self.tmp / 'j', self.user, self.tmp / 'evidence')
        self.assertFalse((self.tmp / 'evidence').exists())
        self.assertEqual(len(BuildLibrary(str(self.lib)).list_builds()), 1)


if __name__ == '__main__':
    unittest.main()
