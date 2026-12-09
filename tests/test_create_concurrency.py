"""Review blockers for 0.1.1: atomic cancel/save boundary and operation ownership / keeper lifetime.

Deterministic: no sleeps. Keeper threads are replaced by captured targets that a test runs by hand, and
real threads (where used) are ordered with barriers and events.
"""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from resources.lib.create_workflow import CreateCancelled, CreateTerminal
from resources.lib.ui import progress as progress_module
from resources.lib.ui.native_dialogs import NativeDialogs
from resources.lib.ui.progress import ModalProgress
from tests.test_create_dialogs import Addon
from tests.test_create_consent_modal import FakeGui, FlowTests, strings


class _OneStepEvent:
    """An Event whose wait() lets a keeper loop run exactly one step, then end it."""
    def __init__(self):
        self.flag, self.waits = False, 0
    def set(self):
        self.flag = True
    def is_set(self):
        return self.flag
    def wait(self, timeout=None):
        self.waits += 1
        return self.waits > 1 and True      # the first wait always 'times out': the keeper has already woken


class _CapturedThread:
    targets = []
    def __init__(self, target=None, daemon=None, **kw):
        self.target = target
    def start(self):
        _CapturedThread.targets.append(self.target)


def captured_keepers(test):
    _CapturedThread.targets = []
    for name, fake in (('Thread', _CapturedThread), ('Event', _OneStepEvent)):
        patcher = patch.object(progress_module, name, fake)
        patcher.start()
        test.addCleanup(patcher.stop)
    return _CapturedThread.targets


class AtomicCancelBoundaryTests(unittest.TestCase):
    def _run(self, inject_after=None):
        case = FlowTests('test_package_local_copy_saves_and_discloses')
        case.setUp()
        self.addCleanup(case.doCleanups)
        gui = FakeGui()
        progress = ModalProgress(gui, strings(), keeper=False)
        ui = NativeDialogs(Addon(), Mock(), lambda ms: None, progress=progress,
                           create_dialogs=SimpleNamespace(consent=Mock(return_value='package'),
                                                          confirmation=Mock(return_value=True)))
        polls = {'n': 0}
        real = ui.create_cancel_requested
        def counted():
            polls['n'] += 1
            answer = real()
            if inject_after is not None and polls['n'] == inject_after and not answer:
                gui.dialogs[-1].cancel = True      # the user presses Cancel right after this poll said "no"
            return answer
        ui.create_cancel_requested = counted
        terminal = ui.run_create(case.workflow, case.preview())
        return terminal, polls['n'], list(case.base.entries()), gui

    def test_cancel_accepted_between_the_last_poll_and_the_saving_lock_registers_nothing(self):
        terminal, total, entries, _ = self._run()
        self.assertEqual((terminal.string_id, len(entries)), (32736, 1))       # control: unrelated run saves
        terminal, _, entries, gui = self._run(inject_after=total)
        self.assertEqual((terminal.string_id, entries), (32923, []))
        self.assertTrue(all(d.closed == 1 for d in gui.dialogs))

    def test_a_failed_transition_into_saving_stops_before_registration_and_overlay_commit(self):
        case = FlowTests('test_package_local_copy_saves_and_discloses')
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.workflow.confirm_local_capture = lambda c: tuple(c)
        for outcome, expected in ((False, 32923), (RuntimeError('boom'), 32732)):
            with self.subTest(outcome=outcome):
                case.base.private_factory.reset_mock()
                def begin():
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome
                terminal = case.workflow.execute(case.preview(), progress=lambda e: None,
                                                 should_cancel=lambda: False, begin_saving=begin)
                self.assertEqual(terminal.string_id, expected)
                self.assertEqual(list(case.base.entries()), [])
                case.base.private_factory.assert_not_called()

    def test_saving_proceeds_only_after_the_transition_succeeds(self):
        case = FlowTests('test_package_local_copy_saves_and_discloses')
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.workflow.confirm_local_capture = lambda c: tuple(c)
        order = []
        terminal = case.workflow.execute(case.preview(), progress=lambda e: order.append(e[0]),
                                         should_cancel=lambda: False,
                                         begin_saving=lambda: order.append('lock') or True)
        self.assertEqual(terminal.string_id, 32736)
        self.assertLess(order.index('lock'), order.index('saving'))

    def test_begin_saving_is_atomic_with_the_decision_and_sticky_afterwards(self):
        gui = FakeGui()
        progress = ModalProgress(gui, strings(), keeper=False)
        progress.begin(32100, 32920)
        gui.dialogs[0].cancel = True
        self.assertFalse(progress.begin_saving())
        self.assertTrue(progress.cancelled())
        progress.end()
        progress.begin(32100, 32920)
        self.assertTrue(progress.begin_saving())
        gui.dialogs[-1].cancel = True
        self.assertFalse(progress.cancelled())                  # past the point of no return
        self.assertTrue(progress.begin_saving())                # idempotent once locked

    def test_begin_saving_fails_closed_without_an_open_dialog(self):
        progress = ModalProgress(FakeGui(), strings(), keeper=False)
        with self.assertRaises(RuntimeError):
            progress.begin_saving()


