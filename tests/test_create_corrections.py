"""0.1.1 Create corrections: exclusion graph traversal, cancellation survival, progress phases, wording.

Dependency tests run the real ``capture_frozen_build`` and the real workflow over in-memory
inventories; nothing about the exclusion result is mocked.
"""
import tempfile
import unittest
from pathlib import Path

from resources.lib.artifacts import ArtifactStore
from resources.lib.frozen import CaptureStatus, InMemoryInventoryBackend, capture_frozen_build
from tests.test_frozen import _addon, _xml, _zip


def capture(addons, xml, roots, excluded=()):
    """Real capture over an inventory whose every add-on is in the package cache."""
    packages = {(a['addonid'], '1.0.0'): [(a['addonid'] + '.zip', _zip(a['addonid'], xml_bytes=xml[a['addonid']]))]
                for a in addons}
    kwargs = {'excluded_addon_ids': tuple(excluded)} if excluded else {}
    with tempfile.TemporaryDirectory() as directory:
        return capture_frozen_build(
            backend=InMemoryInventoryBackend(addons, xml, package_cache=packages),
            store=ArtifactStore(Path(directory)), root_addon_ids=list(roots), build_id='b', name='n',
            created_at='2026-01-01T00:00:00Z', **kwargs)


def graph(edges, ids):
    """edges: {parent: ((child, optional), ...)}"""
    addons = [_addon(i) for i in ids]
    xml = {i: _xml(i, imports=tuple((c, '1.0.0', o) for c, o in edges.get(i, ()))) for i in ids}
    return addons, xml


class ExclusionTraversalTests(unittest.TestCase):
    def test_baseline_without_exclusion_still_captures_optional_dependencies(self):
        addons, xml = graph({'r': (('lib', False), ('opt', True))}, ['r', 'lib', 'opt'])
        result = capture(addons, xml, ['r'])
        self.assertEqual([n.addon_id for n in result.manifest.addons], ['lib', 'opt', 'r'])

    def test_excluded_optional_dependency_does_not_re_enter_the_closure(self):
        addons, xml = graph({'r': (('lib', False), ('opt', True))}, ['r', 'lib', 'opt'])
        result = capture(addons, xml, ['r'], excluded=['opt'])
        self.assertTrue(result.complete, result.errors)
        self.assertEqual([n.addon_id for n in result.manifest.addons], ['lib', 'r'])

    def test_dependency_metadata_stays_truthful_after_an_exclusion(self):
        addons, xml = graph({'r': (('lib', False), ('opt', True))}, ['r', 'lib', 'opt'])
        root = next(n for n in capture(addons, xml, ['r'], excluded=['opt']).manifest.addons if n.addon_id == 'r')
        self.assertEqual(root.required_dependency_ids, ('lib',))
        self.assertEqual(root.optional_dependency_ids, ('opt',))      # still declared, simply not captured

    def test_exclusion_through_a_second_optional_path_is_also_blocked(self):
        addons, xml = graph({'r': (('a', True), ('b', True)), 'a': (('opt', True),), 'b': (('opt', True),)},
                            ['r', 'a', 'b', 'opt'])
        result = capture(addons, xml, ['r'], excluded=['opt'])
        self.assertNotIn('opt', [n.addon_id for n in result.manifest.addons])

    def test_optional_add_on_that_requires_an_excluded_package_is_pruned_with_its_exclusive_dependencies(self):
        addons, xml = graph({'r': (('lib', False), ('mid', True)), 'mid': (('opt', False), ('only.mid', False))},
                            ['r', 'lib', 'mid', 'opt', 'only.mid'])
        result = capture(addons, xml, ['r'], excluded=['opt'])
        self.assertTrue(result.complete, result.errors)
        self.assertEqual([n.addon_id for n in result.manifest.addons], ['lib', 'r'])

    def test_a_pruned_add_on_keeps_a_dependency_that_another_kept_add_on_needs(self):
        addons, xml = graph({'r': (('lib', False), ('mid', True)), 'mid': (('opt', False), ('lib', False))},
                            ['r', 'lib', 'mid', 'opt'])
        result = capture(addons, xml, ['r'], excluded=['opt'])
        self.assertEqual([n.addon_id for n in result.manifest.addons], ['lib', 'r'])

    def test_a_required_path_to_an_excluded_package_is_never_a_silent_build(self):
        addons, xml = graph({'r': (('opt', False),)}, ['r', 'opt'])
        result = capture(addons, xml, ['r'], excluded=['opt'])
        self.assertFalse(result.complete)
        self.assertIn('excluded_required', result.diagnostic_categories)


