"""Modal lifecycle fault injection (0.1.1 final corrections). Deterministic: no sleeps, threads replaced or
ordered with events. Every native GUI call can be made to fail."""
import threading
import unittest
from unittest.mock import Mock, patch

from resources.lib.create_workflow import CreateBuildWorkflow
from resources.lib.ui import progress as progress_module
from resources.lib.ui.progress import ModalProgress
from tests.test_create_consent_modal import FlowTests, strings


class FaultGui:
    """xbmcgui stand-in whose every DialogProgress call can fail on demand."""
    def __init__(self):
        self.dialogs, self.fail = [], set()
        outer = self

        class DialogProgress:
            def __init__(self):
                self.created = self.closed = 0
                self.updates, self.cancel = [], False
                outer.dialogs.append(self)
            def create(self, heading, line=''):
                if 'create' in outer.fail:
                    raise RuntimeError('create failed')
                self.created += 1
            def update(self, percent, line=''):
                if 'update' in outer.fail:
                    raise RuntimeError('update failed')
                self.updates.append((percent, line))
            def iscanceled(self):
                if 'iscanceled' in outer.fail:
                    raise RuntimeError('read failed')
                return self.cancel
            def close(self):
                if 'close' in outer.fail:
                    raise RuntimeError('close failed')
                self.closed += 1
        self.DialogProgress = DialogProgress

    def open_handles(self):
        return [d for d in self.dialogs if d.created and not d.closed]


class _OneStepEvent:
    def __init__(self):
        self.flag, self.waits = False, 0
    def set(self):
        self.flag = True
    def is_set(self):
        return self.flag
    def wait(self, timeout=None):
        self.waits += 1
        return self.waits > 1


class _FakeThread:
    targets, fail = [], False
    def __init__(self, target=None, daemon=None, **kw):
        self.target = target
    def start(self):
        if _FakeThread.fail:
            raise RuntimeError("can't start new thread")
        _FakeThread.targets.append(self.target)


def fake_threads(test):
    _FakeThread.targets, _FakeThread.fail = [], False
    for name, fake in (('Thread', _FakeThread), ('Event', _OneStepEvent)):
        p = patch.object(progress_module, name, fake)
        p.start()
        test.addCleanup(p.stop)
    return _FakeThread


class Base(unittest.TestCase):
    keeper = False
    def setUp(self):
        self.gui = FaultGui()
        self.threads = fake_threads(self)
        self.progress = ModalProgress(self.gui, strings(), keeper=self.keeper)


