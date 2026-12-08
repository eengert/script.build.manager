"""Restart Required action and persistent completion presentation (offline, mocked Kodi)."""
import json
import os
import runpy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from resources.lib import restart_action
from resources.lib.restart_action import RestartService
from resources.lib.ui.create_dialogs import CreateDialogs
from resources.lib.completion_presentation import (
    FILENAME, OUTCOME_TEXT, PresentationStore, ResultRecorder, begin_if_continuing, outcome_for_result,
    present_pending_result)
from resources.lib.frozen_install import (
    AddonUpdatePolicy, FrozenInstallPhase, FrozenInstallResult, FrozenInstallStore,
    FrozenInstallTransaction)
from resources.lib.startup import StartupClassification, StartupStatus
from resources.lib.ui.native_dialogs import NativeDialogs
from tests.test_status_ui import Addon, STRINGS

SESSION = "11111111-1111-4111-8111-111111111111"
SERVICE = Path(os.environ.get("BM_SERVICE_UNDER_TEST", Path(__file__).resolve().parents[1] / "service.py"))


def transaction(phase=FrozenInstallPhase.AWAITING_RESTART, **extra):
    fields = dict(
        transaction_id="33333333-3333-4333-8333-333333333333", build_id="demo",
        manifest_path="/fixture.json", device_profile_id="test", manifest_fingerprint="a" * 64,
        phase=phase, originating_kodi_session_id=SESSION,
        original_update_policy=AddonUpdatePolicy.AUTOMATIC,
        created_at="2026-12-08T00:00:00Z", updated_at="2026-12-08T00:00:00Z")
    fields.update(extra)
    return FrozenInstallTransaction(**fields)


def make_ui(dialog, **extra):
    addon = Addon()
    return NativeDialogs(addon, dialog, lambda ms: None, create_dialogs=CreateDialogs(addon, show=dialog.show_page),
                         restart_service=RestartService(), result_recorder=ResultRecorder(), **extra)


def platform(*names):
    return lambda condition: condition.split(".")[-1] in names and condition.startswith("System.Platform.")


