"""Offline tests for tools/bm_item8_transfer.py on isolated disposable directories only."""
import dataclasses
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock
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


_DROP = object()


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
        return t._stage(src or self.base_src, self.user, self.tmp / name, **kw)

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

    # ---- preserved behaviour ------------------------------------------------------------
    def test_stage_registers_entry_overlay_and_artifacts_and_preserves_protected_state(self):
        result = self.stage()
        self.assertEqual(result['policy'], 'sentinel-only')
        self.assertEqual([e.build_id for e in BuildLibrary(str(self.lib)).list_builds()], [base.BUILD])
        self.assertTrue((PrivateOverlayStore(self.user).directory / (base.OVERLAY + '.json')).is_file())
        for name, data in (('selection.json', SELECTION), ('applied.json', APPLIED),
                           ('applied-publication.json', PUBLICATION)):
            self.assertEqual((self.lib / name).read_bytes(), data)
        self.assertTrue((self.user / AD / t.ATTEMPT_MARKER).is_file())   # permanent attempt marker
        self.assertTrue(self.records()[-1]['kind'] == 'complete')

    def test_journal_and_results_carry_no_private_value(self):
        self.stage(self.var_src, admit_variant=True)
        blob = ''.join(p.read_text() for p in (self.tmp / 'j').rglob('*') if p.is_file())
        self.assertNotIn(variant.VARIANT_VALUE, blob)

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

    def _source_graph(self, src, admit_variant):
        from resources.lib.frozen import FrozenBuildManifest
        info = t.inspect_source(src, admit_variant=admit_variant)
        return info, FrozenBuildManifest.from_dict(json.loads(info['envelope'])['frozen'])

    def test_both_fresh_sources_carry_the_corrected_closed_graph_and_consistent_identities(self):
        for src, admit, overlay_id, fixture in [(self.base_src, False, base.OVERLAY, base),
                                                (self.var_src, True, variant.OVERLAY, variant)]:
            with self.subTest(src.name):
                info, frozen = self._source_graph(src, admit)
                base.validate_builtin_closure(frozen)
                self.assertEqual(len(frozen.addons), 9)
                self.assertEqual({a.addon_id for a in frozen.addons} - {'xbmc.core', 'xbmc.python', 'script.module.pil'},
                                 set(base.PACKAGES))
                for node in frozen.addons:
                    if node.addon_id in base.PACKAGES:
                        self.assertEqual(node.artifact.sha256, base.PACKAGES[node.addon_id][1])
                record = json.loads((src / 'provenance.json').read_text())
                self.assertEqual(record['software_fingerprint'], frozen.fingerprint())
                overlay = PrivateOverlayStore(src / 'profile').load(overlay_id)
                self.assertEqual(overlay.target_build_id, 'sha256:' + frozen.fingerprint())
                zips = sorted(p.name for p in (src / 'artifacts-store' / 'artifacts').glob('*.zip'))
                self.assertEqual(zips, sorted(h + '.zip' for _v, h in base.PACKAGES.values()))
                blob = (src / 'provenance.json').read_text() + json.dumps(overlay.to_dict())
                for secret in ('token', 'refresh', 'password'):
                    self.assertNotIn('"%s": "' % secret, blob)
        _, b_graph = self._source_graph(self.base_src, False)
        _, v_graph = self._source_graph(self.var_src, True)
        self.assertEqual(b_graph.addons, v_graph.addons)          # graph inherited unchanged
        self.assertEqual(b_graph.fingerprint(), v_graph.fingerprint())   # software fingerprint ignores build id/name
        self.assertNotEqual(json.loads((self.base_src / 'provenance.json').read_text())['entry_id'],
                            json.loads((self.var_src / 'provenance.json').read_text())['entry_id'])
        self.assertEqual([(v.field_id, v.value) for r in PrivateOverlayStore(self.base_src / 'profile').load(base.OVERLAY).resources
                          for v in r.values], [('pm.account_id', 'empty_setting')])
        self.assertEqual([(v.field_id, v.value) for r in PrivateOverlayStore(self.var_src / 'profile').load(variant.OVERLAY).resources
                          for v in r.values], [('mdblist.user', 'BM_FAKE_NONFUNCTIONAL_USER')])

    def test_overlay_bound_to_the_previous_graph_fingerprint_is_refused(self):
        stale = '602a2eceb3c3a46bfa2f41dee61e02d2f5f10a3da1fb9d36e4722f644b41fe1e'   # historical (pre-correction) fingerprint
        for original, overlay_id, admit in [(self.var_src, variant.OVERLAY, True), (self.base_src, base.OVERLAY, False)]:
            with self.subTest(overlay_id):
                src = self.copy_src(original)
                path = PrivateOverlayStore(src / 'profile').path_for(overlay_id)
                text = path.read_text()
                _, frozen = self._source_graph(src, admit)
                self.assertIn(frozen.fingerprint(), text)
                path.write_text(text.replace(frozen.fingerprint(), stale))
                with self.assertRaises(t.TransferRefused):
                    t.inspect_source(src, admit_variant=admit)

    def test_tampered_overlay_value_is_not_admitted(self):
        src = self.copy_src(self.var_src)
        path = PrivateOverlayStore(src / 'profile').path_for(variant.OVERLAY)
        path.write_text(path.read_text().replace(variant.VARIANT_VALUE, 'SOMETHING_ELSE'))
        with self.assertRaises(t.TransferRefused):
            t.inspect_source(src, admit_variant=True)

    # ---- provenance identities are authenticated against regenerated canonical material ----------
    def _forge(self, src, **fields):
        path = src / 'provenance.json'
        record = json.loads(path.read_text())
        for key, value in fields.items():
            if value is _DROP:
                record.pop(key, None)
            else:
                record[key] = value
        path.write_text(json.dumps(record))

    def test_forged_variant_provenance_is_refused_while_payload_is_unchanged(self):
        rid = 'plugin.video.redlight'
        pkgs = json.loads((self.var_src / 'provenance.json').read_text())['packages']
        def pk(**change):
            out = json.loads(json.dumps(pkgs)); out.update(change); return out
        one = dict(pkgs[rid])
        cases = {
            'build_id': dict(build_id='bm-item8-forged'),
            'overlay_id': dict(overlay_id='forged-overlay'),
            'status': dict(status='APPROVED'),
            'variant': dict(variant='other'),
            'label': dict(label=base.LABEL),
            'profile': dict(profile='other-profile'),
            'version': dict(packages=pk(**{rid: dict(one, version='9.9.9')})),
            'sha': dict(packages=pk(**{rid: dict(one, sha256='0' * 64)})),
            'missing_package': dict(packages={k: v for k, v in pkgs.items() if k != rid}),
            'extra_package': dict(packages=pk(**{'script.module.evil': one})),
            'substituted': dict(packages={('x.' + k if k == rid else k): v for k, v in pkgs.items()}),
            'packages_malformed': dict(packages=['not', 'a', 'map']),
            'missing_build_id': dict(build_id=_DROP),
            'missing_status': dict(status=_DROP),
            'missing_packages': dict(packages=_DROP),
            'extra_field': dict(approved=True),
            'build_id_type': dict(build_id=['x']),
            'overlay_values_type': dict(overlay_values=7),
        }
        for name, fields in cases.items():
            with self.subTest(name):
                src = self.copy_src(self.var_src)
                self._forge(src, **fields)
                with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_PROVENANCE_INCONSISTENT'):
                    t.inspect_source(src, admit_variant=True)

    def test_unchanged_canonical_payload_cannot_legitimize_forged_provenance_even_when_stage_is_attempted(self):
        src = self.copy_src(self.var_src)
        self._forge(src, build_id='bm-item8-forged', overlay_id='forged', status='APPROVED')
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_PROVENANCE_INCONSISTENT'):
            self.stage(src, admit_variant=True)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.tmp / 'j').exists())

    # ---- duplicate JSON members in provenance.json are refused before any comparison or write ----
    def _raw(self, src, text):
        (src / 'provenance.json').write_text(text) if isinstance(text, str) else (src / 'provenance.json').write_bytes(text)

    def _canon(self, src):
        return json.loads((src / 'provenance.json').read_text())

    def _assert_refused_before_write(self, src, code='SOURCE_PROVENANCE_INVALID', admit_variant=True):
        with self.assertRaisesRegex(t.TransferRefused, code):
            t.inspect_source(src, admit_variant=admit_variant)
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, code):
            self.stage(src, admit_variant=admit_variant)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.tmp / 'j').exists())
        self.assertFalse((self.user / AD / t.ATTEMPT_MARKER).exists())

    def test_duplicate_members_at_every_depth_and_order_are_refused_before_destination_mutation(self):
        v = self._canon(self.var_src)
        rid = 'plugin.video.redlight'
        top = json.dumps(v)
        def dup_top(key, value, first):
            member = '%s: %s' % (json.dumps(key), json.dumps(value))
            return ('{' + member + ', ' + top[1:]) if first else (top[:-1] + ', ' + member + '}')
        cases = {}
        for key in ('build_id', 'overlay_id', 'entry_id', 'status', 'profile', 'packages', 'variant', 'label',
                    'software_fingerprint', 'capture_performed', 'overlay_values'):
            cases['%s_forged_first' % key] = dup_top(key, 'forged', True)
            cases['%s_forged_last' % key] = dup_top(key, 'forged', False)
            cases['%s_identical' % key] = dup_top(key, v[key], False)
        cases['packages_identical_object'] = dup_top('packages', v['packages'], True)
        cases['escaped_key'] = top[:-1] + ', "build\\u005fid": "forged"}'
        cases['escaped_key_first'] = '{"\\u0062uild_id": "forged", ' + top[1:]
        pk = json.dumps(v['packages'])
        one = json.dumps(v['packages'][rid])
        ver = json.dumps(v['packages'][rid]['version']); sha = json.dumps(v['packages'][rid]['sha256'])
        for name, repl in {
            'pkg_id_dup_identical': pk[:-1] + ', %s: %s}' % (json.dumps(rid), one),
            'pkg_id_dup_forged_last': pk[:-1] + ', %s: {"version": "9", "sha256": "0"}}' % json.dumps(rid),
            'pkg_id_dup_forged_first': '{%s: {"version": "9", "sha256": "0"}, ' % json.dumps(rid) + pk[1:],
            'pkg_id_escaped': pk[:-1] + ', "plugin.video.redl\\u0069ght": %s}' % one,
        }.items():
            cases[name] = top.replace(pk, repl, 1)
        rec = json.dumps(v['packages'][rid])
        for name, repl in {
            'version_dup_identical': rec[:-1] + ', "version": %s}' % ver,
            'version_dup_forged_last': rec[:-1] + ', "version": "9.9.9"}',
            'version_dup_forged_first': '{"version": "9.9.9", ' + rec[1:],
            'sha_dup_identical': rec[:-1] + ', "sha256": %s}' % sha,
            'sha_dup_forged_last': rec[:-1] + ', "sha256": "%s"}' % ('0' * 64),
            'sha_dup_forged_first': '{"sha256": "%s", ' % ('0' * 64) + rec[1:],
        }.items():
            cases[name] = top.replace(rec, repl, 1)
        # whitespace/indent variations must not hide a duplicate
        cases['pretty_printed_dup'] = json.dumps(dict(v), indent=4)[:-2] + ',\n    "build_id": "forged"\n}'
        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, top)
                src = self.copy_src(self.var_src)
                self._raw(src, text)
                self._assert_refused_before_write(src)

    def test_duplicate_members_in_sentinel_provenance_are_refused(self):
        b = self._canon(self.base_src)
        top = json.dumps(b)
        for name, text in {'entry_last': top[:-1] + ', "entry_id": "x"}', 'entry_identical': top[:-1] + ', "entry_id": %s}' % json.dumps(b['entry_id']),
                           'first': '{"profile": "x", ' + top[1:],
                           'pkg_nested': top.replace('"version"', '"version": "0", "version"', 1)}.items():
            with self.subTest(name):
                src = self.copy_src(self.base_src)
                self._raw(src, text)
                self._assert_refused_before_write(src, admit_variant=False)

    def test_malformed_provenance_documents_fail_closed_with_sanitized_refusals(self):
        b = json.dumps(self._canon(self.var_src))
        for name, text in {'syntax': b[:-1], 'empty': '', 'list': '[]', 'string': '"x"', 'number': '1', 'null': 'null',
                           'nan_value': b.replace('false', 'NaN', 1), 'infinity': b.replace('false', 'Infinity', 1),
                           'bom': '\ufeff' + b, 'trailing': b + ' {}', 'invalid_utf8': b'\xff\xfe{}',
                           'deep': '[' * 5000 + ']' * 5000}.items():
            with self.subTest(name):
                src = self.copy_src(self.var_src)
                self._raw(src, text)
                with self.assertRaises(t.TransferRefused) as ctx:
                    t.inspect_source(src, admit_variant=True)
                self.assertRegex(str(ctx.exception), 'SOURCE_PROVENANCE_(INVALID|INCONSISTENT)')
        for name, rec in {'null_package': None, 'str_package': 'x', 'list_package': []}.items():
            with self.subTest(name):
                src = self.copy_src(self.var_src)
                v = self._canon(src); v['packages']['plugin.video.redlight'] = rec
                self._raw(src, json.dumps(v))
                with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_PROVENANCE_INCONSISTENT'):
                    t.inspect_source(src, admit_variant=True)

    def test_value_type_confusion_in_unique_documents_is_refused(self):
        top = json.dumps(self._canon(self.var_src))
        for name, text in {'inf_float_status': top.replace('"PENDING_INDEPENDENT_REVIEW"', '1e999'),
                           'int_for_false': top.replace('"capture_performed": false', '"capture_performed": 0'),
                           'int_for_false_runtime': top.replace('"runtime_performed": false', '"runtime_performed": 0.0'),
                           'big_int_overlay_values': top.replace('"overlay_values": "', '"overlay_values": %s, "x": "' % ('9' * 400), 1),
                           'unicode_lookalike_key': top.replace('"build_id"', '"build_i\\u0064"').replace('"build_i\\u0064"', '"buil\\u0064_id"', 1)
                           .replace('"overlay_id"', '"overlay_\\u0131d"', 1)}.items():
            with self.subTest(name):
                self.assertNotEqual(text, top)
                src = self.copy_src(self.var_src)
                self._raw(src, text)
                with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_PROVENANCE_(INVALID|INCONSISTENT)'):
                    t.inspect_source(src, admit_variant=True)

    def test_equivalent_canonical_json_spellings_are_still_admitted(self):
        for base_src, kw in ((self.var_src, dict(admit_variant=True)), (self.base_src, {})):
            v = self._canon(base_src)
            for text in (json.dumps(v), json.dumps(v, indent=4) + '\n', json.dumps(v, sort_keys=True, separators=(',', ':')),
                         json.dumps(dict(reversed(list(v.items()))), indent=1)):
                src = self.copy_src(base_src)
                self._raw(src, text)
                self.assertTrue(t.inspect_source(src, **kw)['policy'])

    def test_forged_sentinel_provenance_is_refused(self):
        for fields in (dict(label='x'), dict(profile='other'), dict(packages={}), dict(packages=_DROP),
                       dict(status='APPROVED'), dict(variant='mdblist.user'), dict(build_id=base.BUILD)):
            with self.subTest(fields):
                src = self.copy_src(self.base_src)
                self._forge(src, **fields)
                with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_PROVENANCE_INCONSISTENT'):
                    t.inspect_source(src)

    def test_canonical_provenance_passes_for_both_formats_and_variant_stays_refused_by_default(self):
        self.assertEqual(t.inspect_source(self.base_src)['policy'], 'sentinel-only')
        self.assertTrue(t.inspect_source(self.var_src, admit_variant=True)['policy'].endswith('PENDING-REVIEW'))
        with self.assertRaisesRegex(t.TransferRefused, 'SOURCE_NOT_CANONICAL'):
            t.inspect_source(self.var_src)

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
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_NOT_AUTHORIZED_TARGET|DEST_ADMISSION_REQUIRED'):
            t._stage(self.base_src, self.user, self.tmp / 'j', expected_device_uuid=UUID,
                    process_probe=lambda: False)

    def test_second_stage_of_same_fixture_is_refused_without_changes(self):
        self.stage()
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            self.stage(name='j2')
        self.assertEqual(self.tree(), before)

    def test_preexisting_overlay_is_never_overwritten(self):
        d = PrivateOverlayStore(self.user).directory
        d.mkdir(parents=True)
        (d / (base.OVERLAY + '.json')).write_text('{"keep":"me"}')
        with self.assertRaisesRegex(t.TransferRefused, 'OVERLAY_EXISTS'):
            self.stage()
        self.assertEqual((d / (base.OVERLAY + '.json')).read_text(), '{"keep":"me"}')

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
            t._stage(self.base_src, link / 'userdata', self.tmp / 'jl', expected_device_uuid=UUID,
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

    # ---- artifact pairs ---------------------------------------------------------------------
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

    def test_metadata_without_zip_is_refused_and_left_untouched(self):
        art, digest = self._artifact_dir(), base.PACKAGES['script.module.certifi'][1]
        meta = self.base_src / 'artifacts-store' / 'artifacts' / (digest + '.json')
        (art / (digest + '.json')).write_bytes(meta.read_bytes())
        with self.assertRaisesRegex(t.TransferRefused, 'ARTIFACT_PAIR_INVALID'):
            self.stage()
        self.assertTrue((art / (digest + '.json')).exists())
        self.assertFalse((art / (digest + '.zip')).exists())

    # ---- journal and fail-closed incomplete staging -----------------------------------------------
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
        self.assertTrue((self.user / AD / t.ATTEMPT_MARKER).is_file())   # fail-closed marker retained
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
        self.assertTrue((self.user / AD / t.ATTEMPT_MARKER).is_file())
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)

    # ---- write-time confinement ------------------------------------------------------------------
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

    def test_incomplete_stage_fails_closed_and_is_never_repaired_or_completed_by_a_rerun(self):
        real = t._create_at

        def boom(dirfd, name, data, mode=0o600):
            if name.endswith('.zip') and sha(data) == base.PACKAGES['script.module.idna'][1]:
                raise OSError('disk full')
            return real(dirfd, name, data, mode)

        with patch.object(t, '_create_at', boom):
            with self.assertRaises(t.StagingIncomplete):
                self.stage()
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            self.stage(name='j2')
        self.assertEqual(self.tree(), before)                         # nothing repaired, nothing deleted
        self.assertEqual((self.lib / 'registry.json').read_bytes(), EMPTY_REGISTRY)
        self.assertEqual(self.records()[-1]['kind'], 'failed')
        self.assertTrue(any(r['kind'] == 'intent' and 'identity' in r and 'plan' in r for r in self.records()))

    # ---- completion durability ---------------------------------------------------------
    MARKER = property(lambda self: self.user / AD / t.ATTEMPT_MARKER)

    def _assert_fail_closed(self):
        self.assertTrue(self.MARKER.is_file())
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            self.stage(name='j-next')

    def test_interrupt_before_marker_creation_mutates_nothing(self):
        before = self.tree()
        real = t._create_at

        def stop(dirfd, name, data, mode=0o600):
            if name == t.ATTEMPT_MARKER:
                raise KeyboardInterrupt
            return real(dirfd, name, data, mode)

        with patch.object(t, '_create_at', stop):
            with self.assertRaises(KeyboardInterrupt):
                self.stage()
        self.assertEqual(self.tree(), before)

    def test_interrupt_after_marker_creation_retains_marker_and_refuses_next_stage(self):
        with patch.object(t, '_write_file', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.stage()
        self._assert_fail_closed()

    def test_interrupt_before_durable_completion_retains_marker_and_refuses_next_stage(self):
        real = t._Journal.append

        def stop(jself, **f):
            if f.get('kind') == 'complete':
                raise KeyboardInterrupt
            return real(jself, **f)

        with patch.object(t._Journal, 'append', stop):
            with self.assertRaises(KeyboardInterrupt):
                self.stage()
        self.assertNotIn('complete', [r['kind'] for r in self.records()])
        self._assert_fail_closed()

    def test_success_retains_marker_and_valid_completion_evidence(self):
        self.stage()
        self.assertTrue(self.MARKER.is_file())                    # permanent attempt marker
        text = (self.tmp / 'j' / 'journal.jsonl').read_text()
        self.assertTrue(text.endswith('\n'))
        self.assertEqual(json.loads(text.splitlines()[-1])['kind'], 'complete')

    def test_second_attempt_with_different_fixture_refuses_after_success_without_mutation(self):
        self.stage()
        before = self.tree()
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            self.stage(src=self.var_src, name='j2', admit_variant=True)
        self.assertEqual(self.tree(), before)

    def test_marker_is_never_removed_by_stage(self):
        real = os.unlink

        def guard(path, *a, **k):
            self.assertNotEqual(path, t.ATTEMPT_MARKER)
            return real(path, *a, **k)
        with patch.object(t.os, 'unlink', guard):
            self.stage()
        self.assertTrue(self.MARKER.is_file())

    def test_fsync_failure_or_interrupt_at_each_completion_boundary_cannot_reopen_admission(self):
        real = os.fsync
        counter = []

        def counting(fd):
            counter.append(1)
            return real(fd)
        with patch.object(t.os, 'fsync', counting):
            self.stage()
        total = len(counter)                                  # every sync of a full successful run
        for exc_type in (OSError, KeyboardInterrupt):
            for n in range(total - 9, total + 1):            # the completion boundaries
                self.setUp()
                calls = []

                def f(fd, _calls=calls, _n=n, _exc=exc_type):
                    _calls.append(1)
                    if len(_calls) == _n:
                        raise _exc('injected')
                    return real(fd)
                with self.subTest(exc=exc_type.__name__, fail_at=n):
                    with patch.object(t.os, 'fsync', f):
                        try:
                            self.stage()
                        except (OSError, KeyboardInterrupt, t.StagingIncomplete):
                            pass
                    self.assertTrue(self.MARKER.exists())
                    before = self.tree()
                    with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
                        self.stage(src=self.var_src, name='jx', admit_variant=True)
                    self.assertEqual(self.tree(), before)

    def test_unexpected_marker_entries_fail_closed(self):
        for make in (lambda m: m.write_bytes(b''), lambda m: m.write_text('garbage'),
                     lambda m: m.symlink_to('/nonexistent'), lambda m: m.mkdir()):
            self.setUp()
            self.MARKER.parent.mkdir(parents=True, exist_ok=True)
            make(self.MARKER)
            before = self.tree()
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
                self.stage()
            self.assertEqual(self.tree(), before)

    def _complete_write(self, behaviour):
        real = os.write

        def w(fd, data):
            if bytes(data).startswith(b'{"kind": "complete"'):
                return behaviour(fd, data, real)
            return real(fd, data)
        return patch.object(t.os, 'write', w)

    def test_short_writes_are_completed_before_completion_is_reported(self):
        with self._complete_write(lambda fd, d, real: real(fd, bytes(d)[:7])):
            self.stage()
        self.assertEqual(self.records()[-1]['kind'], 'complete')   # every line parses
        self.assertTrue(self.MARKER.exists())

    def _failed_completion(self, behaviour):
        with self._complete_write(behaviour):
            with self.assertRaises(t.StagingIncomplete):
                self.stage()
        self.assertTrue(self.MARKER.is_file())
        self.assertNotIn('"kind": "complete"', (self.tmp / 'j' / 'journal.jsonl').read_text())
        with self.assertRaisesRegex(t.TransferRefused, 'DEST_STAGE_ALREADY_ATTEMPTED'):
            self.stage(name='j-next')

    def test_zero_length_completion_write_fails_closed(self):
        self._failed_completion(lambda fd, d, real: 0)

    def test_failed_completion_write_fails_closed(self):
        def fail(fd, d, real):
            raise OSError('io')
        self._failed_completion(fail)

    def test_partial_completion_write_is_preserved_not_repaired(self):
        def partial_then_fail(fd, d, real):
            real(fd, bytes(d)[:9])
            raise OSError('io')
        self._failed_completion(partial_then_fail)
        self.assertIn('{"kind": \n{"error"', (self.tmp / 'j' / 'journal.jsonl').read_text())

    # ---- independent admission (bridge) -------------------------------------------------------
    def test_public_stage_has_no_override_surface(self):
        import inspect
        params = set(inspect.signature(t.stage).parameters)
        self.assertEqual(params, {'source', 'journal', 'operation', 'expected_device_uuid', 'admit_variant'})

    def test_duck_typed_or_forged_admission_is_refused_before_any_write(self):
        class Duck:
            def recheck(self, fd):
                pass
        before = self.tree()
        for fake in (Duck(), object(), mock.Mock()):
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_ADMISSION_INVALID'):
                self.stage(admission=fake)
        self.assertEqual(self.tree(), before)

    def test_isolated_root_equal_to_the_production_profile_never_uses_the_marker(self):
        before = self.tree()
        with patch.object(t, 'TEST_APP_PORTABLE', str(self.portable)):
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_ADMISSION_REQUIRED'):
                t._stage(self.base_src, self.user, self.tmp / 'jr', expected_device_uuid=UUID,
                         isolated_root=self.portable, process_probe=lambda: False)
            with self.assertRaisesRegex(t.TransferRefused, 'DEST_ADMISSION_REQUIRED'):
                t._stage(self.base_src, self.user, self.tmp / 'jr2', expected_device_uuid=UUID,
                         process_probe=lambda: False)
        self.assertEqual(self.tree(), before)


if __name__ == '__main__':
    unittest.main()