class PlanMatchesRealCaptureTests(unittest.TestCase):
    """_exclusion_plan (what the user is told and what config is dropped) must agree with the real traversal."""

    GRAPHS = (
        ({'r': (('lib', False), ('opt', True))}, ['r', 'lib', 'opt'], ['r'], ['opt']),
        ({'r': (('lib', False), ('mid', True)), 'mid': (('opt', False), ('only.mid', False))},
         ['r', 'lib', 'mid', 'opt', 'only.mid'], ['r'], ['opt']),
        ({'r': (('lib', False), ('mid', True)), 'mid': (('opt', False), ('lib', False))},
         ['r', 'lib', 'mid', 'opt'], ['r'], ['opt']),
        ({'a': (('lib', False),), 'b': (('x', False),), 'x': (('lib', False),)},
         ['a', 'b', 'x', 'lib'], ['a', 'b'], ['x']),
        ({'r': (('a', True), ('b', True)), 'a': (('opt', True),), 'b': (('opt', True),)},
         ['r', 'a', 'b', 'opt'], ['r'], ['opt']),
        ({'a': (('lib', False),), 'b': (('lib', False),)}, ['a', 'b', 'lib'], ['a', 'b'], ['a']),
    )

    def request(self, roots):
        from types import SimpleNamespace
        return SimpleNamespace(root_addon_ids=tuple(roots), expected_active_skin='', include_active_skin=False,
            public_capture=SimpleNamespace(settings=(), files=()), private_settings=(), private_resources=(),
            private_overlay_id='')

    def test_plan_and_real_capture_agree_on_what_stays(self):
        from unittest import mock
        from types import SimpleNamespace
        from resources.lib.create_workflow import _exclusion_plan
        for edges, ids, roots, excluded in self.GRAPHS:
            with self.subTest(edges=edges, excluded=excluded):
                addons, xml = graph(edges, ids)
                full = capture(addons, xml, roots)
                parents = tuple((n.addon_id, tuple(sorted(e.addon_id for e in n.dependency_edges if not e.optional)),
                                 tuple(sorted(e.addon_id for e in n.dependency_edges if e.optional)))
                                for n in full.manifest.addons)
                with mock.patch('resources.lib.create_workflow.replace',
                                side_effect=lambda r, **k: SimpleNamespace(**{**vars(r), **k})), \
                        mock.patch('resources.lib.create_workflow.PublicCaptureSpecification',
                                   side_effect=lambda **k: SimpleNamespace(**k)):
                    plan = _exclusion_plan(self.request(roots), SimpleNamespace(dependency_parents=parents), excluded)
                if plan is None:
                    continue
                new_request, removed, dependents, left_out = plan
                after = capture(addons, xml, new_request.root_addon_ids, excluded=left_out)
                self.assertTrue(after.complete, after.errors)
                kept = {n.addon_id for n in after.manifest.addons}
                self.assertFalse(set(left_out) & kept)
                self.assertTrue(set(new_request.root_addon_ids) <= kept)
                self.assertFalse(set(excluded) & kept)
                # Everything left out is either named in the request or only reachable through what was.
                for item in set(ids) - kept:
                    self.assertTrue(item in left_out or item in ('only.mid',), item)