class Dialog:
    def __init__(self, yesno=True):
        self.yesno_answer, self.calls = yesno, []

    def show_page(self, page):
        """CreateDialogs seam: the Restart Required skin page (Restart/Exit action, then Restart Later)."""
        assert [a[0] for a in page.actions] == ["restart", "cancel"] and page.focus == 202
        self.calls.append(("yesno", page.title, page.body, page.actions[1][1], page.actions[0][1]))
        return "restart" if self.yesno_answer is True else "cancel"

    def ok(self, heading, body):
        self.calls.append(("ok", heading, body))
        return True


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = FrozenInstallStore(self.root)
        self.builtins = Mock()
        self.visible = platform("Linux")
        self.xbmc = SimpleNamespace(executebuiltin=self.builtins, restart=Mock(), Shutdown=Mock(),
                                    getCondVisibility=lambda c: self.visible(c))
        patcher = patch.dict(sys.modules, {"xbmc": self.xbmc})
        patcher.start()
        self.addCleanup(patcher.stop)
        root = patch("resources.lib.frozen_install.default_frozen_install_root", return_value=self.root)
        root.start()
        self.addCleanup(root.stop)

    def ui(self, yesno=True):
        dialog = Dialog(yesno)
        return make_ui(dialog), dialog

    def assertSafe(self):
        self.xbmc.restart.assert_not_called()
        self.xbmc.Shutdown.assert_not_called()
        for call in self.builtins.call_args_list:
            self.assertIn(call.args[0], ("RestartApp", "Quit"))

    def test_capabilities_follow_documented_platform_support(self):
        for names, expected in ((("Windows",), restart_action.RESTART_APP), (("Linux",), restart_action.RESTART_APP),
                                (("Linux", "Android"), restart_action.MANUAL), (("OSX",), restart_action.EXIT_KODI),
                                (("IOS",), restart_action.MANUAL), (("TVOS",), restart_action.MANUAL), ((), restart_action.MANUAL)):
            self.assertEqual(restart_action.detect_capability(platform(*names)), expected, names)
        def broken(_):
            raise RuntimeError
        self.assertEqual(restart_action.detect_capability(broken), restart_action.MANUAL)

    def test_supported_application_restart_runs_after_durable_state(self):
        self.store.create(transaction())
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.builtins.assert_called_once_with("RestartApp")
        kind, heading, body, later, now = dialog.calls[0]
        self.assertEqual((heading, later, now), (STRINGS[33020], STRINGS[33023], STRINGS[33024]))
        self.assertIn("installing", body)
        self.assertSafe()

    def test_update_repair_wording_and_exit_only_fallback_is_not_labelled_restart(self):
        self.visible = platform("OSX")
        self.store.create(transaction())
        ui, dialog = self.ui()
        ui.repair_message(32810)
        self.builtins.assert_called_once_with("Quit")
        _, _, body, later, action = dialog.calls[0]
        self.assertEqual(action, STRINGS[33025])
        self.assertNotIn("Restart Now", action)
        self.assertIn("updating or repairing", body)
        self.assertIn(STRINGS[33026], body)
        self.assertSafe()

    def test_unsupported_platform_gets_manual_instruction_only(self):
        self.visible = platform("Android")
        self.store.create(transaction())
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.assertEqual(dialog.calls, [("ok", STRINGS[33020], STRINGS[33027])])
        self.builtins.assert_not_called()

    def test_restart_later_and_cancel_leave_everything_untouched(self):
        self.store.create(transaction())
        for answer in (False, None):
            before = self.store.inspect()
            ui, _ = self.ui(yesno=answer)
            ui.install_message(32810)
            self.builtins.assert_not_called()
            self.assertEqual(self.store.inspect(), before)

    def test_no_action_before_durable_restart_state_or_during_incompatible_operation(self):
        ui, dialog = self.ui()
        ui.install_message(32810)                              # no transaction at all
        self.builtins.assert_not_called()
        self.assertEqual(dialog.calls[-1], ("ok", STRINGS[33020], STRINGS[33028]))
        for phase in (FrozenInstallPhase.INSTALLING_SOFTWARE, FrozenInstallPhase.NEEDS_ATTENTION,
                      FrozenInstallPhase.RESUMING):
            with self.subTest(phase=phase):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                other = FrozenInstallStore(Path(tmp.name))
                other.create(transaction(phase))
                self.assertFalse(restart_action.restart_durably_pending(other))
                result = restart_action.request_restart_action(
                    restart_action.RESTART_APP, pending=lambda s=other: restart_action.restart_durably_pending(s))
                self.assertEqual(result.code, "RESTART_NOT_PENDING")
        self.builtins.assert_not_called()

    def test_released_hold_is_not_a_pending_restart(self):
        self.store.create(transaction(activation_hold_ids=("plugin.demo",), activation_hold_released=True))
        self.assertFalse(restart_action.restart_durably_pending(self.store))

    def test_command_failure_leaves_truthful_manual_path(self):
        self.store.create(transaction())
        self.builtins.side_effect = RuntimeError("boom")
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.assertEqual(dialog.calls[-1], ("ok", STRINGS[33020], STRINGS[33028]))
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.AWAITING_RESTART)

    def test_other_messages_and_non_restart_results_never_offer_restart(self):
        ui, dialog = self.ui()
        ui.install_message(32809)
        self.assertEqual([c[0] for c in dialog.calls], ["ok"])
        self.builtins.assert_not_called()


