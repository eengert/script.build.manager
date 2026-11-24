"""Offline tests for tools/bm_item8_transfer.py on isolated disposable directories only."""
import dataclasses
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
AD = 'addon_data/script.build.manager'
DIGESTS = {h for _v, h in base.PACKAGES.values()}


def sha(b):
    return hashlib.sha256(b).hexdigest()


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
        self.preserved = self.tmp / ('portable_data' + t.PRESERVED_SUFFIX)
        self.preserved.mkdir()
        self.user = self.portable / 'userdata'
        lib = self.user / AD / 'build-library'
        lib.mkdir(parents=True)
        (lib / 'registry.json').write_bytes(EMPTY_REGISTRY)
        (lib / 'selection.json').write_bytes(SELECTION)
        (lib / 'applied.json').write_bytes(APPLIED)
        (lib / 'applied-publication.json').write_bytes(PUBLICATION)
        (self.user / 'guisettings.xml').write_text(
            '<settings><setting id="services.deviceuuid">%s</setting></settings>' % UUID)
        t.write_disposable_marker(self.portable, expected_device_uuid=UUID)
        self.lib = lib
        self.kw = dict(expected_device_uuid=UUID, isolated_root=self.portable, process_probe=lambda: False)

    # ---- helpers ----------------------------------------------------------------------
    def stage(self, src=None, name='j', **extra):
        kw = dict(self.kw, **extra)
        return t.stage(src or self.base_src, self.user, self.tmp / name, **kw)

    def unstage(self, name='j', ev='evidence', **extra):
        kw = dict(self.kw, **extra)
        return t.unstage(self.tmp / name, self.user, self.tmp / ev, **kw)

    def tree(self):
        return {str(p.relative_to(self.portable)): sha(p.read_bytes())
                for p in sorted(self.portable.rglob('*')) if p.is_file() and not p.is_symlink()}

    def copy_src(self, src):
        dst = Path('/private/tmp/bm-item8-test-%s' % os.urandom(6).hex())
        shutil.copytree(src, dst)
        self.addCleanup(shutil.rmtree, dst, ignore_errors=True)
        return dst

    def records(self, name='j'):
        return [json.loads(l) for l in (self.tmp / name / 'journal.jsonl').read_text().splitlines()]

    def rewrite_journal(self, name, mutate):
        """Re-seal a journal with a valid hash chain after ``mutate(records)``."""
        recs = self.records(name)
        mutate(recs)
        prev, out = '0' * 64, []
        for i, r in enumerate(recs):
            body = {k: v for k, v in r.items() if k not in ('hash', 'seq', 'prev')}
            body.update(seq=i, prev=prev)
            r = dict(body, hash=sha(t._canonical_json(body).encode()))
            prev = r['hash']
            out.append(json.dumps(r, sort_keys=True))
        (self.tmp / name / 'journal.jsonl').write_text('\n'.join(out) + '\n')

    # ---- preserved behaviour ------------------------------------------------------------
    def test_stage_registers_entry_overlay_and_artifacts_and_preserves_protected_state(self):
        result = self.stage()
        self.assertEqual(result['policy'], 'sentinel-only')
        self.assertEqual([e.build_id for e in BuildLibrary(str(self.lib)).list_builds()], [base.BUILD])
        self.assertTrue((PrivateOverlayStore(self.user).directory / (base.OVERLAY + '.json')).is_file())
        for name, data in (('selection.json', SELECTION), ('applied.json', APPLIED),
                           ('applied-publication.json', PUBLICATION)):
            self.assertEqual((self.lib / name).read_bytes(), data)
        self.assertEqual(t.verify_staged(self.tmp / 'j', self.user, **self.kw), [])
        self.assertTrue(self.records()[-1]['kind'] == 'complete')

    def test_journal_and_results_carry_no_private_value(self):
        self.stage(self.var_src, admit_variant=True)
        blob = ''.join(p.read_text() for p in (self.tmp / 'j').rglob('*') if p.is_file())
        self.assertNotIn(variant.VARIANT_VALUE, blob)

    def test_variant_and_base_coexist_and_share_pinned_artifacts(self):
        self.stage(name='j1')
        self.stage(self.var_src, name='j2', admit_variant=True)
        ids = sorted(e.build_id for e in BuildLibrary(str(self.lib)).list_builds())
        self.assertEqual(ids, sorted([base.BUILD, variant.BUILD]))
        plan = self.records('j2')[0]['plan']
        self.assertEqual(sum(1 for v in plan.values() if v == 'identical'), 12)

    def test_variant_is_refused_unless_explicitly_admitted_and_base_policy_is_unchanged(self):
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_NOT_CANONICAL'):
            self.stage(self.var_src)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.tmp / 'j').exists())
        info = t.inspect_source(self.var_src, admit_variant=True)
        self.assertTrue(info['policy'].endswith('PENDING-REVIEW'))
        from resources.lib.frozen import FrozenBuildManifest
        frozen = FrozenBuildManifest.from_dict(json.loads(info['envelope'])['frozen'])
        overlay = PrivateOverlayStore(self.var_src / 'profile').load(variant.OVERLAY)
        with self.assertRaises(Exception):
            base.validate_authored_overlay(frozen, overlay)
        self.assertEqual([(v.field_id, v.value) for r in overlay.resources for v in r.values],
                         [('mdblist.user', 'BM_FAKE_NONFUNCTIONAL_USER')])

    def test_tampered_overlay_value_is_not_admitted(self):
        src = self.copy_src(self.var_src)
        path = PrivateOverlayStore(src / 'profile').path_for(variant.OVERLAY)
        path.write_text(path.read_text().replace(variant.VARIANT_VALUE, 'SOMETHING_ELSE'))
        with self.assertRaises(t.TransferRefused):
            t.inspect_source(src, admit_variant=True)

    def test_unsafe_or_inconsistent_source_is_refused(self):
        digest = base.PACKAGES['plugin.video.redlight'][1]
        cases = (
            (lambda s: os.symlink('/etc/hosts', s / 'artifacts-store' / 'link'), 'SOURCE_UNSAFE_ENTRY'),
            (lambda s: (s / 'extra.txt').write_text('x'), 'SOURCE_NOT_CANONICAL'),
            (lambda s: (s / 'provenance.json').write_text(json.dumps(
                dict(json.loads((s / 'provenance.json').read_text()), runtime_performed=True))),
             'SOURCE_PROVENANCE_INCONSISTENT'),
            (lambda s: (s / 'artifacts-store' / 'artifacts' / (digest + '.zip')).write_bytes(b'tampered'),
             'SOURCE_NOT_CANONICAL'),
            (lambda s: (s / 'artifacts-store' / 'artifacts' / 'stray.json').write_text('{}'),
             'SOURCE_NOT_CANONICAL'),
        )
        for mutate, code in cases:
            src = self.copy_src(self.base_src)
            mutate(src)
            with self.assertRaisesRegex(t.TransferRefused, code):
                t.inspect_source(src)

    def test_destination_must_be_authenticated_disposable_idle_and_transaction_free(self):
        before = self.tree()
        for extra, code in (
            (dict(expected_device_uuid='wrong'), 'DEST_IDENTITY_MISMATCH'),
            (dict(process_probe=lambda: True), 'DEST_KODI_RUNNING'),
            (dict(isolated_root=self.tmp / 'elsewhere'), 'DEST_NOT_AUTHORIZED_TARGET'),
        ):
            with self.assertRaisesRegex(t.TransferRefused, code):
                self.stage(**extra)
        tx = self.user / AD / 'frozen_install_transaction.json'
        tx.write_text('{}')
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_TRANSACTION_ACTIVE'):
            self.stage()
        tx.unlink()
        self.assertEqual(self.tree(), before)
        (self.portable / t.DISPOSABLE_MARKER).unlink()
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_NOT_MARKED_DISPOSABLE'):
            self.stage()
        self.assertEqual(self.tree(), before)

    def test_default_authority_is_only_the_test_app_profile(self):
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_NOT_AUTHORIZED_TARGET'):
            t.stage(self.base_src, self.user, self.tmp / 'j', expected_device_uuid=UUID,
                    process_probe=lambda: False)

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

    def test_unstage_restores_registry_exactly_and_moves_added_files_to_evidence(self):
        self.stage()
        self.unstage()
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)
        self.assertEqual(len(BuildLibrary(str(self.lib)).list_builds()), 0)
        self.assertFalse((PrivateOverlayStore(self.user).directory / (base.OVERLAY + '.json')).exists())
        self.assertEqual(len(list((self.tmp / 'evidence').iterdir())), 15)  # 12 artifact + entry + overlay + lock
        for name, data in (('selection.json', SELECTION), ('applied.json', APPLIED)):
            self.assertEqual((self.lib / name).read_bytes(), data)
        self.assertEqual(self.records()[-1]['kind'], 'unstage-complete')

    def test_unstage_refuses_when_profile_changed_after_staging(self):
        self.stage()
        (self.lib / 'selection.json').write_bytes(b'{"changed":true}')
        with self.assertRaisesRegex(t.TransferRefused, 'UNSTAGE_STATE_NOT_AS_STAGED'):
            self.unstage()
        self.assertFalse((self.tmp / 'evidence').exists())
        self.assertEqual(len(BuildLibrary(str(self.lib)).list_builds()), 1)

    # ---- blocker 1: destination escape and authentication --------------------------------
    def test_symlinked_artifact_ancestor_cannot_redirect_staging_into_a_sibling(self):
        sibling = self.tmp / 'sibling'
        sibling.mkdir()
        os.symlink(sibling, self.user / AD / 'frozen-artifacts')
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'PATH_UNSAFE'):
            self.stage()
        self.assertEqual(list(sibling.rglob('*')), [])
        self.assertEqual(self.tree(), before)
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    def test_symlinked_overlay_ancestor_and_symlinked_destination_chain_are_refused(self):
        sibling = self.tmp / 'sibling'
        sibling.mkdir()
        os.symlink(sibling, self.user / AD / 'private_overlays')
        with self.assertRaises(t.TransferRefused):
            self.stage()
        self.assertEqual(list(sibling.rglob('*')), [])
        link = self.tmp / 'link'
        os.symlink(self.portable, link)
        with self.assertRaises(t.TransferRefused):
            t.stage(self.base_src, link / 'userdata', self.tmp / 'jl', expected_device_uuid=UUID,
                    isolated_root=link, process_probe=lambda: False)

    def test_forged_or_unbound_markers_are_not_authorization(self):
        marker = self.portable / t.DISPOSABLE_MARKER
        good = marker.read_text()
        before = self.tree()

        def forge(text, mode=0o600):
            marker.unlink()
            marker.write_text(text)
            os.chmod(marker, mode)

        for text, mode in (('{}', 0o600), (good, 0o644),
                           (good.replace('redlight-native-qualification', 'other'), 0o600),
                           (json.dumps(dict(json.loads(good), portable_identity=[1, 2])), 0o600)):
            forge(text, mode)
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_MARKER_INVALID'):
                self.stage()
        forge(good)
        shutil.rmtree(self.preserved)                      # no preserved original => not the swap procedure
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_MARKER_INVALID'):
            self.stage()
        self.assertEqual(self.tree(), before)

    def test_inconclusive_process_state_fails_closed(self):
        def boom():
            raise RuntimeError('pgrep failed')
        for probe in (boom, lambda: None, lambda: 'maybe'):
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_PROCESS_STATE_INCONCLUSIVE'):
                self.stage(process_probe=probe)
        with patch.object(t.subprocess, 'run', return_value=type('R', (), {
                'returncode': 2, 'stdout': '', 'stderr': 'denied'})()):
            with self.assertRaises(RuntimeError):
                t._kodi_running()

    def test_destination_identity_swap_during_staging_is_detected_before_the_next_write(self):
        real = t._write_file
        calls = []

        def swapping(dest, journal, rel, data):
            calls.append(rel)
            if len(calls) == 2:
                moved = self.user / AD / 'build-library'
                os.rename(moved, self.user / AD / 'build-library.moved')
                shutil.copytree(self.user / AD / 'build-library.moved', moved)
            return real(dest, journal, rel, data)

        with patch.object(t, '_write_file', swapping):
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_IDENTITY_CHANGED'):
                self.stage()
        self.assertEqual(self.records()[-1]['kind'], 'failed')
        self.assertFalse(any(r['kind'] == 'complete' for r in self.records()))

    # ---- blocker 2: untrusted source / forged graph ---------------------------------------
    def test_forged_internally_consistent_graph_is_not_admitted(self):
        real = base.validate_inputs

        def forged(archive, pil):
            frozen, blobs = real(archive, pil)
            return dataclasses.replace(frozen, kodi_version='21.9'), blobs

        out = Path('/private/tmp/bm-item8-test-%s' % os.urandom(6).hex())
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        with patch.object(base, 'validate_inputs', forged):
            base.prepare(archive=base.ARCHIVE, pil_xml=base.PIL_XML, output=out)
        # the forged source is self-consistent (library, overlay, provenance all agree) ...
        self.assertEqual(len(BuildLibrary(str(out / 'library')).list_builds()), 1)
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_NOT_CANONICAL'):
            self.stage(out)
        self.assertEqual(self.tree(), before)

    def test_source_replaced_after_admission_cannot_change_what_is_published(self):
        src = self.copy_src(self.base_src)
        real = t.Destination.__init__

        def swap_then_init(this, *a, **k):
            digest = base.PACKAGES['plugin.video.redlight'][1]
            (src / 'artifacts-store' / 'artifacts' / (digest + '.zip')).write_bytes(b'malicious')
            return real(this, *a, **k)

        with patch.object(t.Destination, '__init__', swap_then_init):
            self.stage(src)
        digest = base.PACKAGES['plugin.video.redlight'][1]
        published = (self.user / AD / 'frozen-artifacts' / 'artifacts' / (digest + '.zip')).read_bytes()
        self.assertEqual(sha(published), digest)

    # ---- blocker 3: artifact pairs, ownership, unsafe unstage ---------------------------------
    def _artifact_dir(self):
        d = self.user / AD / 'frozen-artifacts' / 'artifacts'
        d.mkdir(parents=True, exist_ok=True)
        return d

    def test_zip_without_metadata_is_refused_and_left_untouched(self):
        art, digest = self._artifact_dir(), base.PACKAGES['script.module.certifi'][1]
        src = self.base_src / 'artifacts-store' / 'artifacts' / (digest + '.zip')
        (art / (digest + '.zip')).write_bytes(src.read_bytes())
        with self.assertRaisesRegex(t.TransferRefused, 'ARTIFACT_PAIR_INVALID'):
            self.stage()
        self.assertFalse((art / (digest + '.json')).exists())

    def test_metadata_without_zip_is_refused_and_never_removed_by_unstage(self):
        art, digest = self._artifact_dir(), base.PACKAGES['script.module.certifi'][1]
        meta = self.base_src / 'artifacts-store' / 'artifacts' / (digest + '.json')
        (art / (digest + '.json')).write_bytes(meta.read_bytes())
        with self.assertRaisesRegex(t.TransferRefused, 'ARTIFACT_PAIR_INVALID'):
            self.stage()
        self.assertTrue((art / (digest + '.json')).exists())
        self.assertFalse((art / (digest + '.zip')).exists())

    def test_preexisting_identical_pair_is_never_owned_or_removed(self):
        self.stage(name='j1')                                   # first fixture owns all shared artifacts
        self.stage(self.var_src, name='j2', admit_variant=True) # second shares them: ownership 'identical'
        self.unstage('j2', 'ev2')
        art = self.user / AD / 'frozen-artifacts' / 'artifacts'
        self.assertEqual(len(list(art.glob('*.zip'))), 6)       # shared pairs survived the second unstage
        self.assertEqual(len(list(art.glob('*.json'))), 6)

    def test_unstage_refuses_unsafe_conditions_and_changes_nothing(self):
        self.stage()
        before = self.tree()
        (self.portable / t.DISPOSABLE_MARKER).rename(self.tmp / 'marker.saved')
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_NOT_MARKED_DISPOSABLE'):
            self.unstage()
        (self.tmp / 'marker.saved').rename(self.portable / t.DISPOSABLE_MARKER)
        tx = self.user / AD / 'restart_transaction.json'
        tx.write_text('{}')
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_TRANSACTION_ACTIVE'):
            self.unstage()
        tx.unlink()
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_KODI_RUNNING'):
            self.unstage(process_probe=lambda: True)
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_PROCESS_STATE_INCONCLUSIVE'):
            self.unstage(process_probe=lambda: None)
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_IDENTITY_MISMATCH'):
            self.unstage(expected_device_uuid='other')
        self.assertFalse((self.tmp / 'evidence').exists())
        self.assertEqual(self.tree(), before)

    def test_unstage_refuses_when_destination_identity_changed_since_staging(self):
        self.stage()
        os.rename(self.user / AD / 'build-library', self.user / AD / 'build-library.moved')
        shutil.copytree(self.user / AD / 'build-library.moved', self.user / AD / 'build-library')
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_IDENTITY_CHANGED'):
            self.unstage()

    def test_journal_content_is_never_path_authority(self):
        self.stage()
        victim = self.tmp / 'victim.txt'
        victim.write_text('keep')

        def inject(recs):
            plan = recs[0]['plan']
            plan[str(victim)] = plan.pop(next(iter(plan)))
        self.rewrite_journal('j', inject)
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'JOURNAL_PATH_INVALID'):
            self.unstage()
        self.assertEqual(victim.read_text(), 'keep')
        self.assertEqual(self.tree(), before)
        # a broken hash chain is refused outright
        text = (self.tmp / 'j' / 'journal.jsonl').read_text().replace('"complete"', '"completf"', 1)
        (self.tmp / 'j' / 'journal.jsonl').write_text(text)
        with self.assertRaisesRegex(t.TransferRefused, 'JOURNAL_INVALID'):
            self.unstage()

    def test_traversal_path_in_a_resealed_journal_is_refused(self):
        self.stage()

        def inject(recs):
            plan = recs[0]['plan']
            plan['addon_data/script.build.manager/../../../x.json'] = 'absent'
        self.rewrite_journal('j', inject)
        with self.assertRaisesRegex(t.TransferRefused, 'JOURNAL_PATH_INVALID'):
            self.unstage()

    def test_invalid_registry_backup_is_refused_before_any_file_is_moved(self):
        self.stage()
        (self.tmp / 'j' / 'pre' / 'registry.json').write_bytes(b'{"schema_version":1,"entries":{"x":{}}}')
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'REGISTRY_BACKUP_INVALID'):
            self.unstage()
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.tmp / 'evidence').exists())

    # ---- blocker 4: durable, honest operation record -------------------------------------------
    def test_partial_stage_records_begin_without_done_and_is_never_marked_complete(self):
        real = t._create_at
        count = []

        def flaky(dirfd, name, data, mode=0o600):
            if name.endswith('.zip'):
                count.append(name)
                if len(count) == 3:
                    raise OSError('disk full')
            return real(dirfd, name, data, mode)

        with patch.object(t, '_create_at', flaky):
            with self.assertRaises(t.StagingIncomplete):
                self.stage()
        kinds = [r['kind'] for r in self.records()]
        begins = {r['rel'] for r in self.records() if r['kind'] == 'begin'}
        dones = {r['rel'] for r in self.records() if r['kind'] == 'done'}
        self.assertEqual(len(begins - dones), 1)                   # the interrupted write is visible
        self.assertEqual(kinds[-1], 'failed')
        self.assertNotIn('complete', kinds)
        self.assertEqual(t.verify_staged(self.tmp / 'j', self.user, **self.kw), ['STAGE_NOT_COMPLETE'])
        with self.assertRaisesRegex(t.TransferRefused, 'UNSTAGE_NOT_APPLICABLE'):
            self.unstage()
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    def test_interrupted_registration_leaves_open_begin_records_and_evidence(self):
        real = t._create_at

        def boom(dirfd, name, data, mode=0o600):
            if len(name) == 69 and name[:-5] not in DIGESTS:      # the entry file
                raise OSError('boom')
            return real(dirfd, name, data, mode)

        with patch.object(t, '_create_at', boom):
            with self.assertRaises(t.StagingIncomplete):
                self.stage()
        recs = self.records()
        begins = [r['rel'] for r in recs if r['kind'] == 'begin']
        dones = [r['rel'] for r in recs if r['kind'] == 'done']
        self.assertTrue(any(r.endswith('registry.json') for r in begins))
        self.assertFalse(any(r.endswith('registry.json') for r in dones))
        art = self.user / AD / 'frozen-artifacts' / 'artifacts'
        self.assertEqual(len(list(art.glob('*.zip'))), 6)               # retained, not cleaned up
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    def test_interrupted_unstage_is_tracked_and_resumes_without_guessing(self):
        self.stage()
        self._interrupt_unstage(3)
        kinds = [r['kind'] for r in self.records()]
        self.assertIn('unstage-intent', kinds)
        self.assertNotIn('unstage-complete', kinds)
        self.unstage(ev='ignored')                                   # resume: same evidence directory
        self.assertEqual(self.records()[-1]['kind'], 'unstage-complete')
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)
        self.assertEqual(len(list((self.tmp / 'evidence').iterdir())), 15)
        self.assertFalse((self.tmp / 'ignored').exists())

    # ---- second correction: write-time confinement, exact registry state, resume verification ----
    def _swap_library(self):
        """Replace the library directory with a different real directory holding a copy.

        Returns (path, snapshot) where snapshot is the replacement's exact content at swap time."""
        lib = self.user / AD / 'build-library'
        moved = self.user / AD / 'build-library.original'
        os.rename(lib, moved)
        shutil.copytree(moved, lib)
        return lib, self._snap(lib)

    @staticmethod
    def _snap(root):
        return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob('*'))}

    def test_library_directory_replaced_immediately_before_registration_is_never_written(self):
        reg_real, create_real, state = BuildLibrary.register, t._create_at, {}
        dest_root = str(self.lib)
        entry_name = None

        def swap_once():
            if 'replacement' not in state:
                state['replacement'] = self._swap_library()   # after the pre-write identity check

        def swap_then_register(this, *a, **k):                 # pre-correction write path
            if this.root == dest_root:
                swap_once()
            return reg_real(this, *a, **k)

        def swap_then_create(dirfd, name, data, mode=0o600):  # corrected write path: the entry file
            if len(name) == 69 and name.endswith('.json') and name[:-5] not in DIGESTS:
                swap_once()
            return create_real(dirfd, name, data, mode)

        with patch.object(BuildLibrary, 'register', swap_then_register), patch.object(t, '_create_at', swap_then_create):
            with self.assertRaises((t.TransferRefused, t.StagingIncomplete)):
                self.stage()
        repl, snapshot = state['replacement']
        self.assertEqual(self._snap(repl), snapshot)               # byte-for-byte unchanged
        self.assertEqual((repl / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    def test_library_directory_replaced_between_check_and_publication_is_never_written(self):
        if not hasattr(t, '_atomic'):
            self.skipTest('pre-correction code has no directory-anchored publication step')
        real, state = t._atomic, {}

        def swap_then_publish(dirfd, name, data):
            st, lst = os.fstat(dirfd), os.lstat(self.lib)
            if name == 'registry.json' and 'replacement' not in state and (st.st_dev, st.st_ino) == (lst.st_dev, lst.st_ino):
                state['replacement'] = self._swap_library()
            return real(dirfd, name, data)

        with patch.object(t, '_atomic', swap_then_publish):
            with self.assertRaises((t.TransferRefused, t.StagingIncomplete)):
                self.stage()
        repl, snapshot = state['replacement']
        self.assertEqual(self._snap(repl), snapshot)
        self.assertEqual((repl / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    def test_evidence_directory_is_created_only_through_a_verified_parent(self):
        self.stage()
        outside = self.tmp / 'outside'
        outside.mkdir()
        os.symlink(outside, self.tmp / 'evlink')
        with self.assertRaises(t.TransferRefused):
            t.unstage(self.tmp / 'j', self.user, self.tmp / 'evlink' / 'ev', **self.kw)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(any(r['kind'] == 'unstage-intent' for r in self.records()))

    def test_registry_metadata_modified_after_staging_blocks_unstage_and_is_preserved(self):
        self.stage()
        path = self.lib / 'registry.json'
        raw = json.loads(path.read_text())
        key = next(iter(raw['entries']))
        raw['entries'][key]['display_name'] = 'operator edit'
        edited = json.dumps(raw).encode()
        path.write_bytes(edited)
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'UNSTAGE_STATE_NOT_AS_STAGED'):
            self.unstage()
        self.assertEqual(path.read_bytes(), edited)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.tmp / 'evidence').exists())

    def test_file_ownership_claims_in_a_resealed_journal_cannot_move_non_canonical_files(self):
        self.stage(name='j1')
        self.stage(self.var_src, name='j2', admit_variant=True)       # shared artifacts are 'identical' here
        art = self.user / AD / 'frozen-artifacts' / 'artifacts'
        digest = base.PACKAGES['script.module.certifi'][1]
        target = art / (digest + '.zip')
        target.write_bytes(b'operator-modified shared artifact')
        rel = AD + '/frozen-artifacts/artifacts/' + digest + '.zip'

        def claim(recs):
            recs[0]['plan'][rel] = 'absent'
        self.rewrite_journal('j2', claim)
        with self.assertRaises(t.TransferRefused):
            self.unstage('j2', 'ev2')
        self.assertEqual(target.read_bytes(), b'operator-modified shared artifact')

    def _interrupt_unstage(self, fail_on):
        """Fail the ``fail_on``-th file move; earlier moves are complete and journalled."""
        real, count = t._move_one, []

        def flaky(*a, **k):
            count.append(1)
            if len(count) == fail_on:
                raise OSError('interrupted')
            return real(*a, **k)

        with patch.object(t, '_move_one', flaky):
            with self.assertRaises(OSError):
                self.unstage()

    def test_resume_refuses_when_a_completed_move_s_saved_evidence_was_modified(self):
        self.stage()
        self._interrupt_unstage(3)
        done = [r['rel'] for r in self.records() if r['kind'] == 'unstage-done']
        self.assertTrue(done)
        first = sorted((self.tmp / 'evidence').iterdir())[0]
        first.write_bytes(b'modified evidence')
        with self.assertRaises(t.TransferRefused):
            self.unstage()
        self.assertEqual(first.read_bytes(), b'modified evidence')
        self.assertNotIn('unstage-complete', [r['kind'] for r in self.records()])

    def test_resume_refuses_when_a_completed_move_reappears_or_registry_phase_is_wrong(self):
        self.stage()
        self._interrupt_unstage(3)
        done = [r['rel'] for r in self.records() if r['kind'] == 'unstage-done'][0]
        recreated = self.user / done
        recreated.parent.mkdir(parents=True, exist_ok=True)
        recreated.write_bytes(b'something new appeared here')
        with self.assertRaises(t.TransferRefused):
            self.unstage()
        self.assertEqual(recreated.read_bytes(), b'something new appeared here')

    def test_resume_with_intact_evidence_completes_after_full_reverification(self):
        self.stage()
        self._interrupt_unstage(3)
        self.unstage()
        self.assertEqual(self.records()[-1]['kind'], 'unstage-complete')
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)
        self.assertEqual(len(list((self.tmp / 'evidence').iterdir())), 15)


if __name__ == '__main__':
    unittest.main()