class ConfigurationAfterExclusionTests(unittest.TestCase):
    """Settings and private resources follow the add-ons that remain in the build."""

    def request(self):
        from types import SimpleNamespace
        target = lambda owner, key: SimpleNamespace(addon_id=owner, key=key)
        resource = lambda owner: SimpleNamespace(owner_addon_id=owner)
        return SimpleNamespace(root_addon_ids=('r',), expected_active_skin='', include_active_skin=False,
            public_capture=SimpleNamespace(settings=(target('r', 'a'), target('mid', 'b'), target('only.mid', 'c')), files=('f',)),
            private_settings=(target('r', 'p'), target('mid', 'q')),
            private_resources=(resource('r'), resource('only.mid')), private_overlay_id='overlay')

    def plan(self, excluded=('opt',)):
        from unittest import mock
        from types import SimpleNamespace
        from resources.lib.create_workflow import _exclusion_plan
        parents = (('r', ('lib',), ('mid',)), ('mid', ('opt', 'only.mid'), ()), ('lib', (), ()), ('opt', (), ()), ('only.mid', (), ()))
        with mock.patch('resources.lib.create_workflow.replace', side_effect=lambda r, **k: SimpleNamespace(**{**vars(r), **k})), \
                mock.patch('resources.lib.create_workflow.PublicCaptureSpecification', side_effect=lambda **k: SimpleNamespace(**k)):
            return _exclusion_plan(self.request(), SimpleNamespace(dependency_parents=parents), excluded)

    def test_settings_of_pruned_and_orphaned_add_ons_are_dropped_and_the_rest_kept(self):
        new_request, _, _, _ = self.plan()
        self.assertEqual([t.addon_id for t in new_request.public_capture.settings], ['r'])
        self.assertEqual(new_request.public_capture.files, ('f',))
        self.assertEqual([t.addon_id for t in new_request.private_settings], ['r'])
        self.assertEqual([r.owner_addon_id for r in new_request.private_resources], ['r'])
        self.assertEqual(new_request.private_overlay_id, 'overlay')

    def test_overlay_is_released_when_no_private_selection_remains(self):
        from types import SimpleNamespace
        request = self.request()
        request.private_settings = (SimpleNamespace(addon_id='mid', key='q'),)
        request.private_resources = ()
        self.request = lambda: request
        new_request, _, _, _ = self.plan()
        self.assertEqual((new_request.private_settings, new_request.private_resources, new_request.private_overlay_id), ((), (), ''))


class WorkflowExclusionTests(unittest.TestCase):
    """The reported defect end to end: excluding an optional dependency must not let it back in."""

    def setUp(self):
        from resources.lib.create_capture import CreateBuildCaptureEngine
        from resources.lib.create_workflow import CreateBuildWorkflow
        from tests.test_create_workflow import DEP, ROOT
        from tests.test_local_capture_fallback import CreateIntegrationTests, LocalBackend, frozen_zip
        CreateIntegrationTests.setUp(self)
        base, self.opt = self.base, 'script.module.opt'
        rows = list(base.inventory.addons) + [_addon(self.opt)]
        xml = dict(base.inventory.addon_xml)
        xml[ROOT] = _xml(ROOT, imports=((DEP, '1.0.0', False), (self.opt, '1.0.0', True)))
        xml[self.opt] = _xml(self.opt)
        cache = {(a, '1.0.0'): ((a + '.zip', frozen_zip(a)),) for a in (DEP, 'skin.demo', ROOT)}
        LocalBackend.ROOT = self.opt
        self.addCleanup(setattr, LocalBackend, 'ROOT', 'plugin.demo')
        base.inventory = LocalBackend(rows, xml, package_cache=cache)
        base.engine = CreateBuildCaptureEngine(inventory=base.inventory, artifact_store=base.artifacts,
            configuration=base.config, inspect_state=lambda: base.state)
        base.factory.return_value = base.engine
        self.workflow = CreateBuildWorkflow(inventory=base.inventory, inspect_state=lambda: base.state,
            library=base.library, engine_factory=base.factory, private_store_factory=base.private_factory,
            catalog=base.workflow.catalog, clock=base.clock)
        base.session = self.workflow.open('Current device')
        base.session.name = 'My Build'
        base.session.include_private = False

    def test_offering_and_excluding_an_optional_dependency_saves_a_build_without_it(self):
        from resources.lib.create_workflow import LocalCaptureDecision
        offered = []
        self.workflow.confirm_local_capture = lambda c: offered.append(c) or LocalCaptureDecision((), tuple(c))
        terminal = self.workflow.execute(self.workflow.preview(self.base.session))
        self.assertEqual(offered, [((self.opt, '1.0.0'),)])
        self.assertEqual(terminal.string_id, 32736)               # baseline: 32730, the package re-entered
        self.assertEqual(terminal.excluded_ids, (self.opt,))
        self.assertIsNone(self.base.artifacts.find(self.opt, '1.0.0'))
        self.assertEqual(len(self.base.entries()), 1)

    def test_packaging_it_instead_still_saves_with_a_disclosed_local_copy(self):
        self.workflow.confirm_local_capture = lambda c: tuple(c)
        terminal = self.workflow.execute(self.workflow.preview(self.base.session))
        self.assertEqual((terminal.string_id, terminal.local_copy_count, terminal.excluded_ids), (32736, 1, ()))


def _fakes():
    from tests.test_create_consent_modal import FakeGui, strings
    return FakeGui, strings


class CancellationSurvivalTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from resources.lib.ui.native_dialogs import NativeDialogs
        from resources.lib.ui.progress import ModalProgress
        from tests.test_create_dialogs import Addon
        FakeGui, strings = _fakes()
        self.gui = FakeGui()
        self.progress = ModalProgress(self.gui, strings(), keeper=False)
        self.consent = Mock(return_value='package')
        self.dialogs = SimpleNamespace(consent=self.consent, confirmation=Mock(return_value=True))
        self.ui = NativeDialogs(Addon(), Mock(), lambda ms: None, progress=self.progress, create_dialogs=self.dialogs)
        self.Addon = Addon

    def flow(self, behaviour):
        from types import SimpleNamespace
        flow = SimpleNamespace(confirm_local_capture=None, confirm_exclusions=None)
        flow.execute = lambda preview, progress=None, should_cancel=None, begin_saving=None: behaviour(flow, progress, should_cancel)
        return flow

    def test_a_pending_cancel_survives_suspend_and_recreation_of_the_handle(self):
        self.progress.begin(32100, 32920)
        self.gui.dialogs[0].cancel = True
        saved = self.progress.suspend()
        self.progress.resume(saved)
        self.assertEqual(len(self.gui.dialogs), 2)
        self.assertFalse(self.gui.dialogs[1].cancel)              # the new native handle knows nothing
        self.assertTrue(self.progress.cancelled())                # ...but the request is remembered
        self.assertEqual(self.gui.dialogs[1].updates[-1][1], self.Addon.strings[32924])

    def test_cancel_is_checked_before_consent_and_no_consent_is_shown(self):
        from resources.lib.create_workflow import CreateCancelled
        def run(f, p, c):
            self.gui.dialogs[0].cancel = True
            f.confirm_local_capture((('a.b', '1.0'),))
        with self.assertRaises(CreateCancelled):
            self.ui.run_create(self.flow(run), object())
        self.assertEqual(self.consent.call_count, 0)
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1)])

    def test_cancel_is_checked_before_the_dependent_exclusion_question(self):
        from resources.lib.create_workflow import CreateCancelled
        def run(f, p, c):
            self.gui.dialogs[0].cancel = True
            f.confirm_exclusions(('x',), ('y',))
        with self.assertRaises(CreateCancelled):
            self.ui.run_create(self.flow(run), object())
        self.assertEqual(self.dialogs.confirmation.call_count, 0)

    def test_declining_dependent_exclusions_does_not_reopen_progress(self):
        self.dialogs.confirmation.return_value = False
        seen = []
        def run(f, p, c):
            seen.append(f.confirm_exclusions(('x',), ('y',)))
            seen.append(self.progress.active)
            from resources.lib.create_workflow import CreateTerminal
            return CreateTerminal(32923)
        self.ui.run_create(self.flow(run), object())
        self.assertEqual(seen, [False, False])
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1)])

    def test_cancel_after_consent_is_honoured_before_more_work(self):
        from resources.lib.create_workflow import CreateTerminal
        state = {'second_capture': False}
        def run(f, p, c):
            f.confirm_local_capture((('a.b', '1.0'),))
            if c():
                return CreateTerminal(32923)
            state['second_capture'] = True
            return CreateTerminal(32736)
        # the user pressed Cancel just before the consent dialog replaced the progress dialog
        original = self.consent.side_effect
        self.consent.side_effect = lambda *a, **k: setattr(self.progress, '_cancel_requested', True) or 'package'
        self.assertEqual(self.ui.run_create(self.flow(run), object()).string_id, 32923)
        self.assertFalse(state['second_capture'])

    def test_workflow_checkpoints_before_consent_after_consent_and_before_saving(self):
        from tests.test_create_consent_modal import FlowTests
        for when in ('before_consent', 'after_consent', 'before_saving'):
            with self.subTest(when=when):
                case = FlowTests('test_package_local_copy_saves_and_discloses')
                case.setUp()
                self.addCleanup(case.doCleanups)
                events, asked = [], []
                flags = {'cancel': False}
                def consent(candidates, flags=flags, asked=asked, when=when):
                    asked.append(1)
                    if when == 'after_consent':
                        flags['cancel'] = True
                    return tuple(candidates)
                case.workflow.confirm_local_capture = consent
                def poll(flags=flags, events=events, when=when):
                    if when == 'before_consent' and not asked and events:
                        return True
                    if when == 'before_saving' and ('checking',) in events:
                        return True
                    return flags['cancel']
                terminal = case.workflow.execute(case.preview(), progress=events.append, should_cancel=poll)
                self.assertEqual(terminal.string_id, 32923)
                self.assertEqual(list(case.base.entries()), [])
                self.assertNotIn(('saving',), events)
                if when == 'before_consent':
                    self.assertEqual(asked, [])