def kodi_stubs(*, abort=False, ok_answers=(True,), props=None, ok_error=None):
    props = {} if props is None else props
    shown = []
    answers = iter(ok_answers)

    class Window:
        def __init__(self, _id): pass
        def setProperty(self, k, v): props[k] = v
        def getProperty(self, k): return props.get(k, "")

    class Dialog:
        def ok(self, heading, body):
            if ok_error:
                raise ok_error
            shown.append((heading, body))
            return next(answers, False)

    class Monitor:
        def abortRequested(self): return abort
        def waitForAbort(self, t): return abort

    xbmc = SimpleNamespace(log=Mock(), LOGINFO=1, LOGERROR=3, Monitor=Monitor, sleep=lambda ms: None,
                           getCondVisibility=lambda c: False)
    xbmcgui = SimpleNamespace(Window=Window, Dialog=Dialog, getCurrentWindowId=lambda: 10000)
    addon = SimpleNamespace(getLocalizedString=lambda i: STRINGS[i])
    xbmcaddon = SimpleNamespace(Addon=lambda _id: addon)
    return {"xbmc": xbmc, "xbmcgui": xbmcgui, "xbmcaddon": xbmcaddon}, shown, props


class ServiceIntegration(unittest.TestCase):
    """Runs the real service.py entrypoint, real stores and the real presenter."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = FrozenInstallStore(self.root)
        self.presentation = PresentationStore(self.root)
        self.startup = patch("resources.lib.startup.run_startup",
                             return_value=StartupStatus(StartupClassification.NO_TRANSACTION))
        self.startup.start()
        self.addCleanup(self.startup.stop)
        root = patch("resources.lib.frozen_install.default_frozen_install_root", return_value=self.root)
        root.start()
        self.addCleanup(root.stop)

    def run_service(self, result=None, *, side_effect=None, clear_transaction=True, **stubs):
        modules, shown, props = kodi_stubs(**stubs)
        def frozen(**kwargs):
            if side_effect is not None:
                raise side_effect
            if clear_transaction and result is not None and result.outcome in ("complete", "failed", "superseded"):
                self.store.path_unlink = True
                for path in (self.store.transaction_path,):
                    if path.exists():
                        path.unlink()
            return result
        self.frozen = Mock(side_effect=frozen)
        with patch.dict(sys.modules, modules), patch("resources.lib.frozen_install.run_frozen_install_startup", self.frozen):
            runpy.run_path(str(SERVICE))
        return shown, props

    def record(self):
        if not (self.root / FILENAME).exists():
            return None
        entries = json.loads((self.root / FILENAME).read_text())["entries"]
        return entries[0] if entries else None

    def test_successful_continuation_shows_persistent_dialog_until_ok_then_never_again(self):
        self.store.create(transaction())
        shown, props = self.run_service(FrozenInstallResult("complete"))
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036])])
        self.assertIsNone(self.record())                       # acknowledged -> consumed
        self.assertEqual(props.get("script.build.manager.completion_presenting"), "")
        shown, _ = self.run_service(None)
        self.assertEqual(shown, [])                            # not shown on later startups
        self.assertEqual(self.frozen.call_count, 1)

    def test_back_or_dismissal_never_acknowledges_and_result_returns_next_startup(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("complete"), ok_answers=(False,) * 9)
        self.assertEqual(len(shown), 5)                        # bounded re-presentation, no OK
        self.assertEqual(self.record()["state"], "pending")
        shown, _ = self.run_service(None, ok_answers=(True,))
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036])])
        self.assertIsNone(self.record())

    def test_shutdown_before_presentation_and_before_acknowledgement_survive(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("complete"), abort=True)
        self.assertEqual(shown, [])
        self.assertEqual(self.record()["outcome"], "complete")
        shown, _ = self.run_service(None, abort=False, ok_answers=(True,))
        self.assertEqual(len(shown), 1)

    def test_presentation_failure_neither_acknowledges_nor_reexecutes(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("complete"), ok_error=RuntimeError("dialog"))
        self.assertEqual(self.record()["outcome"], "complete")
        self.assertEqual(self.frozen.call_count, 1)
        self.run_service(None, ok_answers=(True,))
        self.assertEqual(self.frozen.call_count, 1)            # no transaction -> nothing to continue

    def test_terminal_outcomes_use_their_own_truthful_text(self):
        for outcome, key in (("failed", "failed"), ("needs_attention", "needs_attention")):
            with self.subTest(outcome=outcome):
                self.store.create(transaction())
                shown, _ = self.run_service(FrozenInstallResult(outcome, code="SOME_CODE", message="secret-token-123"))
                self.assertEqual(shown, [(STRINGS[OUTCOME_TEXT[key][0]], STRINGS[OUTCOME_TEXT[key][1]])])
                self.assertNotIn("secret-token-123", json.dumps(shown))
                for path in self.root.glob("*"):
                    if path.is_file():
                        self.assertNotIn(b"secret-token-123", path.read_bytes())

    def test_intermediate_awaiting_restart_is_never_presented_as_a_result(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("awaiting_restart", code="BM020_RESUME_PENDING"),
                                    clear_transaction=False)
        self.assertEqual(shown, [])
        self.assertIsNone(self.record())                       # marker cleared, nothing pending
        self.assertIsNotNone(self.store.inspect())             # transaction untouched

    def test_crash_during_continuation_is_reported_as_unconfirmed_never_success(self):
        self.store.create(transaction())
        self.run_service(None, side_effect=RuntimeError("killed"))
        self.assertEqual(self.record()["state"], "continuation")
        self.store.transaction_path.unlink()                   # the owner finalized before the crash
        shown, _ = self.run_service(None, ok_answers=(True,))
        self.assertEqual(shown, [(STRINGS[33035], STRINGS[33041])])
        self.assertNotIn(STRINGS[33036], json.dumps(shown))

    def test_malformed_and_stale_state_cannot_fabricate_success(self):
        garbage = ('not json', '{"schema":1,"id":"x","state":"pending","outcome":"complete","created":1}',
                   json.dumps({"schema": 1, "id": "a" * 32, "state": "pending", "outcome": "complete",
                               "created": 1, "extra": "x"}),
                   json.dumps({"schema": 1, "id": "a" * 32, "state": "pending", "outcome": "complete", "created": 1}))
        for raw in garbage:
            with self.subTest(raw=raw[:30]):
                (self.root / FILENAME).write_text(raw)
                shown, _ = self.run_service(None, ok_answers=(True,))
                self.assertEqual(shown, [(STRINGS[33035], STRINGS[33041])])
                self.assertIsNone(self.record())

    def test_competing_presenter_is_prevented(self):
        self.presentation.add_result("complete")
        shown, props = self.run_service(None, props={"script.build.manager.completion_presenting": "1"})
        self.assertEqual(shown, [])
        self.assertEqual(self.record()["state"], "pending")

    def test_no_pending_continuation_records_nothing(self):
        shown, _ = self.run_service(FrozenInstallResult("complete"))
        self.assertEqual(shown, [])
        self.assertIsNone(self.record())


class PresentationUnits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = PresentationStore(Path(self.tmp.name))

    def test_mapping_never_turns_intermediate_into_terminal(self):
        for value, expected in (("complete", "complete"), ("superseded", "complete"), ("failed", "failed"),
                                ("needs_attention", "needs_attention"), ("awaiting_restart", None),
                                ("preparation_required", None), ("cancelled", None), ("", None)):
            self.assertEqual(outcome_for_result(SimpleNamespace(outcome=value)), expected)

    def test_all_outcomes_have_distinct_existing_text_and_acknowledge_is_id_bound(self):
        self.assertEqual(len({OUTCOME_TEXT[k] for k in OUTCOME_TEXT}), len(OUTCOME_TEXT))
        for heading, body in OUTCOME_TEXT.values():
            self.assertIn(heading, STRINGS)
            self.assertIn(body, STRINGS)
        record_id = self.store.add_result("partial")
        self.assertFalse(self.store.acknowledge("0" * 32))
        self.assertEqual(self.store.read()[0].outcome, "partial")
        self.assertTrue(self.store.acknowledge(record_id))
        self.assertEqual(self.store.read(), [])

    def test_record_is_private_mode_and_value_free(self):
        self.store.add_result("complete")
        self.assertEqual(oct((self.store.path.stat().st_mode) & 0o777), "0o600")
        data = json.loads(self.store.path.read_text())
        self.assertEqual(set(data), {"schema", "entries"})
        self.assertEqual(set(data["entries"][0]), {"id", "state", "outcome", "created"})

    def test_unacknowledged_result_is_never_overwritten_by_a_later_operation(self):
        first = self.store.add_result("failed")
        self.store.begin_continuation()
        self.store.settle("complete")
        second = self.store.add_result("needs_attention")
        self.assertEqual([(e.outcome, e.state) for e in self.store.read()],
                         [("failed", "pending"), ("complete", "pending"), ("needs_attention", "pending")])
        self.assertEqual(self.store.read()[0].record_id, first)
        self.assertTrue(self.store.acknowledge(second))
        self.assertEqual([e.outcome for e in self.store.read()], ["failed", "complete"])

    def test_uncertain_interruption_is_distinct_from_a_confirmed_outcome(self):
        self.store.add_result("failed")
        self.store.begin_continuation()
        self.store.resolve_crashed_continuation(transaction_present=False)
        self.assertEqual([e.outcome for e in self.store.read()], ["failed", "unconfirmed"])
        self.assertNotIn("complete", [e.outcome for e in self.store.read()])

    def test_overflow_refuses_instead_of_dropping(self):
        from resources.lib.completion_presentation import MAX_ENTRIES, PresentationFull
        for _ in range(MAX_ENTRIES):
            self.store.add_result("failed")
        with self.assertRaises(PresentationFull):
            self.store.add_result("complete")
        self.assertEqual(len(self.store.read()), MAX_ENTRIES)

    def test_begin_if_continuing_only_marks_a_transaction_awaiting_restart(self):
        tx = FrozenInstallStore(Path(self.tmp.name) / "tx")
        self.assertIsNone(begin_if_continuing(self.store, tx))           # nothing to continue
        self.assertEqual(self.store.read(), [])
        tx.create(transaction(FrozenInstallPhase.NEEDS_ATTENTION))
        self.assertIsNone(begin_if_continuing(self.store, tx))
        self.assertEqual(self.store.read(), [])
        self.store.begin_continuation()                                  # stale marker beside a non-awaiting transaction
        self.assertIsNone(begin_if_continuing(self.store, tx))
        self.assertEqual(self.store.read(), [])

    def test_results_recorded_after_the_startup_snapshot_are_not_presented_twice(self):
        old = self.store.add_result("failed")
        snapshot = frozenset(e.record_id for e in self.store.pending())
        self.store.add_result("complete")                      # a foreground workflow's own in-flight result
        ok = Mock(return_value=True)
        present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok, only=snapshot)
        ok.assert_called_once_with(STRINGS[33033], STRINGS[33039])
        self.assertEqual([e.outcome for e in self.store.read()], ["complete"])
        self.assertNotIn(old, [e.record_id for e in self.store.read()])

    def test_dialog_closed_without_ok_is_not_acknowledgement(self):
        self.store.add_result("complete")
        ok = Mock(return_value=None)
        self.assertEqual(present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok), "unacknowledged")
        self.assertEqual(self.store.read()[0].state, "pending")
        for answer in (False, 0, "OK", 1):                  # only the literal True counts
            ok.return_value = answer
            present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok, attempts=1)
        self.assertEqual(len(self.store.read()), 1)
        ok.return_value = True
        self.assertEqual(present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok), "acknowledged")
        self.assertEqual(self.store.read(), [])


class LegacyRestartTests(unittest.TestCase):
    """BM-020B restart transactions are a supported durable restart authority."""

    def setUp(self):
        from resources.lib.transaction import ADDON_ID, TransactionStore
        from tests.test_transaction import _transaction as legacy_transaction
        self.legacy_transaction = legacy_transaction
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile = Path(self.tmp.name)
        self.root = self.profile / "addon_data" / ADDON_ID
        self.root.mkdir(parents=True)
        self.legacy = TransactionStore(str(self.profile))
        self.frozen = FrozenInstallStore(self.root)
        self.builtins = Mock()
        self.xbmc = SimpleNamespace(executebuiltin=self.builtins, restart=Mock(),
                                    getCondVisibility=platform("Linux"))
        for patcher in (patch.dict(sys.modules, {"xbmc": self.xbmc}),
                        patch("resources.lib.frozen_install.default_frozen_install_root", return_value=self.root)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def dialogs(self):
        dialog = Dialog(True)
        return make_ui(dialog), dialog

    def test_legacy_awaiting_restart_without_any_hold_is_actionable(self):
        self.legacy.create(self.legacy_transaction())
        self.assertTrue(restart_action.restart_durably_pending())
        ui, dialog = self.dialogs()
        ui.install_message(32810)
        self.builtins.assert_called_once_with("RestartApp")
        self.assertEqual([c[0] for c in dialog.calls], ["yesno"])        # no failure text shown

    def test_every_legacy_safety_check_is_preserved(self):
        from resources.lib.transaction import TransactionPhase
        self.assertFalse(restart_action.restart_durably_pending())        # nothing durable at all
        self.legacy.create(self.legacy_transaction(phase=TransactionPhase.RESUMING))
        self.assertFalse(restart_action.restart_durably_pending())        # incompatible phase
        result = restart_action.request_restart_action(restart_action.RESTART_APP)
        self.assertEqual(result.code, "RESTART_NOT_PENDING")
        self.builtins.assert_not_called()

    def test_corrupt_legacy_record_is_never_treated_as_pending(self):
        self.legacy.create(self.legacy_transaction())
        Path(self.legacy.transaction_path).write_text("{not json")
        self.assertFalse(restart_action.restart_durably_pending())

    def test_mixed_authorities_require_both_to_agree(self):
        self.legacy.create(self.legacy_transaction())
        self.frozen.create(transaction(FrozenInstallPhase.NEEDS_ATTENTION))
        self.assertFalse(restart_action.restart_durably_pending())
        self.assertTrue(restart_action.restart_durably_pending(
            FrozenInstallStore(Path(self.tmp.name) / "empty"), self.legacy))   # legacy alone, frozen absent

    def test_frozen_hold_requirement_applies_only_when_a_hold_exists(self):
        self.frozen.create(transaction())                                 # no hold ids: not required
        self.assertTrue(restart_action.restart_durably_pending(self.frozen, None))
        self.frozen.transaction_path.unlink()
        self.frozen.create(transaction(activation_hold_ids=("plugin.demo",), activation_hold_released=True))
        self.assertFalse(restart_action.restart_durably_pending(self.frozen, None))


class ImmediateResultPersistence(unittest.TestCase):
    """Immediate terminal results reuse the one presentation store."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        root = patch("resources.lib.frozen_install.default_frozen_install_root", return_value=self.root)
        root.start()
        self.addCleanup(root.stop)
        self.store = PresentationStore(self.root)

    def dialogs(self, answer):
        dialog = Mock()
        dialog.ok.return_value = answer
        return NativeDialogs(Addon(), dialog, lambda ms: None, result_recorder=ResultRecorder()), dialog

    def test_explicit_ok_consumes_only_the_presentation(self):
        ui, dialog = self.dialogs(True)
        ui.record_terminal_result("complete")
        self.assertEqual([e.outcome for e in self.store.read()], ["complete"])    # durable BEFORE the dialog
        ui.install_message(32809)
        self.assertEqual(self.store.read(), [])
        dialog.ok.assert_called_once_with(STRINGS[32101], STRINGS[32809])

    def test_back_dismissal_or_shutdown_leaves_the_result_for_next_startup(self):
        for answer in (False, None):
            ui, _ = self.dialogs(answer)
            ui.record_terminal_result("failed")
            ui.install_message(32814)
        self.assertEqual([e.outcome for e in self.store.pending()], ["failed", "failed"])

    def test_exit_before_the_dialog_returns_still_presents_at_next_startup(self):
        ui, dialog = self.dialogs(True)
        ui.record_terminal_result("needs_attention")
        dialog.ok.side_effect = RuntimeError("Kodi exiting")
        with self.assertRaises(RuntimeError):
            ui.repair_message(32817)
        self.assertEqual([e.outcome for e in self.store.pending()], ["needs_attention"])
        modules, shown, _ = kodi_stubs(ok_answers=(True,))
        with patch.dict(sys.modules, modules), \
             patch("resources.lib.startup.run_startup",
                   return_value=StartupStatus(StartupClassification.NO_TRANSACTION)):
            runpy.run_path(str(SERVICE))
        self.assertEqual(shown, [(STRINGS[33034], STRINGS[33040])])
        self.assertEqual(self.store.read(), [])

    def test_unrelated_messages_do_not_consume_or_create_results(self):
        ui, dialog = self.dialogs(True)
        ui.install_message(32808)
        self.assertEqual(self.store.read(), [])
        self.store.add_result("failed")
        ui.install_message(32808)                                           # not a recorded in-flight result
        self.assertEqual(len(self.store.read()), 1)

    def test_persistence_failure_never_blocks_or_changes_the_presentation(self):
        ui, dialog = self.dialogs(True)
        with patch.object(PresentationStore, "add_result", side_effect=OSError("disk")):
            ui.record_terminal_result("complete")
        ui.install_message(32809)
        dialog.ok.assert_called_once()

    def test_an_earlier_unacknowledged_result_survives_a_new_immediate_result(self):
        self.store.add_result("failed")
        ui, _ = self.dialogs(True)
        ui.record_terminal_result("complete")
        ui.install_message(32809)
        self.assertEqual([e.outcome for e in self.store.read()], ["failed"])

    def test_partial_outcome_is_recorded_for_reviewed_exceptions(self):
        from resources.lib.install_workflow import terminal_outcome
        with_choices = SimpleNamespace(choices=(("a", 1),))
        done = SimpleNamespace(outcome="complete")
        self.assertEqual(terminal_outcome(done, with_choices), "partial")
        self.assertEqual(terminal_outcome(done, SimpleNamespace(choices=())), "complete")
        self.assertEqual(terminal_outcome(done, SimpleNamespace(choices=()), exceptions=True), "partial")