class CancelDuringSuspensionTests(unittest.TestCase):
    def setUp(self):
        self.gui = FakeGui()
        self.progress = ModalProgress(self.gui, strings(), keeper=False)
        self.consent = Mock(return_value='package')
        self.confirmation = Mock(return_value=True)
        self.ui = NativeDialogs(Addon(), Mock(), lambda ms: None, progress=self.progress,
                                create_dialogs=SimpleNamespace(consent=self.consent, confirmation=self.confirmation))
        self.progress.begin(32100, 32920)
        original = self.progress.suspend
        def suspend():
            self.gui.dialogs[0].cancel = True       # pressed after the pre-check, while the dialog is being closed
            return original()
        self.progress.suspend = suspend

    def test_cancel_noticed_while_suspending_prevents_the_artifact_consent(self):
        with self.assertRaises(CreateCancelled):
            self.ui.confirm_local_capture_visible((('a.b', '1.0'),))
        self.assertEqual(self.consent.call_count, 0)
        self.assertEqual(len(self.gui.dialogs), 1)             # and nothing was recreated

    def test_cancel_noticed_while_suspending_prevents_the_exclusion_question(self):
        with self.assertRaises(CreateCancelled):
            self.ui.confirm_exclusions_visible(('x',), ('y',))
        self.assertEqual(self.confirmation.call_count, 0)


class OperationOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.gui = FakeGui()
        self.progress = ModalProgress(self.gui, strings(), keeper=False)

    def test_a_suspended_operation_still_owns_the_modal(self):
        self.assertTrue(self.progress.begin(32100, 32920))
        saved = self.progress.suspend()
        self.assertFalse(self.progress.active)
        self.assertFalse(self.progress.begin(32101, 32926, cancellable=False))   # competing operation refused
        self.assertEqual(len(self.gui.dialogs), 1)
        self.progress.resume(saved)
        self.assertTrue(self.progress.active)
        self.assertFalse(self.progress.begin(32101, 32926))

    def test_install_is_refused_while_create_is_in_consent(self):
        ui = NativeDialogs(Addon(), Mock(), lambda ms: None, progress=self.progress)
        self.progress.begin(32100, 32920)
        self.progress.suspend()
        ran = []
        with self.assertRaises(RuntimeError):
            ui.execute_install(lambda: ran.append(1))
        self.assertEqual(ran, [])

    def test_ownership_is_released_only_by_end_and_then_a_new_operation_starts_clean(self):
        self.progress.begin(32100, 32920)
        self.progress.suspend()
        self.progress.end()
        self.assertTrue(self.progress.begin(32101, 32926, cancellable=False))
        self.assertTrue(self.progress.active)

    def test_end_is_idempotent_and_does_not_release_a_later_operation(self):
        self.progress.begin(32100, 32920)
        self.progress.end()
        self.progress.begin(32101, 32926, cancellable=False)
        self.progress.end()
        self.progress.end()
        self.assertTrue(self.progress.begin(32100, 32920))

    def test_a_stale_resume_cannot_reopen_after_the_operation_ended(self):
        self.progress.begin(32100, 32920)
        saved = self.progress.suspend()
        self.progress.end()
        self.progress.resume(saved)
        self.assertFalse(self.progress.active)
        self.assertEqual(sum(d.created for d in self.gui.dialogs), 1)

    def test_a_stale_resume_cannot_touch_a_subsequent_operation(self):
        self.progress.begin(32100, 32920)
        saved = self.progress.suspend()
        self.progress.end()
        self.progress.begin(32101, 32926, cancellable=False)
        self.progress.resume(saved)
        self.assertEqual(len(self.gui.dialogs), 2)              # nothing extra was created
        self.assertFalse(self.progress._cancellable)

    def test_simultaneous_begin_has_exactly_one_winner(self):
        barrier, results = threading.Barrier(8), []
        def go():
            barrier.wait()
            results.append(self.progress.begin(32100, 32920))
        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [False] * 7 + [True])
        self.assertEqual(len(self.gui.dialogs), 1)


class KeeperLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.gui = FakeGui()
        self.targets = captured_keepers(self)
        self.progress = ModalProgress(self.gui, strings(), keeper=True)

    def test_a_stale_keeper_cannot_touch_the_dialog_of_the_next_operation(self):
        self.progress.begin(32100, 32920)
        stale = self.targets[-1]
        self.progress.end()
        self.progress.begin(32101, 32926, cancellable=False)
        self.gui.dialogs[-1].cancel = True
        stale()
        self.assertEqual(len(self.gui.dialogs), 2)              # not recreated
        self.assertEqual(self.progress.ignored_cancels, 0)      # not counted
        self.assertEqual(self.gui.dialogs[-1].closed, 0)

    def test_a_stale_keeper_cannot_touch_a_resumed_dialog(self):
        self.progress.begin(32100, 32920)
        stale = self.targets[-1]
        saved = self.progress.suspend()
        self.progress.resume(saved)
        self.gui.dialogs[-1].cancel = True
        stale()
        self.assertEqual(len(self.gui.dialogs), 2)
        self.assertFalse(self.progress._cancel_requested)       # the stale step recorded nothing

    def test_a_keeper_does_nothing_while_the_dialog_is_suspended_or_closed(self):
        self.progress.begin(32100, 32920)
        stale = self.targets[-1]
        self.progress.suspend()
        stale()
        self.assertFalse(self.progress.active)
        self.assertEqual(len(self.gui.dialogs), 1)

    def test_the_current_keeper_still_recreates_a_dismissed_dialog(self):
        self.progress.begin(32101, 32926, cancellable=False)
        self.gui.dialogs[-1].cancel = True
        self.targets[-1]()
        self.assertEqual(len(self.gui.dialogs), 2)
        self.assertTrue(self.progress.active)

    def test_the_resumed_dialog_gets_its_own_keeper(self):
        self.progress.begin(32101, 32926, cancellable=False)
        saved = self.progress.suspend()
        self.progress.resume(saved)
        self.gui.dialogs[-1].cancel = True
        self.targets[-1]()
        self.assertEqual(len(self.gui.dialogs), 3)

    def test_a_keeper_woken_just_before_end_and_a_new_begin_is_bound_to_its_own_dialog(self):
        """Real threads, ordered with events: the old keeper is parked on entry while end() and begin() run."""
        patch.stopall()
        gui = FakeGui()
        progress = ModalProgress(gui, strings(), keeper=True, interval=0.001)
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        original, first = ModalProgress.keep_visible, {'parked': False}
        guard = threading.Lock()
        def parked(self, *args, **kwargs):
            with guard:
                park = not first['parked']
                first['parked'] = True
            if park:
                entered.set()
                release.wait(5)
            try:
                return original(self, *args, **kwargs)
            finally:
                if park:
                    finished.set()
        with patch.object(ModalProgress, 'keep_visible', parked):
            progress.begin(32100, 32920)
            self.assertTrue(entered.wait(5))
            progress.end()
            progress._interval = 3600                           # the next keeper never fires on its own
            progress.begin(32101, 32926, cancellable=False)
            gui.dialogs[-1].cancel = True
            release.set()
            self.assertTrue(finished.wait(5))                   # the stale step has fully run
            progress.end()
        self.assertEqual(progress.ignored_cancels, 0)
        self.assertEqual(len(gui.dialogs), 2)


if __name__ == '__main__':
    unittest.main()