class KeeperTests(unittest.TestCase):
    def setUp(self):
        from resources.lib.ui.progress import ModalProgress
        from tests.test_create_dialogs import Addon
        FakeGui, strings = _fakes()
        self.gui = FakeGui()
        self.progress = ModalProgress(self.gui, strings(), keeper=False)
        self.Addon = Addon

    def test_ignored_cancel_on_a_non_cancellable_operation_never_leaves_the_screen_blank(self):
        self.progress.begin(32101, 32926, cancellable=False)
        self.gui.dialogs[0].cancel = True                       # Kodi would dismiss the native dialog now
        self.assertTrue(self.progress.keep_visible())
        self.assertTrue(self.progress.active)
        self.assertEqual((self.gui.dialogs[0].closed, len(self.gui.dialogs)), (1, 2))
        self.assertFalse(self.gui.dialogs[1].cancel)
        self.assertEqual(self.gui.dialogs[1].updates[-1][1], self.Addon.strings[32926])
        self.assertEqual(self.progress.ignored_cancels, 1)
        self.assertFalse(self.progress.cancelled())

    def test_cancel_after_the_saving_lock_is_ignored_and_the_dialog_stays(self):
        self.progress.begin(32100, 32920)
        self.progress.lock_cancel()
        self.gui.dialogs[0].cancel = True
        self.progress.keep_visible()
        self.assertTrue(self.progress.active)
        self.assertEqual(self.gui.dialogs[-1].updates[-1][1], self.Addon.strings[32925])
        self.assertFalse(self.progress.cancelled())

    def test_a_cancellable_cancel_is_remembered_and_the_dialog_says_it_is_waiting(self):
        self.progress.begin(32100, 32920)
        self.gui.dialogs[0].cancel = True
        self.progress.keep_visible()
        self.assertTrue(self.progress.active)
        self.assertEqual(self.gui.dialogs[-1].updates[-1][1], self.Addon.strings[32924])
        self.assertTrue(self.progress.cancelled())

    def test_work_continues_while_the_dialog_is_kept_and_everything_closes_at_the_end(self):
        FakeGui, strings = _fakes()
        from types import SimpleNamespace
        from unittest.mock import Mock
        from resources.lib.ui.native_dialogs import NativeDialogs
        ui = NativeDialogs(self.Addon(), Mock(), lambda ms: None, progress=self.progress)
        def work():
            self.gui.dialogs[0].cancel = True
            self.progress.keep_visible()
            return 'finished'
        self.assertEqual(ui.execute_install(work), 'finished')
        self.assertEqual(all(d.closed == 1 for d in self.gui.dialogs), True)
        self.assertFalse(self.progress.active)

    def test_the_real_keeper_thread_recreates_a_dismissed_dialog_and_stops_on_end(self):
        import time
        from resources.lib.ui.progress import ModalProgress
        FakeGui, strings = _fakes()
        gui = FakeGui()
        progress = ModalProgress(gui, strings(), keeper=True, interval=0.01)
        progress.begin(32101, 32926, cancellable=False)
        gui.dialogs[0].cancel = True
        deadline = time.time() + 2
        while len(gui.dialogs) < 2 and time.time() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(len(gui.dialogs), 2)
        progress.end()
        count = len(gui.dialogs)
        time.sleep(0.05)
        self.assertEqual(len(gui.dialogs), count)               # the keeper stopped
        self.assertTrue(all(d.closed == 1 for d in gui.dialogs))