class FurtherRestartPrompt(unittest.TestCase):
    """A continuation that durably establishes another restart asks for explicit action again."""
    setUp = ServiceIntegration.setUp
    record = ServiceIntegration.record

    def advance(self, **changes):
        return transaction(**changes)

    def run_with_restart(self, outcome_code, new_transaction, *, answer=False, visible=("Linux",)):
        if self.store.transaction_path.exists():
            self.store.transaction_path.unlink()
        self.store.create(transaction())
        modules, shown, props = kodi_stubs()
        modules["xbmc"].executebuiltin = Mock()
        modules["xbmc"].restart = Mock()
        modules["xbmc"].getCondVisibility = platform(*visible)
        dialog_calls = []
        class Dialog:
            def ok(self_inner, heading, body): shown.append((heading, body)); return True
        modules["xbmcgui"].Dialog = Dialog
        def show(_self, page):
            dialog_calls.append((page.title, page.body, page.actions[1][1], page.actions[0][1]))
            return "restart" if answer else "cancel"
        def frozen(**kwargs):
            if new_transaction is not None and new_transaction != transaction():
                self.store.transaction_path.unlink()
                self.store.create(new_transaction)
            return FrozenInstallResult("awaiting_restart", transaction=new_transaction, code=outcome_code)
        with patch.dict(sys.modules, modules), patch.object(CreateDialogs, "_show", show), \
             patch("resources.lib.frozen_install.run_frozen_install_startup", side_effect=frozen):
            runpy.run_path(str(SERVICE))
        return shown, dialog_calls, modules["xbmc"]

    def test_new_restart_boundary_presents_the_actionable_dialog_without_acting(self):
        newer = transaction(lifecycle_restart_count=1, originating_kodi_session_id="22222222-2222-4222-8222-222222222222")
        shown, dialogs, xbmc = self.run_with_restart("CONFIGURATION_RESTART", newer, answer=False)
        self.assertEqual(len(dialogs), 1)
        self.assertEqual(dialogs[0][0], STRINGS[33020])
        self.assertEqual(dialogs[0][1], STRINGS[33029])
        xbmc.executebuiltin.assert_not_called()                 # Restart Later: nothing happens
        xbmc.restart.assert_not_called()
        self.assertIsNone(self.record())

    def test_explicit_restart_now_is_requested_exactly_once_never_automatically(self):
        newer = transaction(lifecycle_restart_count=1, originating_kodi_session_id="22222222-2222-4222-8222-222222222222")
        _, dialogs, xbmc = self.run_with_restart("CONFIGURATION_RESTART", newer, answer=True)
        xbmc.executebuiltin.assert_called_once_with("RestartApp")
        self.assertEqual(len(dialogs), 1)                       # no loop: one prompt, one explicit action

    def test_waiting_results_without_a_new_boundary_are_not_prompted(self):
        for code in ("BM020_RESUME_PENDING", "SAME_SESSION", "FROZEN_STARTUP_WAITING"):
            with self.subTest(code=code):
                same = transaction()
                shown, dialogs, xbmc = self.run_with_restart(code, same)
                self.assertEqual(dialogs, [])
                xbmc.executebuiltin.assert_not_called()

    def test_exit_only_platform_uses_exit_wording_for_the_further_restart(self):
        newer = transaction(lifecycle_restart_count=2, originating_kodi_session_id="22222222-2222-4222-8222-222222222222")
        _, dialogs, xbmc = self.run_with_restart("CONFIGURATION_RESTART", newer, answer=True, visible=("OSX",))
        self.assertEqual(dialogs[0][3], STRINGS[33025])
        self.assertNotIn("Restart Now", dialogs[0][3])
        xbmc.executebuiltin.assert_called_once_with("Quit")

    def test_unacknowledged_result_is_shown_before_the_restart_prompt(self):
        self.presentation.add_result("failed")
        newer = transaction(lifecycle_restart_count=1, originating_kodi_session_id="22222222-2222-4222-8222-222222222222")
        shown, dialogs, _ = self.run_with_restart("CONFIGURATION_RESTART", newer, answer=False)
        self.assertEqual(shown, [(STRINGS[33033], STRINGS[33039])])
        self.assertEqual(len(dialogs), 1)

    def test_baseline_helper_rejects_missing_inputs(self):
        from resources.lib.completion_presentation import further_restart_required
        self.assertFalse(further_restart_required(None, SimpleNamespace(outcome="awaiting_restart", transaction=transaction())))
        self.assertFalse(further_restart_required(object(), SimpleNamespace(outcome="complete", transaction=None)))


class CompositionRoots(unittest.TestCase):
    def test_foreground_and_service_inject_the_reviewed_services(self):
        root = Path(__file__).resolve().parents[1]
        default = (root / "default.py").read_text()
        service = (root / "service.py").read_text()
        for needle in ("restart_service=RestartService()", "result_recorder=ResultRecorder()"):
            self.assertIn(needle, default)
        self.assertIn("restart_service=RestartService()", service)

    def test_presentation_layer_imports_no_engine_module(self):
        import ast
        source = (Path(__file__).resolve().parents[1] / "resources/lib/ui/native_dialogs.py").read_text()
        modules = {n.module for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)}
        self.assertFalse({m for m in modules if m.startswith(("resources.lib.restart_action",
                         "resources.lib.completion_presentation", "resources.lib.frozen_install"))})


if __name__ == "__main__":
    unittest.main()
