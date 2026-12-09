"""Create Build: modal progress, safe cancellation and the three-way local-package consent.

Offline; every Kodi call is synthetic. Covers modal lifecycle, cancellation points, competing
operations, error handling, and the Package local copy / Exclude package / Cancel Build choices.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from resources.lib.create_capture import CreateBuildResult, CreateCaptureStatus
from resources.lib.create_workflow import (
    CreateCancelled, CreateTerminal, LocalCaptureDecision, _exclusion_plan)
from resources.lib.frozen import CaptureCancelled
from resources.lib.ui.create_dialogs import CreateDialogs, CreatePage, create_window_type
from resources.lib.ui.native_dialogs import NativeDialogs
from resources.lib.ui.progress import ModalProgress, create_progress_handler
from tests.test_create_dialogs import Addon, ListItem, ScriptedShow, WindowBase, session
from tests.test_create_workflow import DEP, ROOT, SKIN


def strings():
    return Addon().getLocalizedString


class FakeGui:
    """xbmcgui stand-in: records every DialogProgress it creates."""
    def __init__(self):
        self.dialogs = []
        outer = self

        class DialogProgress:
            def __init__(self):
                self.created = self.closed = 0
                self.updates, self.cancel = [], False
                outer.dialogs.append(self)
            def create(self, heading, line=''):
                self.created += 1
                self.heading, self.first = heading, line
            def update(self, percent, line=''):
                self.updates.append((percent, line))
            def iscanceled(self):
                return self.cancel
            def close(self):
                self.closed += 1
        self.DialogProgress = DialogProgress


class ModalProgressTests(unittest.TestCase):
    def setUp(self):
        self.gui = FakeGui()
        self.progress = ModalProgress(self.gui, strings(), keeper=False)

    def test_title_and_first_activity_are_localized(self):
        self.assertTrue(self.progress.begin(32100, 32920))
        d = self.gui.dialogs[0]
        self.assertEqual((d.heading, d.first), (Addon.strings[32100], Addon.strings[32920]))

    def test_a_second_operation_is_refused_while_one_is_open(self):
        self.assertTrue(self.progress.begin(32100, 32920))
        self.assertFalse(self.progress.begin(32101, 32926))
        self.assertEqual(len(self.gui.dialogs), 1)        # the competing request never touched the dialog
        self.progress.end()
        self.assertTrue(self.progress.begin(32101, 32926))

    def test_percent_never_moves_backwards_and_is_clamped(self):
        self.progress.begin(32100, 32920)
        for value in (10, 40, 30, 500):
            self.progress.update(value, 'x')
        self.assertEqual([p for p, _ in self.gui.dialogs[0].updates], [10, 40, 40, 100])

    def test_cancel_is_honoured_only_before_the_point_of_no_return(self):
        self.progress.begin(32100, 32920, cancellable=True)
        d = self.gui.dialogs[0]
        d.cancel = True
        self.assertTrue(self.progress.cancelled())
        self.progress.lock_cancel()
        self.assertFalse(self.progress.cancelled())                      # ignored after the lock
        self.assertEqual(d.updates[-1][1], Addon.strings[32925])           # and the dialog says so

    def test_non_cancellable_operations_never_report_cancellation(self):
        self.progress.begin(32101, 32926, cancellable=False)
        self.gui.dialogs[0].cancel = True
        self.assertFalse(self.progress.cancelled())

    def test_end_is_idempotent_and_always_closes_once(self):
        self.progress.begin(32100, 32920)
        self.progress.end(); self.progress.end()
        self.assertEqual(self.gui.dialogs[0].closed, 1)
        self.assertFalse(self.progress.active)

    def test_failed_create_closes_the_handle_and_reraises(self):
        gui = FakeGui()
        original = gui.DialogProgress
        class Broken(original):
            def create(self, heading, line=''):
                raise RuntimeError('native')
        gui.DialogProgress = Broken
        progress = ModalProgress(gui, strings(), keeper=False)
        with self.assertRaises(RuntimeError):
            progress.begin(32100, 32920)
        self.assertEqual(gui.dialogs[0].closed, 1)
        self.assertFalse(progress.active)

    def test_suspend_closes_for_a_consent_dialog_and_resume_restores_progress(self):
        self.progress.begin(32100, 32920)
        self.progress.update(40, 'Add-on 2 of 4: a.b')
        saved = self.progress.suspend()
        self.assertFalse(self.progress.active)
        self.assertEqual(self.gui.dialogs[0].closed, 1)
        self.progress.resume(saved)
        self.assertTrue(self.progress.active)
        self.assertEqual(self.gui.dialogs[1].updates[-1], (40, 'Add-on 2 of 4: a.b'))

    def test_create_events_map_to_real_percent_and_activity(self):
        self.progress.begin(32100, 32920)
        handle = create_progress_handler(self.progress, strings())
        handle(('addon', 'plugin.demo', 1, 4))
        handle(('addon', 'script.module.demo', 3, 4))
        handle(('checking',))
        handle(('saving',))
        lines = [(p, l) for p, l in self.gui.dialogs[0].updates]
        self.assertEqual(lines[0][0], 10)
        self.assertEqual(lines[1][0], 10 + 50 * 2 // 4)
        self.assertIn('3', lines[1][1]); self.assertIn('script.module.demo', lines[1][1])
        self.assertEqual(lines[2][0], 90)
        self.assertEqual(lines[-1][0], 95)
        self.assertFalse(self.progress.cancelled())              # locked once saving starts


class ConsentPageTests(unittest.TestCase):
    def consent(self, steps):
        show = ScriptedShow(steps)
        return CreateDialogs(Addon(), show).consent('body'), show

    def test_three_choices_in_order_with_cancel_build_focused(self):
        _, show = self.consent([('cancel', 0)])
        page = show.pages[0]
        self.assertEqual([k for k, _ in page.actions], ['package', 'exclude', 'cancel'])
        self.assertEqual([l for _, l in page.actions],
                         [Addon.strings[32750], Addon.strings[32929], Addon.strings[32928]])
        self.assertEqual(Addon.strings[32928], 'Cancel Build')
        self.assertEqual(page.focus, 203)

    def test_each_button_returns_its_choice(self):
        for key in ('package', 'exclude', 'cancel'):
            self.assertEqual(self.consent([(key, 0)])[0], key)

    def test_escape_returns_cancel(self):
        self.assertEqual(self.consent([(-1, 0)])[0], 'cancel')

    def window(self):
        page = CreatePage('t', body='b', actions=(('package', 'P'), ('exclude', 'E'), ('cancel', 'Cancel Build')), focus=203)
        w = create_window_type(WindowBase, ListItem)(page=page, text=strings())
        w.onInit()
        return w, page

    def test_remote_back_and_escape_close_the_window_with_cancel(self):
        for action_id in (10, 92):           # PREVIOUS_MENU (Escape) and NAV_BACK (remote Back)
            w, page = self.window()
            w.onAction(SimpleNamespace(getId=lambda a=action_id: a))
            self.assertEqual((page.result, w.closed), ('cancel', 1))

    def test_cancel_build_button_closes_with_cancel_once(self):
        w, page = self.window()
        w.onClick(203); w.onClick(203)
        self.assertEqual((page.result, w.closed), ('cancel', 1))


def terminal_for(workflow, preview, **hooks):
    for name, value in hooks.items():
        setattr(workflow, name, value)
    return workflow.execute(preview)


class ExclusionPlanTests(unittest.TestCase):
    def request(self, roots, skin='skin.demo'):
        return SimpleNamespace(root_addon_ids=tuple(roots), expected_active_skin=skin, include_active_skin=True,
            public_capture=SimpleNamespace(settings=(), files=()), private_settings=(), private_resources=(),
            private_overlay_id='')

    def result(self, parents):
        return SimpleNamespace(dependency_parents=tuple(parents))

    def test_requiring_roots_are_dropped_and_reported_as_dependents(self):
        from unittest import mock
        request = self.request(['a.plugin', 'b.plugin', 'skin.demo'])
        parents = [('a.plugin', ('lib.x',)), ('b.plugin', ()), ('lib.x', ()), ('skin.demo', ())]
        with mock.patch('resources.lib.create_workflow.replace', side_effect=lambda r, **k: SimpleNamespace(**{**vars(r), **k})), \
                mock.patch('resources.lib.create_workflow.PublicCaptureSpecification', side_effect=lambda **k: SimpleNamespace(**k)):
            plan = _exclusion_plan(request, self.result(parents), ('lib.x',))
        new_request, removed, dependents, left_out = plan
        self.assertEqual(new_request.root_addon_ids, ('b.plugin', 'skin.demo'))
        self.assertEqual((removed, dependents), (('a.plugin',), ('a.plugin',)))

    def test_transitive_requirement_is_followed(self):
        from unittest import mock
        request = self.request(['a.plugin', 'skin.demo'])
        parents = [('a.plugin', ('mid',)), ('mid', ('lib.x',)), ('lib.x', ()), ('skin.demo', ())]
        with mock.patch('resources.lib.create_workflow.replace', side_effect=lambda r, **k: SimpleNamespace(**{**vars(r), **k})), \
                mock.patch('resources.lib.create_workflow.PublicCaptureSpecification', side_effect=lambda **k: SimpleNamespace(**k)):
            _, removed, dependents, _ = _exclusion_plan(request, self.result(parents), ('lib.x',))
        self.assertEqual(dependents, ('a.plugin',))

    def test_an_excluded_skin_dependency_cannot_be_excluded(self):
        request = self.request(['skin.demo'])
        self.assertIsNone(_exclusion_plan(request, self.result([('skin.demo', ('lib.x',)), ('lib.x', ())]), ('lib.x',)))

    def test_nothing_left_to_save_is_refused(self):
        request = self.request(['a.plugin'])
        request.include_active_skin = False
        self.assertIsNone(_exclusion_plan(request, self.result([('a.plugin', ())]), ('a.plugin',)))


class FlowTests(unittest.TestCase):
    """Workflow behaviour against the accepted Create fixture whose plugin original is unavailable."""

    def setUp(self):
        from tests.test_local_capture_fallback import CreateIntegrationTests
        CreateIntegrationTests.setUp(self)
        self.workflow = self.base.workflow

    def preview(self):
        return self.workflow.preview(self.base.session)

    def rebuild(self, unavailable, cached):
        """Same fixture, but ``unavailable`` has no exact original and only ``cached`` are in the package cache."""
        from resources.lib.create_capture import CreateBuildCaptureEngine
        from resources.lib.create_workflow import CreateBuildWorkflow
        from tests.test_local_capture_fallback import LocalBackend, frozen_zip
        base = self.base
        LocalBackend.ROOT = unavailable
        self.addCleanup(setattr, LocalBackend, 'ROOT', 'plugin.demo')
        base.inventory = LocalBackend(list(base.inventory.addons), dict(base.inventory.addon_xml),
                                      package_cache={(a, '1.0.0'): ((a + '.zip', frozen_zip(a)),) for a in cached})
        base.engine = CreateBuildCaptureEngine(inventory=base.inventory, artifact_store=base.artifacts,
            configuration=base.config, inspect_state=lambda: base.state)
        base.factory.return_value = base.engine
        self.workflow = CreateBuildWorkflow(inventory=base.inventory, inspect_state=lambda: base.state,
            library=base.library, engine_factory=base.factory, private_store_factory=base.private_factory,
            catalog=base.workflow.catalog, clock=base.clock)
        base.session = self.workflow.open('Current device')
        base.session.name = 'My Build'
        base.session.include_private = False

    def test_package_local_copy_saves_and_discloses(self):
        self.workflow.confirm_local_capture = lambda c: tuple(c)
        terminal = self.workflow.execute(self.preview())
        self.assertEqual((terminal.string_id, terminal.local_copy_count, terminal.excluded_ids), (32736, 1, ()))
        self.assertEqual(len(self.base.entries()), 1)

    def test_exclude_package_continues_without_it_and_reports_it(self):
        before = [dict(a) for a in self.base.inventory.addons]
        self.workflow.confirm_local_capture = lambda c: LocalCaptureDecision((), tuple(c))
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(terminal.string_id, 32736)
        self.assertEqual(terminal.excluded_ids, ('plugin.demo',))
        self.assertTrue(terminal.skin_included)
        self.assertEqual(len(self.base.entries()), 1)
        self.assertIsNone(self.base.artifacts.find('plugin.demo', '1.0.0'))       # never packaged
        self.assertEqual([dict(a) for a in self.base.inventory.addons], before)   # nothing uninstalled

    def test_cancel_build_stops_without_a_second_capture_or_any_save(self):
        self.base.engine.capture = Mock(wraps=self.base.engine.capture)
        def cancel(candidates):
            raise CreateCancelled()
        self.workflow.confirm_local_capture = cancel
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(terminal.string_id, 32923)
        self.assertEqual(self.base.engine.capture.call_count, 1)
        self.assertEqual(list(self.base.entries()), [])
        self.assertIsNone(self.base.artifacts.find('plugin.demo', '1.0.0'))

    def test_dependents_are_dropped_only_after_confirmation(self):
        self.rebuild(unavailable=DEP, cached=(ROOT, SKIN))
        asked = []
        self.workflow.confirm_local_capture = lambda c: LocalCaptureDecision((), tuple(c))
        self.workflow.confirm_exclusions = lambda excluded, dependents: asked.append((excluded, dependents)) or True
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(asked, [((DEP,), (ROOT,))])
        self.assertEqual(terminal.string_id, 32736)
        self.assertEqual(terminal.excluded_ids, tuple(sorted((DEP, ROOT))))
        self.assertEqual(len(self.base.entries()), 1)

    def test_declining_the_dependent_confirmation_cancels_and_saves_nothing(self):
        self.rebuild(unavailable=DEP, cached=(ROOT, SKIN))
        self.workflow.confirm_local_capture = lambda c: LocalCaptureDecision((), tuple(c))
        self.workflow.confirm_exclusions = lambda excluded, dependents: False
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(terminal.string_id, 32923)
        self.assertEqual(list(self.base.entries()), [])

    def test_dependents_without_a_confirmation_callback_never_produce_a_silent_build(self):
        self.rebuild(unavailable=DEP, cached=(ROOT, SKIN))
        self.workflow.confirm_local_capture = lambda c: LocalCaptureDecision((), tuple(c))
        self.assertIsNone(self.workflow.confirm_exclusions)
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(terminal.string_id, 32730)
        self.assertEqual(list(self.base.entries()), [])

    def test_contradictory_answers_authorise_nothing(self):
        self.workflow.confirm_local_capture = lambda c: LocalCaptureDecision(tuple(c), tuple(c))
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(terminal.string_id, 32730)
        self.assertEqual(list(self.base.entries()), [])

    def test_unoffered_exclusion_is_rejected_whole(self):
        self.workflow.confirm_local_capture = lambda c: LocalCaptureDecision((), (('other.addon', '1.0.0'),))
        terminal = self.workflow.execute(self.preview())
        self.assertEqual(terminal.string_id, 32730)
        self.assertEqual(list(self.base.entries()), [])

    def test_progress_events_are_real_milestones_in_order(self):
        self.workflow.confirm_local_capture = lambda c: tuple(c)
        events = []
        terminal = self.workflow.execute(self.preview(), progress=events.append, should_cancel=lambda: False)
        self.assertEqual(terminal.string_id, 32736)
        kinds = [e[0] for e in events]
        self.assertEqual(kinds[-2:], ['checking', 'saving'])
        self.assertEqual(events[0], ('discover',))
        self.assertTrue(all(e[0] in ('discover', 'analyze', 'addon', 'second_pass') for e in events[:-2]))
        self.assertTrue(all(1 <= e[2] <= e[3] for e in events if e[0] == 'addon'))

    def test_cancel_before_any_work_registers_nothing(self):
        terminal = self.workflow.execute(self.preview(), should_cancel=lambda: True)
        self.assertEqual(terminal.string_id, 32923)
        self.assertEqual(list(self.base.entries()), [])

    def test_cancel_between_add_ons_registers_nothing(self):
        polls = []
        def cancel_second():
            polls.append(1)
            return len(polls) >= 2
        self.workflow.confirm_local_capture = lambda c: tuple(c)
        terminal = self.workflow.execute(self.preview(), should_cancel=cancel_second)
        self.assertEqual(terminal.string_id, 32923)
        self.assertEqual(list(self.base.entries()), [])

    def test_cancelled_create_preserves_a_previously_saved_build(self):
        self.workflow.confirm_local_capture = lambda c: tuple(c)
        self.assertEqual(self.workflow.execute(self.preview()).string_id, 32736)
        saved = self.base.entries()
        self.base.session.version = '1.0.1'
        terminal = self.workflow.execute(self.preview(), should_cancel=lambda: True)
        self.assertEqual(terminal.string_id, 32923)
        self.assertEqual(self.base.entries(), saved)
        self.assertIsNotNone(self.base.artifacts.find('plugin.demo', '1.0.0'))

    def test_a_failing_progress_callback_never_changes_the_outcome(self):
        self.workflow.confirm_local_capture = lambda c: tuple(c)
        def boom(event):
            raise RuntimeError('ui')
        self.assertEqual(self.workflow.execute(self.preview(), progress=boom).string_id, 32736)


class ModalLifecycleTests(unittest.TestCase):
    """NativeDialogs drives the modal: it is closed on every exit and never reopened for a cancel."""

    def setUp(self):
        self.gui = FakeGui()
        self.progress = ModalProgress(self.gui, strings(), keeper=False)
        self.consent = Mock(return_value='package')
        self.dialogs = SimpleNamespace(consent=self.consent, confirmation=Mock(return_value=True))
        self.ui = NativeDialogs(Addon(), Mock(), lambda ms: None, progress=self.progress,
                                create_dialogs=self.dialogs)

    def workflow(self, behaviour):
        flow = SimpleNamespace(confirm_local_capture=None, confirm_exclusions=None)
        flow.execute = lambda preview, progress=None, should_cancel=None, begin_saving=None: behaviour(flow, progress, should_cancel)
        return flow

    def test_success_closes_the_dialog_before_the_result_is_returned(self):
        flow = self.workflow(lambda f, p, c: CreateTerminal(32736, 1))
        self.assertEqual(self.ui.run_create(flow, object()).string_id, 32736)
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1)])
        self.assertFalse(self.progress.active)

    def test_an_exception_still_closes_the_dialog(self):
        def boom(f, p, c):
            raise RuntimeError('capture')
        with self.assertRaises(RuntimeError):
            self.ui.run_create(self.workflow(boom), object())
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1)])
        self.assertFalse(self.progress.active)

    def test_a_competing_operation_is_refused_and_nothing_runs(self):
        self.progress.begin(32101, 32926, cancellable=False)         # another operation owns the modal
        ran = []
        flow = self.workflow(lambda f, p, c: ran.append(1))
        self.assertEqual(self.ui.run_create(flow, object()).string_id, 32927)
        self.assertEqual(ran, [])
        self.assertEqual(len(self.gui.dialogs), 1)
        self.assertTrue(self.progress.active)                        # the owner is untouched

    def test_consent_cancel_closes_everything_without_reopening_progress(self):
        self.consent.return_value = 'cancel'
        def run(f, p, c):
            f.confirm_local_capture((('a.b', '1.0'),))
        with self.assertRaises(CreateCancelled):
            self.ui.run_create(self.workflow(run), object())
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1)])
        self.assertFalse(self.progress.active)
        self.assertEqual(self.consent.call_count, 1)                 # not presented again

    def test_consent_exclude_hides_progress_for_the_dialog_then_restores_it(self):
        self.consent.return_value = 'exclude'
        seen = []
        def run(f, p, c):
            seen.append(f.confirm_local_capture((('a.b', '1.0'),)))
            seen.append(self.progress.active)
            return CreateTerminal(32736)
        self.ui.run_create(self.workflow(run), object())
        self.assertEqual(seen[0], LocalCaptureDecision((), (('a.b', '1.0'),)))
        self.assertTrue(seen[1])                                     # progress is back after the consent
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1), (1, 1)])

    def test_exclusion_confirmation_is_answerable_and_progress_is_restored(self):
        results = []
        def run(f, p, c):
            results.append(f.confirm_exclusions(('lib.x',), ('plugin.demo',)))
            return CreateTerminal(32736)
        self.ui.run_create(self.workflow(run), object())
        self.assertEqual(results, [True])
        self.assertEqual(self.dialogs.confirmation.call_args.kwargs['negative_id'], 32928)
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1), (1, 1)])

    def test_pressing_cancel_in_progress_is_reported_and_announced(self):
        def run(f, p, c):
            self.gui.dialogs[0].cancel = True
            return CreateTerminal(32923) if c() else CreateTerminal(32736)
        self.assertEqual(self.ui.run_create(self.workflow(run), object()).string_id, 32923)
        self.assertEqual(self.gui.dialogs[0].updates[-1][1], Addon.strings[32924])

    def test_cancel_is_ignored_once_saving_has_begun(self):
        def run(f, p, c):
            self.assertTrue(self.ui.progress.begin_saving())        # the workflow's atomic transition
            p(('saving',))
            self.gui.dialogs[0].cancel = True
            return CreateTerminal(32736) if not c() else CreateTerminal(32923)
        self.assertEqual(self.ui.run_create(self.workflow(run), object()).string_id, 32736)

    def test_install_and_repair_use_a_non_cancellable_modal_that_always_closes(self):
        self.assertEqual(self.ui.execute_install(lambda: 'done'), 'done')
        self.gui.dialogs[0].cancel = True
        with self.assertRaises(RuntimeError):
            self.ui.execute_install(lambda: (_ for _ in ()).throw(RuntimeError('x')))
        self.assertEqual([(d.created, d.closed) for d in self.gui.dialogs], [(1, 1), (1, 1)])
        self.assertEqual(self.gui.dialogs[0].heading, Addon.strings[32101])

    def test_install_is_refused_while_another_operation_owns_the_modal(self):
        self.progress.begin(32100, 32920)
        ran = []
        with self.assertRaises(RuntimeError):
            self.ui.execute_install(lambda: ran.append(1))
        self.assertEqual(ran, [])

    def test_repair_modal_is_titled_update_repair(self):
        provider = Mock()
        provider.run.side_effect = lambda dialogs: dialogs.execute_install(lambda: 'done')
        ui = NativeDialogs(Addon(), Mock(), lambda ms: None, progress=self.progress, repair_provider=lambda: provider)
        ui.repair()
        self.assertEqual(self.gui.dialogs[0].heading, Addon.strings[32102])

    def test_consent_summary_lists_the_packages_left_out(self):
        text = Addon.strings[32933] % 'lib.x, plugin.demo'
        self.assertIn('lib.x', text)
        self.assertIn('not uninstalled', text)


if __name__ == '__main__':
    unittest.main()