class ProgressPhaseTests(unittest.TestCase):
    def handler(self):
        from resources.lib.ui.progress import ModalProgress, create_progress_handler
        FakeGui, strings = _fakes()
        gui = FakeGui()
        progress = ModalProgress(gui, strings(), keeper=False)
        progress.begin(32100, 32920)
        return create_progress_handler(progress, strings()), gui, progress

    def test_discovery_and_analysis_have_their_own_activity_and_low_percentages(self):
        handle, gui, _ = self.handler()
        handle(('discover',)); handle(('analyze', 'plugin.demo'))
        updates = gui.dialogs[0].updates
        self.assertLessEqual(updates[0][0], 5)
        self.assertIn('plugin.demo', updates[1][1])
        self.assertTrue(5 <= updates[1][0] <= 10)

    def test_first_pass_never_claims_more_than_its_band_and_second_pass_is_distinct(self):
        handle, gui, _ = self.handler()
        for i in range(1, 6):
            handle(('addon', 'a.%d' % i, i, 5))
        first = [p for p, _ in gui.dialogs[0].updates]
        self.assertTrue(max(first) <= 60)
        handle(('second_pass',))
        handle(('addon', 'a.1', 1, 5))
        updates = gui.dialogs[0].updates
        self.assertTrue(updates[-1][1].startswith('Saving approved copies'))        # first pass said "Add-on 1 of 5"
        self.assertTrue(updates[0][1].startswith('Add-on 1 of 5'))
        self.assertGreaterEqual(updates[-1][0], 60)
        percents = [p for p, _ in updates]
        self.assertTrue(all(b >= a for a, b in zip(percents, percents[1:])))

    def test_second_pass_lines_name_the_approved_copies_step(self):
        handle, gui, _ = self.handler()
        handle(('addon', 'a.b', 1, 2))
        handle(('second_pass',))
        handle(('addon', 'a.b', 1, 2))
        lines = [l for _, l in gui.dialogs[0].updates]
        from tests.test_create_dialogs import Addon
        self.assertEqual(lines[1], Addon.strings[32940])
        self.assertTrue(lines[2].startswith('Saving approved copies'))
        self.assertTrue(lines[0].startswith('Add-on 1 of 2'))

    def test_without_a_second_pass_the_bar_skips_to_checking_instead_of_inventing_work(self):
        handle, gui, _ = self.handler()
        handle(('addon', 'a.b', 2, 2)); handle(('checking',))
        self.assertEqual([p for p, _ in gui.dialogs[0].updates][-1], 90)

    def test_real_capture_reports_discovery_analysis_and_each_acquisition(self):
        addons, xml = graph({'r': (('lib', False),)}, ['r', 'lib'])
        events = []
        packages = {(a['addonid'], '1.0.0'): [(a['addonid'] + '.zip', _zip(a['addonid'], xml_bytes=xml[a['addonid']]))]
                    for a in addons}
        with tempfile.TemporaryDirectory() as directory:
            capture_frozen_build(backend=InMemoryInventoryBackend(addons, xml, package_cache=packages),
                store=ArtifactStore(Path(directory)), root_addon_ids=['r'], build_id='b', name='n',
                created_at='2026-01-01T00:00:00Z', progress=events.append)
        self.assertEqual(events[0], ('discover',))
        self.assertEqual({e[1] for e in events if e[0] == 'analyze'}, {'r', 'lib'})
        acquired = [e for e in events if e[0] == 'addon']
        self.assertEqual([(e[1], e[2], e[3]) for e in acquired], [('lib', 1, 2), ('r', 2, 2)])


class PersistedRequestFormatTests(unittest.TestCase):
    def test_the_create_request_format_used_by_the_protected_lifecycle_is_unchanged(self):
        # capture_lifecycle fingerprints and strictly re-reads asdict(request); adding a field would break
        # every stored record. Exclusions therefore travel beside the request, never inside it.
        from resources.lib.create_capture import CreateBuildRequest
        self.assertEqual(list(CreateBuildRequest.__dataclass_fields__), [
            'build_id', 'build_version', 'build_name', 'platform_profile_id', 'platform_label',
            'device_profile_id', 'device_label', 'root_addon_ids', 'include_active_skin', 'public_capture',
            'config_package_id', 'description', 'private_settings', 'private_resources',
            'private_overlay_id', 'expected_active_skin'])


class WordingTests(unittest.TestCase):
    def strings(self):
        import re
        text = (Path(__file__).resolve().parents[1] / 'resources/language/resource.language.en_gb/strings.po').read_text()
        return dict((int(i), m.replace('\\"', '"')) for i, m in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', text))

    def test_consent_says_could_not_be_obtained_and_explains_all_three_choices(self):
        body = self.strings()[32749]
        self.assertIn('could not be obtained', body)
        self.assertNotIn('no longer available', body)
        for phrase in ('Package local copy', 'Exclude package', 'Cancel Build', 'nothing is uninstalled'):
            self.assertIn(phrase, body)
        self.assertEqual(body.count('%s'), 2)                    # add-on id and version

    def test_buttons_use_the_same_names_the_text_explains(self):
        strings = self.strings()
        self.assertEqual((strings[32750], strings[32929], strings[32928]),
                         ('Package local copy', 'Exclude package', 'Cancel Build'))


if __name__ == '__main__':
    unittest.main()