class FailClosedCancellationReadTests(Base):
    def test_saving_is_refused_when_the_cancellation_read_fails(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('iscanceled')
        with self.assertRaises(RuntimeError):
            self.progress.begin_saving()
        self.assertFalse(self.progress._locked)                  # never entered saving

    def test_saving_proceeds_normally_once_reads_work_again_and_nothing_was_lost(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('iscanceled')
        with self.assertRaises(RuntimeError):
            self.progress.begin_saving()
        self.gui.fail.clear()
        self.assertTrue(self.progress.begin_saving())

    def test_an_unreadable_cancel_while_suspending_is_kept_as_a_cancel(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('iscanceled')
        self.progress.suspend()
        self.gui.fail.clear()
        self.assertTrue(self.progress.cancelled())

    def test_an_unreadable_cancel_in_a_keeper_step_is_kept_without_churning_the_dialog(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('iscanceled')
        self.progress.keep_visible()
        self.progress.keep_visible()
        self.assertEqual(len(self.gui.dialogs), 1)
        self.gui.fail.clear()
        self.assertTrue(self.progress.cancelled())

    def test_an_unreadable_cancel_between_add_ons_is_a_cancel(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('iscanceled')
        self.assertTrue(self.progress.cancelled())

    def test_an_unreadable_cancel_changes_nothing_for_a_non_cancellable_operation(self):
        self.progress.begin(32101, 32926, cancellable=False)
        self.gui.fail.add('iscanceled')
        self.progress.keep_visible()
        self.progress.suspend()
        self.assertEqual(self.progress.ignored_cancels, 0)
        self.assertFalse(self.progress.cancelled())

    def test_a_cancel_read_failure_stops_the_real_workflow_before_any_save(self):
        case = FlowTests('test_package_local_copy_saves_and_discloses')
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.workflow.confirm_local_capture = lambda c: tuple(c)
        self.progress.begin(32100, 32920)
        terminal = case.workflow.execute(
            case.preview(), progress=lambda e: None, should_cancel=lambda: False,
            begin_saving=lambda: (self.gui.fail.add('iscanceled'), self.progress.begin_saving())[1])
        self.assertEqual(terminal.string_id, 32732)
        self.assertEqual(list(case.base.entries()), [])
        case.base.private_factory.assert_not_called()


class SuspensionTokenTests(Base):
    def setUp(self):
        super().setUp()
        self.progress.begin(32100, 32920)

    def count(self):
        return len(self.gui.dialogs), len(self.gui.open_handles())

    def test_a_token_is_single_use(self):
        token = self.progress.suspend()
        self.progress.resume(token)
        self.progress.suspend()
        before = self.count()
        self.progress.resume(token)                              # replay of a consumed token
        self.assertEqual(self.count(), before)
        self.assertFalse(self.progress.active)

    def test_an_older_token_cannot_resume_a_newer_suspension(self):
        old = self.progress.suspend()
        self.progress.resume(old)
        new = self.progress.suspend()
        self.progress.resume(old)
        self.assertFalse(self.progress.active)
        self.progress.resume(new)
        self.assertTrue(self.progress.active)

    def test_a_token_cannot_resume_while_the_dialog_is_visible(self):
        token = self.progress.suspend()
        self.progress.resume(token)
        before = self.count()
        self.progress.resume(token)
        self.assertEqual(self.count(), before)

    def test_foreign_and_invalid_tokens_change_nothing(self):
        other = ModalProgress(FaultGui(), strings(), keeper=False)
        other.begin(32100, 32920)
        foreign = other.suspend()
        real = self.progress.suspend()
        for bad in (foreign, None, object(), (1, 32100, True, False, 0, ''), 'x', 0):
            with self.subTest(bad=bad):
                self.progress.resume(bad)
                self.assertFalse(self.progress.active)
                self.assertEqual(self.count(), (1, 0))
        self.progress.resume(real)
        self.assertTrue(self.progress.active)

    def test_a_token_from_an_ended_operation_cannot_touch_the_next_one(self):
        token = self.progress.suspend()
        self.progress.end()
        self.progress.begin(32101, 32926, cancellable=False)
        before = self.count()
        self.progress.resume(token)
        self.assertEqual(self.count(), before)
        self.assertFalse(self.progress._cancellable)

    def test_resume_does_not_forge_state_from_the_token(self):
        token = self.progress.suspend()
        self.progress.resume(token)
        self.progress.begin_saving()
        locked = self.progress._locked
        self.progress.resume(token)
        self.assertEqual((locked, self.progress._locked), (True, True))


class ExceptionSafeAcquisitionTests(Base):
    keeper = True

    def test_a_thread_that_cannot_start_leaves_no_handle_no_ownership_no_keeper(self):
        self.threads.fail = True
        with self.assertRaises(RuntimeError):
            self.progress.begin(32100, 32920)
        self.assertEqual(self.gui.open_handles(), [])
        self.assertFalse(self.progress.active)
        self.assertIsNone(self.progress._stop)
        self.threads.fail = False
        self.assertTrue(self.progress.begin(32100, 32920))        # not permanently blocked
        self.assertEqual(len(self.gui.open_handles()), 1)

    def test_a_native_create_failure_in_begin_leaves_nothing_behind(self):
        self.gui.fail.add('create')
        with self.assertRaises(RuntimeError):
            self.progress.begin(32100, 32920)
        self.gui.fail.clear()
        self.assertTrue(self.progress.begin(32100, 32920))

    def test_a_thread_failure_while_resuming_rolls_back_and_the_token_stays_usable(self):
        self.progress.begin(32100, 32920)
        token = self.progress.suspend()
        self.threads.fail = True
        with self.assertRaises(RuntimeError):
            self.progress.resume(token)
        self.assertEqual(self.gui.open_handles(), [])            # no orphaned dialog
        self.assertIsNone(self.progress._stop)
        self.assertFalse(self.progress.begin(32101, 32926))      # still owned until end()
        self.threads.fail = False
        self.progress.resume(token)
        self.assertEqual(len(self.gui.open_handles()), 1)
        self.assertTrue(self.progress.active)

    def test_a_native_create_failure_while_resuming_leaves_ownership_for_end_to_release(self):
        self.progress.begin(32100, 32920)
        token = self.progress.suspend()
        self.gui.fail.add('create')
        with self.assertRaises(RuntimeError):
            self.progress.resume(token)
        self.gui.fail.clear()
        self.progress.end()
        self.assertTrue(self.progress.begin(32100, 32920))
        self.assertEqual(len(self.gui.open_handles()), 1)

    def test_a_failed_recreation_is_retried_by_the_next_keeper_step(self):
        self.progress.begin(32101, 32926, cancellable=False)
        keeper = self.threads.targets[-1]
        self.gui.dialogs[-1].cancel = True
        self.gui.fail.add('create')
        self.progress.keep_visible(self.progress._stop)          # recreation fails: the screen is blank
        self.assertFalse(self.progress.active)
        self.gui.fail.clear()
        self.progress.keep_visible(self.progress._stop)          # next step brings it back
        self.assertTrue(self.progress.active)
        self.assertEqual(len(self.gui.open_handles()), 1)
        self.progress.end()
        self.assertEqual(self.gui.open_handles(), [])

    def test_a_blank_screen_is_not_recreated_while_suspended_or_after_end(self):
        self.progress.begin(32100, 32920)
        token = self.progress.suspend()
        stop = self.progress._stop
        self.progress.keep_visible(stop)
        self.assertFalse(self.progress.active)
        self.progress.resume(token)
        self.progress.end()
        self.progress.keep_visible()
        self.assertFalse(self.progress.active)

    def test_end_releases_ownership_even_if_the_native_close_fails(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('close')
        self.progress.end()
        self.gui.fail.clear()
        self.assertTrue(self.progress.begin(32100, 32920))

    def test_a_failing_update_never_breaks_the_operation(self):
        self.progress.begin(32100, 32920)
        self.gui.fail.add('update')
        self.progress.update(50, 'x')
        self.assertTrue(self.progress.begin_saving())


class StateTransitionTests(Base):
    def test_begin_saving_after_suspension_without_resume_fails_closed(self):
        self.progress.begin(32100, 32920)
        self.progress.suspend()
        with self.assertRaises(RuntimeError):
            self.progress.begin_saving()

    def test_begin_saving_without_an_operation_fails_closed(self):
        with self.assertRaises(RuntimeError):
            self.progress.begin_saving()
        self.progress.begin(32100, 32920)
        self.progress.end()
        with self.assertRaises(RuntimeError):
            self.progress.begin_saving()

    def test_a_pressed_cancel_wins_over_saving_and_stays_sticky_across_suspension(self):
        self.progress.begin(32100, 32920)
        self.gui.dialogs[0].cancel = True
        token = self.progress.suspend()
        self.progress.resume(token)
        self.assertFalse(self.progress.begin_saving())
        self.assertTrue(self.progress.cancelled())

    def test_the_lock_survives_suspension_and_cancel_is_then_ignored(self):
        self.progress.begin(32100, 32920)
        self.progress.begin_saving()
        token = self.progress.suspend()
        self.progress.resume(token)
        self.gui.dialogs[-1].cancel = True
        self.assertFalse(self.progress.cancelled())

    def test_a_new_operation_starts_with_clean_state(self):
        self.progress.begin(32100, 32920)
        self.gui.dialogs[0].cancel = True
        self.progress.cancelled()
        self.progress.end()
        self.progress.begin(32100, 32920)
        self.assertFalse(self.progress.cancelled())
        self.assertTrue(self.progress.begin_saving())

    def test_concurrent_keeper_steps_and_end_leave_no_open_handle(self):
        """Real threads released together: whichever order they run in, nothing is left open or owned."""
        patch.stopall()
        gui = FaultGui()
        progress = ModalProgress(gui, strings(), keeper=False)
        progress.begin(32101, 32926, cancellable=False)
        gui.dialogs[0].cancel = True
        barrier = threading.Barrier(3)
        def step():
            barrier.wait()
            progress.keep_visible()
        def finish():
            barrier.wait()
            progress.end()
        threads = [threading.Thread(target=step), threading.Thread(target=step), threading.Thread(target=finish)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(gui.open_handles(), [])
        self.assertFalse(progress.active)
        self.assertTrue(progress.begin(32100, 32920))


class InterruptedKeeperStartupTests(unittest.TestCase):
    """KeyboardInterrupt immediately after a REAL worker thread started: the worker must actually terminate."""

    def setUp(self):
        self.gui = FaultGui()
        self.started, self.events = [], []
        outer = self
        class InterruptedThread(threading.Thread):
            def start(self):
                super().start()
                outer.started.append(self)
                raise KeyboardInterrupt()
        class RecordingEvent(threading.Event):
            def __init__(self):
                super().__init__()
                outer.events.append(self)
        self.InterruptedThread, self.RecordingEvent = InterruptedThread, RecordingEvent
        self.addCleanup(lambda: [e.set() for e in self.events])     # never leak a worker out of the test
        self.progress = ModalProgress(self.gui, strings(), keeper=True, interval=0.001)

    def patched(self, thread=True):
        stack = [patch.object(progress_module, 'Event', self.RecordingEvent)]
        if thread:
            stack.append(patch.object(progress_module, 'Thread', self.InterruptedThread))
        for p in stack:
            p.start()
            self.addCleanup(p.stop)

    def assert_workers_terminated(self):
        self.assertEqual(len(self.started), 1)
        for worker in self.started:
            worker.join(5)
            self.assertFalse(worker.is_alive())

    def test_interrupt_after_thread_start_in_begin_terminates_the_worker_and_releases_everything(self):
        self.patched()
        with self.assertRaises(KeyboardInterrupt):
            self.progress.begin(32100, 32920)
        self.assert_workers_terminated()
        self.assertIsNone(self.progress._stop)
        self.assertEqual(self.gui.open_handles(), [])
        self.assertFalse(self.progress.active)
        patch.stopall()
        self.assertTrue(self.progress.begin(32100, 32920))        # not blocked
        self.progress.end()

    def test_interrupt_after_thread_start_in_resume_terminates_the_worker_and_keeps_the_token(self):
        self.patched(thread=False)
        self.progress.begin(32100, 32920)
        token = self.progress.suspend()
        patcher = patch.object(progress_module, 'Thread', self.InterruptedThread)
        patcher.start()
        self.addCleanup(patcher.stop)
        with self.assertRaises(KeyboardInterrupt):
            self.progress.resume(token)
        self.assert_workers_terminated()
        self.assertIsNone(self.progress._stop)
        self.assertEqual(self.gui.open_handles(), [])
        self.assertFalse(self.progress.begin(32101, 32926))      # ownership preserved
        patcher.stop()
        self.assertTrue(self.progress.resume(token))              # token still valid; real worker now runs
        self.assertEqual(len(self.gui.open_handles()), 1)
        self.progress.end()
        self.assertEqual(self.gui.open_handles(), [])


if __name__ == '__main__':
    unittest.main()
