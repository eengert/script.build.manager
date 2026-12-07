"""Offline qualification admission; real pinned public bytes, no Kodi runtime."""
import ast
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import os
import sys
import unittest
from unittest.mock import patch
import uuid

from tools import bm_item8_fixture as q
from resources.lib.build_library import (BuildLibrary, LibraryInstallTarget, LibrarySource,
    isolated_library_install_authority)
from resources.lib.frozen_install import validate_frozen_install_plan
from resources.lib.plan import ReadOnlyArtifactStore
from resources.lib.private_overlay import PrivateOverlayStore
from resources.lib.private_resource import StructuredPrivateValue


class Item8FixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frozen, cls.blobs = q.validate_inputs(q.ARCHIVE, q.PIL_XML)

    def setUp(self):
        self.output = Path('/private/tmp') / ('bm-item8-test-' + uuid.uuid4().hex)

    def tearDown(self):
        if self.output.is_symlink():
            self.output.unlink()
        elif self.output.exists():
            shutil.rmtree(self.output)

    def prepare(self):
        return q.prepare(archive=q.ARCHIVE, pil_xml=q.PIL_XML, output=self.output)

    def test_real_public_closure_and_platform_semantics(self):
        self.assertEqual(len(self.blobs), 6)
        nodes = {n.addon_id: n for n in self.frozen.addons}
        for aid, data in self.blobs.items():
            self.assertEqual(hashlib.sha256(data).hexdigest(), q.PACKAGES[aid][1])
        self.assertEqual(set(nodes), set(q.PACKAGES) | {'script.module.pil', 'xbmc.python', 'xbmc.core'})
        self.assertEqual(len(nodes), 9)
        self.assertTrue(nodes['script.module.pil'].platform_provided)
        self.assertIsNone(nodes['script.module.pil'].artifact)
        record = self.prepare()
        plan = validate_frozen_install_plan(self.frozen, ReadOnlyArtifactStore(self.output/'artifacts-store'))
        self.assertEqual(len(plan.strict_plan.install_order), 7)  # six packages + platform PIL; system nodes are not installed.
        self.assertEqual({n.addon_id for n in plan.executable_install_order}, set(q.PACKAGES))
        self.assertEqual(record['software_fingerprint'], self.frozen.fingerprint())

    def test_library_target_binding_and_no_runtime_records(self):
        record = self.prepare()
        library = BuildLibrary(str(self.output/'library'))
        target = LibraryInstallTarget(LibrarySource(library.root, record['entry_id']), q.PROFILE)
        with isolated_library_install_authority(library):
            target.load()
            for bad in [replace(target, device_profile_id='wrong'),
                        replace(target, source=replace(target.source, entry_id='0'*64))]:
                with self.assertRaises(Exception): bad.load()
        self.assertIsNone(library.current_applied_association())
        self.assertIsNone(library.pending_publication())
        names = {p.name for p in self.output.rglob('*')}
        self.assertFalse(any('transaction' in n or 'activation' in n or 'applied' in n for n in names))
        overlay = PrivateOverlayStore(self.output/'profile').load(q.OVERLAY)
        q.validate_authored_overlay(self.frozen, overlay)
        self.assertEqual(overlay.target_build_id, 'sha256:'+self.frozen.fingerprint())
        self.assertNotIn('empty_setting', (self.output/'provenance.json').read_text())

    def test_corrupt_or_substituted_package_rejected_before_output(self):
        original = q._read
        for replacement in [b'corrupt zip', self.blobs['script.module.requests']]:
            def read(path, limit):
                if path.name == q.PACKAGES['plugin.video.redlight'][1]+'.zip': return replacement
                return original(path, limit)
            with patch.object(q, '_read', side_effect=read):
                with self.assertRaises(Exception): self.prepare()
            self.assertFalse(self.output.exists())

    def test_retained_pil_missing_or_changed_fails_closed(self):
        with patch.object(q, '_read', side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                q.retained_pil_xml()
        with patch.object(q, '_read', return_value=b'{}'):
            with self.assertRaises(q.AdmissionError):
                q.retained_pil_xml()

    def test_wrong_platform_identity_version_type_or_dependency_refused(self):
        original = q._read
        xml = q.retained_pil_xml()
        for bad in [xml.replace(b'5.1.0', b'1.0.0'), xml.replace(b'script.module.pil', b'script.module.other'),
                    xml.replace(b'xbmc.python.module', b'xbmc.python.script'), xml.replace(b'3.0.0', b'9.0.0')]:
            with patch.object(q, 'retained_pil_xml', return_value=bad):
                with self.assertRaises(Exception): self.prepare()
            self.assertFalse(self.output.exists())

    def test_overlay_rejects_credentials_tokens_owner_schema_field_and_graph(self):
        _, overlay = q.material(self.frozen)
        resource = overlay.resources[0]
        bad_resources = [replace(resource, owner_addon_id='plugin.video.other'),
            replace(resource, schema_id='wrong'), replace(resource, addon_version='2.6.9'),
            replace(resource, values=(StructuredPrivateValue('pm.token','string','test-not-a-real-token'),)),
            replace(resource, values=(StructuredPrivateValue('pm.account_id','string','someone-private'),)),
            replace(resource, values=(StructuredPrivateValue('not.declared','string','value'),))]
        for bad in [replace(overlay, overlay_id='wrong'), replace(overlay, target_build_id='sha256:'+'0'*64),
                    *[replace(overlay, resources=(r,)) for r in bad_resources]]:
            with self.assertRaises(Exception): q.validate_authored_overlay(self.frozen, bad)
        changed = replace(self.frozen, addons=self.frozen.addons[:-1])
        with self.assertRaises(Exception): q.validate_authored_overlay(changed, overlay)

    def test_missing_or_incompatible_dependency_is_not_complete(self):
        self.prepare()
        store=ReadOnlyArtifactStore(self.output/'artifacts-store')
        root=next(n for n in self.frozen.addons if n.addon_id=='plugin.video.redlight')
        for dependency in ['script.module.pil','script.module.requests','xbmc.python']:
            with self.assertRaises(Exception):
                bad=replace(self.frozen,addons=tuple(n for n in self.frozen.addons if n.addon_id!=dependency))
                validate_frozen_install_plan(bad,store)
        edges=tuple(replace(e,min_version='99.0.0') if e.addon_id=='script.module.requests' else e
                    for e in root.dependency_edges)
        bad=replace(self.frozen,addons=tuple(replace(n,dependency_edges=edges) if n==root else n
                                            for n in self.frozen.addons))
        with self.assertRaises(Exception):q.validate_dependency_requirements(bad)

    def test_prepared_public_bundle_rejects_private_payload(self):
        from resources.lib.create_capture import PreparedPublicBundle
        bundle,_=q.material(self.frozen)
        bad=bundle.to_dict();bad['manifest']['private_overlay']['values']={'token':'not-a-real-token'}
        with self.assertRaises(Exception):PreparedPublicBundle(json.dumps(bad))
        bad=bundle.to_dict();bad['frozen']['source']['metadata']={'private':'not-a-real-secret'}
        with self.assertRaises(Exception):PreparedPublicBundle(json.dumps(bad))

    # -- corrected builtin closure (D-034). Target evidence below is SYNTHETIC: offline acceptance only,
    # never native runtime proof.

    def _old_graph(self):
        """The historical eight-node graph: no core node, Python without its core edge."""
        nodes = tuple(replace(n, dependency_edges=()) if n.addon_id == 'xbmc.python' else n
                      for n in self.frozen.addons if n.addon_id != 'xbmc.core')
        return replace(self.frozen, addons=nodes)

    def _with(self, mutate):
        return replace(self.frozen, addons=tuple(mutate(list(self.frozen.addons))))

    def test_corrected_graph_closure_and_unchanged_pins(self):
        nodes = {n.addon_id: n for n in self.frozen.addons}
        self.assertEqual(len(self.frozen.addons), 9)
        self.assertEqual({a: (n.version, n.artifact.sha256) for a, n in nodes.items() if a in q.PACKAGES},
                         dict(q.PACKAGES))
        pil, py, core = nodes['script.module.pil'], nodes['xbmc.python'], nodes['xbmc.core']
        self.assertTrue(pil.platform_provided and pil.version == '5.1.0' and pil.artifact is None)
        self.assertTrue(py.system and core.system and py.version == '3.0.0' and core.version == '0.1.0')
        self.assertIsNone(core.artifact)
        for n in (py, core):     # declared by the author, never claimed as observed or verified by Kodi
            self.assertIs(n.provenance, q.ProvenanceStatus.MANUAL_OR_UNKNOWN)
            self.assertEqual(dict(n.provenance_detail), {})
        self.assertEqual([(e.addon_id, e.min_version, e.optional) for e in py.dependency_edges],
                         [('xbmc.core', '0.1.0', False)])
        self.assertEqual(core.dependency_edges, ())
        self.assertNotEqual(self.frozen.fingerprint(), self._old_graph().fingerprint())
        q.validate_builtin_closure(self.frozen)
        with self.assertRaises(q.AdmissionError):
            q.validate_builtin_closure(self._old_graph())

    def test_preparation_refuses_missing_or_misclassified_builtin_closure(self):
        def no_core(n): return [x for x in n if x.addon_id != 'xbmc.core']
        def no_edge(n): return [replace(x, dependency_edges=()) if x.addon_id == 'xbmc.python' else x for x in n]
        def dup_core(n): return n + [next(x for x in n if x.addon_id == 'xbmc.core')]
        def opt_edge(n): return [replace(x, dependency_edges=(replace(x.dependency_edges[0], optional=True),))
                                 if x.addon_id == 'xbmc.python' else x for x in n]
        def old_min(n): return [replace(x, dependency_edges=(replace(x.dependency_edges[0], min_version='9.9.9'),))
                                if x.addon_id == 'xbmc.python' else x for x in n]
        def no_min(n): return [replace(x, dependency_edges=(replace(x.dependency_edges[0], min_version=''),))
                               if x.addon_id == 'xbmc.python' else x for x in n]
        def core_user(n): return [replace(x, system=False) if x.addon_id == 'xbmc.core' else x for x in n]
        def core_platform(n): return [replace(x, system=False, platform_provided=True, status=q.CaptureStatus.PLATFORM_PROVIDED) if x.addon_id == 'xbmc.core' else x for x in n]
        def core_ver(n): return [replace(x, version='0.0.1') if x.addon_id == 'xbmc.core' else x for x in n]
        def core_status(n): return [replace(x, status=q.CaptureStatus.COMPLETE) if x.addon_id == 'xbmc.core' else x for x in n]
        def py_user(n): return [replace(x, system=False) if x.addon_id == 'xbmc.python' else x for x in n]
        def py_ver(n): return [replace(x, version='3.0.1') if x.addon_id == 'xbmc.python' else x for x in n]
        def extra_edge(n): return [replace(x, dependency_edges=x.dependency_edges + (q.DependencyEdge('xbmc.core', '0.1.0'),))
                                   if x.addon_id == 'xbmc.python' else x for x in n]
        def core_edges(n): return [replace(x, dependency_edges=(q.DependencyEdge('xbmc.python', '3.0.0'),))
                                   if x.addon_id == 'xbmc.core' else x for x in n]
        def core_optional(n): return [replace(x, optional=True, status=q.CaptureStatus.MISSING) if x.addon_id == 'xbmc.core' else x for x in n]
        def core_type(n): return [replace(x, addon_type='xbmc.python.module') if x.addon_id == 'xbmc.core' else x for x in n]
        def core_disabled(n): return [replace(x, desired_enabled=False) if x.addon_id == 'xbmc.core' else x for x in n]
        def py_optional(n): return [replace(x, optional=True) if x.addon_id == 'xbmc.python' else x for x in n]
        for name, mutate in [('core_optional', core_optional), ('core_type', core_type), ('core_disabled', core_disabled),
                             ('python_optional', py_optional), ('no_core', no_core), ('no_edge', no_edge), ('dup_core', dup_core), ('opt_edge', opt_edge),
                             ('min_above_core', old_min), ('no_min', no_min), ('core_user', core_user),
                             ('core_platform', core_platform), ('core_version', core_ver), ('core_status', core_status),
                             ('py_user', py_user), ('py_version', py_ver), ('dup_edge', extra_edge), ('core_edges', core_edges)]:
            with self.subTest(name):
                with self.assertRaises(q.AdmissionError):
                    q.validate_builtin_closure(self._with(mutate))

    def test_preparers_refuse_an_incomplete_authored_graph(self):
        from tools import bm_item8_fixture_variant as v
        old = self._old_graph()
        for prepare in (q.prepare, v.prepare):
            with patch.object(q, 'validate_inputs', return_value=(old, self.blobs)):
                with self.assertRaises(q.AdmissionError):
                    prepare(archive=q.ARCHIVE, pil_xml=q.PIL_XML, output=self.output)
            self.assertFalse(self.output.exists())     # refused before any output exists

    def _platform_check(self, frozen, backend=None, skipped=frozenset()):
        from resources.lib.frozen_install import (InMemoryFrozenArtifactBackend, FrozenInstalledAddon,
                                                  verify_platform_requirements, _planned_versions)
        from resources.lib.frozen import InstalledMetadata, InstalledOrigin
        from tests.builtin_evidence import SyntheticBuiltinBackend   # SYNTHETIC evidence, not Kodi
        if backend is None:
            backend = SyntheticBuiltinBackend()
        backend.installed['script.module.pil'] = FrozenInstalledAddon('script.module.pil', '5.1.0', True)
        backend.platform_metadata['script.module.pil'] = InstalledMetadata(q.retained_pil_xml(), InstalledOrigin.APPLICATION)
        if not self.output.exists():
            self.prepare()
        plan = validate_frozen_install_plan(frozen, ReadOnlyArtifactStore(self.output / 'artifacts-store'))
        return plan, backend, verify_platform_requirements(
            plan.strict_plan, backend, planned_versions=_planned_versions(plan.strict_plan, {}), skipped=skipped)

    def test_real_platform_verifier_rejects_old_graph_and_accepts_corrected_graph(self):
        from resources.lib.frozen_install import FrozenPlatformRequirementError
        with self.assertRaises(FrozenPlatformRequirementError) as raised:
            self._platform_check(self._old_graph())
        self.assertIn('xbmc.core', str(raised.exception))
        plan, backend, versions = self._platform_check(self.frozen)
        self.assertEqual(dict(versions), {'script.module.pil': '5.1.0'})
        self.assertEqual(versions.builtin_versions, {'xbmc.python': '3.0.1', 'xbmc.core': '0.1.0'})
        self.assertIn(('xbmc.core', '0.1.0'), backend.builtin_checks)
        # System and platform nodes are never frozen ZIPs: exactly the six public packages are executable.
        self.assertEqual({n.addon_id for n in plan.executable_install_order}, set(q.PACKAGES))
        self.assertEqual(backend.install_calls, [])

    def test_platform_verification_still_fails_closed_without_valid_evidence(self):
        from resources.lib.frozen_install import (FrozenPlatformRequirementError, FrozenInstalledAddon)
        from tests.builtin_evidence import SyntheticBuiltinBackend
        for name, tamper in [
                ('python withheld', lambda b: b.builtin_state.pop('xbmc.python')),
                ('core withheld', lambda b: b.builtin_state.pop('xbmc.core')),
                ('core disabled', lambda b: b.builtin_state.__setitem__('xbmc.core', FrozenInstalledAddon('xbmc.core', '0.1.0', False))),
                ('core broken', lambda b: b.builtin_state.__setitem__('xbmc.core', FrozenInstalledAddon('xbmc.core', '0.1.0', True, True))),
                ('core abi above version', lambda b: b.builtin_abis.__setitem__('xbmc.core', '9.0')),
                ('python abi above version', lambda b: b.builtin_abis.__setitem__('xbmc.python', '9.0.0'))]:
            with self.subTest(name):
                backend = SyntheticBuiltinBackend(); tamper(backend)
                with self.assertRaises(FrozenPlatformRequirementError):
                    self._platform_check(self.frozen, backend)
                shutil.rmtree(self.output)
        with self.subTest('pil independently verified'):
            from resources.lib.frozen_install import verify_platform_requirements, _planned_versions
            backend = SyntheticBuiltinBackend()
            self.prepare()
            plan = validate_frozen_install_plan(self.frozen, ReadOnlyArtifactStore(self.output / 'artifacts-store'))
            with self.assertRaises(FrozenPlatformRequirementError):      # no PIL evidence at all
                verify_platform_requirements(plan.strict_plan, backend,
                                             planned_versions=_planned_versions(plan.strict_plan, {}))

    def _planner(self, record, backend, frozen=None):
        from tests.test_plan import PlanHarness
        from resources.lib.frozen_install import FrozenInstalledAddon
        from resources.lib.frozen import InstalledMetadata, InstalledOrigin
        from resources.lib.plan import BuildPlanService, PlanOwners
        h = PlanHarness(self, with_private=False, with_resource=False)
        bundle, _ = q.material(self.frozen)
        h.desired = q.resolve_manifest(q.validate_manifest(bundle.to_dict()['manifest']), q.PROFILE)
        h.frozen = frozen or self.frozen
        h.kodi.addons.pop('plugin.video.redlight', None); h.deps.installed.pop('plugin.video.redlight', None)
        for aid, version in [('script.module.pil', '5.1.0'), ('xbmc.python', '3.0.1')]:
            if aid == 'script.module.pil':
                backend.installed[aid] = FrozenInstalledAddon(aid, version, True)
            h.kodi.addons[aid] = (version, True)
            h.deps.installed[aid] = (version, True)
        backend.platform_metadata['script.module.pil'] = InstalledMetadata(q.retained_pil_xml(), InstalledOrigin.APPLICATION)
        library = BuildLibrary(str(self.output / 'library'))
        overlay_store = PrivateOverlayStore(self.output / 'profile')
        owners = h.owners(overlay_loader=overlay_store.read_snapshot)
        service = BuildPlanService(PlanOwners(owners, ReadOnlyArtifactStore(self.output / 'artifacts-store'),
                                              h.details, backend))
        return service.preview(library.plan_target(record['entry_id'], q.PROFILE))

    def test_production_preview_reaches_changes_ready_with_synthetic_target_evidence(self):
        from resources.lib.plan import PlanState, BlockerCode
        from tests.builtin_evidence import SyntheticBuiltinBackend
        record = self.prepare()
        plan = self._planner(record, SyntheticBuiltinBackend())
        self.assertEqual(plan.state, PlanState.CHANGES_READY, plan.to_safe_dict())
        self.assertFalse(plan.blockers)
        self.assertIsNotNone(plan.review)
        self.assertNotIn(BlockerCode.SOFTWARE_PLAN_INVALID, [b.code for b in plan.blockers])
        installed = {r.addon_id for r in plan.software if r.action.value == 'install_exact'}
        self.assertEqual(installed, set(q.PACKAGES), [(r.addon_id, r.action) for r in plan.software])
        self.assertTrue(plan.restart.expectation.value == 'expected')

    def test_production_preview_blocks_without_valid_builtin_evidence(self):
        from resources.lib.plan import BlockerCode
        from resources.lib.frozen_install import FrozenInstalledAddon
        from tests.builtin_evidence import SyntheticBuiltinBackend
        record = self.prepare()
        for name, tamper in [('core withheld', lambda b: b.builtin_state.pop('xbmc.core')),
                             ('python withheld', lambda b: b.builtin_state.pop('xbmc.python')),
                             ('core disabled', lambda b: b.builtin_state.__setitem__(
                                 'xbmc.core', FrozenInstalledAddon('xbmc.core', '0.1.0', False)))]:
            with self.subTest(name):
                backend = SyntheticBuiltinBackend(); tamper(backend)
                plan = self._planner(record, backend)
                self.assertIn(BlockerCode.SOFTWARE_PLAN_INVALID, [b.code for b in plan.blockers])
                self.assertIsNone(plan.review)

    def test_historical_old_graph_is_still_blocked_by_the_production_planner(self):
        """The eight-node graph of the failed native attempt stays SOFTWARE_PLAN_INVALID.

        Complete synthetic evidence is supplied for every builtin, so only the missing graph node can
        cause the block. The old graph is registered by bypassing the new preparation guard (test only).
        """
        from resources.lib.plan import BlockerCode
        from tests.builtin_evidence import SyntheticBuiltinBackend
        old = self._old_graph()
        with patch.object(q, 'validate_inputs', return_value=(old, self.blobs)), \
             patch.object(q, 'validate_builtin_closure', lambda f: None):
            record = self.prepare()
        self.assertEqual(record['software_fingerprint'], old.fingerprint())
        plan = self._planner(record, SyntheticBuiltinBackend(), frozen=old)
        self.assertIn(BlockerCode.SOFTWARE_PLAN_INVALID, [b.code for b in plan.blockers])
        self.assertIsNone(plan.review)

    def test_unsafe_and_profile_paths_rejected_before_any_read(self):
        for output in [Path('relative'), Path('/Applications/Kodi Build Manager Test.app/Contents/Resources/Kodi/portable_data'),
                       Path('/private/tmp/elsewhere'), Path('/private/tmp/bm-item8-x/../escape')]:
            with patch.object(q, 'validate_inputs', side_effect=AssertionError('must not read')):
                with self.assertRaises(Exception): q.prepare(archive=q.ARCHIVE, pil_xml=q.PIL_XML, output=output)
        with patch.object(q, '_read', side_effect=AssertionError('must not read')):
            for archive in [Path('/Applications/Kodi.app'),Path('/Applications/Kodi Build Manager Test.app/Contents/Resources/Kodi/portable_data.bm-original-f8e47c62a19b43d0b75609a26c1e8f34')]:
                with self.assertRaises(Exception):q.validate_inputs(archive, q.PIL_XML)

    def test_symlink_input_and_output_refused(self):
        with tempfile.TemporaryDirectory(prefix='bm-item8-links-',dir='/private/tmp') as d:
            p=Path(d); (p/'link').symlink_to(p/'target'); (p/'target').write_bytes(b'x')
            with self.assertRaises(Exception): q._read(p/'link', 50)
            (p/'ancestor').symlink_to(p,target_is_directory=True)
            with self.assertRaises(Exception):q._read(p/'ancestor'/'target',50)
            self.output.symlink_to(p,target_is_directory=True)
            with self.assertRaises(Exception):self.prepare()
            self.assertEqual((p/'target').read_bytes(),b'x')

    def test_repeat_preserves_library_and_evidence(self):
        self.prepare()
        before={str(p.relative_to(self.output)):p.read_bytes() for p in self.output.rglob('*') if p.is_file()}
        with self.assertRaises(FileExistsError): self.prepare()
        after={str(p.relative_to(self.output)):p.read_bytes() for p in self.output.rglob('*') if p.is_file()}
        self.assertEqual(before,after)

    def test_interruption_retains_incomplete_unselected_output_and_refuses_retry(self):
        with patch.object(q.PrivateOverlayStore,'save',side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):self.prepare()
        self.assertTrue(self.output.is_dir())
        library=BuildLibrary(str(self.output/'library'))
        self.assertEqual(len(library.list_builds()),1)
        self.assertFalse((self.output/'provenance.json').exists())
        self.assertFalse((self.output/'library/selection.json').exists())
        with self.assertRaises(FileExistsError): self.prepare()

    def test_no_capture_or_runtime_api_calls_in_preparer(self):
        tree=ast.parse(Path(q.__file__).read_text())
        calls={n.func.attr if isinstance(n.func,ast.Attribute) else n.func.id
               for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,(ast.Attribute,ast.Name))}
        self.assertFalse(calls & {'capture','competing_operation','verify_restart','install_target',
                                'set_addon_enabled','record_applied','transition_expected'})

    def test_absolute_write_targets_are_only_owned_temporary_roots(self):
        # Initialize stdlib's temp-directory discovery before auditing this
        # operation; its one-time write/delete probe is not fixture output.
        scratch_prefix=str(Path(tempfile.gettempdir()).resolve()/'bm-create-public-')
        events=[]
        active=[True]
        def audit(event,args):
            if not active[0]:return
            if event=='open' and isinstance(args[0],str) and args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT):
                events.append(args[0])
            elif event=='os.mkdir' and isinstance(args[0],str):events.append(args[0])
        sys.addaudithook(audit)
        try:self.prepare()
        finally:active[0]=False
        for name in events:
            if os.path.isabs(name):
                name=str(Path(name).resolve())
                self.assertTrue(name.startswith(str(self.output)+'/') or name==str(self.output)
                                or name.startswith(scratch_prefix),name)

    def test_package_auth_guard_rejects_the_selected_unauthenticated_sentinel(self):
        import io,zipfile
        with zipfile.ZipFile(io.BytesIO(self.blobs['plugin.video.redlight'])) as z:
            source=z.read('plugin.video.redlight/resources/lib/modules/settings.py').decode()
        module=ast.parse(source)
        node=next(n for n in module.body if isinstance(n,ast.FunctionDef)
                  and n.name=='authorized_debrid_check')
        # Execute only the audited three-line pure predicate, never the package
        # module, imports, service, initializer or any networking implementation.
        scope={'get_setting':lambda key:'empty_setting'}
        exec(compile(ast.Module(body=[node],type_ignores=[]),'<public auth predicate>','exec'),scope)
        self.assertFalse(scope['authorized_debrid_check']('pm'))


if __name__ == '__main__': unittest.main()
