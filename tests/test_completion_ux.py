"""Restart authority, durable result presentation and shared ownership (offline, mocked Kodi).

Each Codex blocker from the independent review of cb638e10 is reproduced here as a
deterministic interleaving against the production code paths.
"""
import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from resources.lib import restart_action
from resources.lib.completion_presentation import (
    FILENAME, MAX_ENTRIES, OUTCOME_TEXT, PresentationFull, PresentationStore, PresentationUnavailable,
    ResultRecorder, UNSAVED_NOTICE_ID, begin_if_continuing, default_completion_evidence, further_restart_required,
    operation_id, outcome_for_result,
    present_pending_result, target_key)
from resources.lib.frozen_install import (
    AddonUpdatePolicy, FrozenInstallCoordinator, FrozenInstallPhase, FrozenInstallResult, FrozenInstallStore,
    FrozenInstallTransaction, FrozenLifecycleStage)
from resources.lib.restart_action import RestartAuthority, RestartService
from resources.lib.startup import StartupClassification, StartupStatus
from resources.lib.status_model import OperationKind
from resources.lib.ui.create_dialogs import CreateDialogs
from resources.lib.ui.native_dialogs import NativeDialogs
from tests.test_status_ui import Addon, STRINGS

SESSION = "11111111-1111-4111-8111-111111111111"
SESSION_B = "22222222-2222-4222-8222-222222222222"
ENTRY = "a" * 64
PROFILE = "desk"
TARGET = target_key(ENTRY, PROFILE)
SESSION_OLD = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"       # the Kodi process that reserved
SESSION_NEW = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"       # the Kodi process that starts afterwards
SERVICE = Path(os.environ.get("BM_SERVICE_UNDER_TEST", Path(__file__).resolve().parents[1] / "service.py"))
HOLD = ("plugin.demo",)
QUIESCENCE = FrozenLifecycleStage.QUIESCENCE_AWAITING_RESTART


def transaction(phase=FrozenInstallPhase.AWAITING_RESTART, **extra):
    fields = dict(
        transaction_id="33333333-3333-4333-8333-333333333333", build_id="demo",
        manifest_path="/fixture.json", device_profile_id="test", manifest_fingerprint="a" * 64,
        phase=phase, originating_kodi_session_id=SESSION,
        original_update_policy=AddonUpdatePolicy.AUTOMATIC,
        created_at="2026-12-08T00:00:00Z", updated_at="2026-12-08T00:00:00Z")
    fields.update(extra)
    return FrozenInstallTransaction(**fields)


def held(**extra):
    fields = dict(lifecycle_stage=QUIESCENCE, activation_hold_ids=HOLD, activation_hold_released=False)
    fields.update(extra)
    return transaction(**fields)


def platform(*names, label="Linux (6.1.0)"):
    visible = lambda condition: condition.startswith("System.Platform.") and condition.split(".")[-1] in names
    return visible, (lambda name: label)


class Dialog:
    """Native dialog stub plus the CreateDialogs seam; ``on_show`` runs while the skin page is open."""

    def __init__(self, choose="restart"):
        self.choose, self.calls, self.on_show = choose, [], None
        self.ok = Mock(return_value=True)

    def show_page(self, page):
        assert [a[0] for a in page.actions] == ["restart", "cancel"] and page.focus == 202
        self.calls.append(("page", page.title, page.body, page.actions[1][1], page.actions[0][1]))
        if self.on_show:
            self.on_show()
        return self.choose


def authority(frozen=None, legacy=None, *, kind=OperationKind.RESTART_REQUIRED, verifier=lambda t: True):
    return RestartAuthority(frozen_store=frozen, legacy_store=legacy, hold_verifier=verifier,
                            operation_status=lambda: SimpleNamespace(kind=kind))


def make_ui(dialog, auth=None, recorder=None):
    addon = Addon()
    return NativeDialogs(addon, dialog, lambda ms: None, create_dialogs=CreateDialogs(addon, show=dialog.show_page),
                         restart_service=RestartService(auth), result_recorder=recorder)


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)


class RestartBase(TempCase):
    def setUp(self):
        super().setUp()
        self.store = FrozenInstallStore(self.root / "frozen")
        self.builtins = Mock()
        self.visible, self.label = platform("Linux")
        self.xbmc = SimpleNamespace(executebuiltin=self.builtins, restart=Mock(), Shutdown=Mock(),
                                    getCondVisibility=lambda c: self.visible(c), getInfoLabel=lambda n: self.label(n))
        patcher = patch.dict(sys.modules, {"xbmc": self.xbmc})
        patcher.start()
        self.addCleanup(patcher.stop)

    def ui(self, *, auth=None, choose="restart"):
        dialog = Dialog(choose)
        return make_ui(dialog, auth or authority(self.store)), dialog

    def assertNoDispatch(self):
        self.builtins.assert_not_called()
        self.xbmc.restart.assert_not_called()
        self.xbmc.Shutdown.assert_not_called()


class PlatformTests(unittest.TestCase):
    def test_capabilities_follow_documented_platform_support(self):
        cases = (
            (("Windows",), "Windows 10", restart_action.RESTART_APP),
            (("Windows", "UWP"), "Windows 10", restart_action.MANUAL),
            (("Linux",), "Linux (6.1.0)", restart_action.RESTART_APP),
            (("Linux", "Android"), "Android", restart_action.MANUAL),
            (("OSX",), "macOS 14", restart_action.EXIT_KODI),
            (("IOS",), "iOS", restart_action.MANUAL), (("TVOS",), "tvOS", restart_action.MANUAL), ((), "x", restart_action.MANUAL))
        for names, label, expected in cases:
            visible, info = platform(*names, label=label)
            self.assertEqual(restart_action.detect_capability(visible, info), expected, names)

    def test_freebsd_which_kodi_reports_as_linux_is_manual(self):
        for label in ("FreeBSD (13.2-RELEASE)", "OpenBSD 7.4", "NetBSD", "DragonFly BSD", "", "   "):
            visible, info = platform("Linux", label=label)
            self.assertEqual(restart_action.detect_capability(visible, info), restart_action.MANUAL, label)

    def test_unreadable_platform_falls_back_to_manual(self):
        def broken(_):
            raise RuntimeError
        self.assertEqual(restart_action.detect_capability(broken, broken), restart_action.MANUAL)
        visible, _ = platform("Linux")
        self.assertEqual(restart_action.detect_capability(visible, broken), restart_action.MANUAL)


class RestartAuthorityTests(RestartBase):
    """Codex 1A/1B: the dialog is bound to an exact durable boundary revalidated before dispatch."""

    def setUp(self):
        super().setUp()
        manifest = patch("resources.lib.frozen_install.load_transaction_manifest", return_value=SimpleNamespace())
        manifest.start()
        self.addCleanup(manifest.stop)

    def test_valid_frozen_boundary_dispatches_the_allowlisted_command_once(self):
        self.store.create(held())
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.builtins.assert_called_once_with("RestartApp")
        kind, heading, body, later, now = dialog.calls[0]
        self.assertEqual((heading, later, now), (STRINGS[33020], STRINGS[33023], STRINGS[33024]))
        self.assertIn("installing", body)
        self.xbmc.restart.assert_not_called()

    def test_exit_only_platform_is_labelled_exit_not_restart(self):
        self.visible, self.label = platform("OSX", label="macOS 14")
        self.store.create(held())
        ui, dialog = self.ui()
        ui.repair_message(32810)
        self.builtins.assert_called_once_with("Quit")
        _, _, body, _, action = dialog.calls[0]
        self.assertEqual(action, STRINGS[33025])
        self.assertIn("updating or repairing", body)
        self.assertIn(STRINGS[33026], body)

    def test_codex_1a_replacement_transaction_while_the_dialog_is_open_dispatches_nothing(self):
        self.store.create(held())
        ui, dialog = self.ui()
        def replace_with_b():
            self.store.transaction_path.unlink()
            self.store.create(held(transaction_id="44444444-4444-4444-8444-444444444444",
                                   originating_kodi_session_id=SESSION_B))
        dialog.on_show = replace_with_b
        ui.install_message(32810)
        self.assertNoDispatch()
        self.assertEqual(dialog.ok.call_args.args, (STRINGS[33020], STRINGS[33043]))   # truthful, not "closed"

    def test_changed_session_phase_generation_or_stamp_each_invalidate_the_choice(self):
        variants = {
            "session": held(originating_kodi_session_id=SESSION_B),
            "generation": held(lifecycle_restart_count=1),
            "stamp": held(updated_at="2026-12-08T01:00:00Z"),
            "phase": held().__class__(**{**held().__dict__, "phase": FrozenInstallPhase.NEEDS_ATTENTION}),
        }
        for name, changed in variants.items():
            with self.subTest(change=name):
                self.builtins.reset_mock()
                if self.store.transaction_path.exists():
                    self.store.transaction_path.unlink()
                self.store.create(held())
                ui, dialog = self.ui()
                def swap(changed=changed):
                    self.store.transaction_path.unlink()
                    self.store.create(changed)
                dialog.on_show = swap
                ui.install_message(32810)
                self.assertNoDispatch()

    def test_codex_1b_quiescence_with_an_empty_hold_list_authorizes_nothing(self):
        for hold_free in (transaction(lifecycle_stage=QUIESCENCE),                         # stage needs a hold, none stored
                          transaction(lifecycle_stage=QUIESCENCE, activation_hold_released=False)):
            with self.subTest(txn=hold_free.lifecycle_stage):
                if self.store.transaction_path.exists():
                    self.store.transaction_path.unlink()
                self.store.create(hold_free)
                # real plan-derived requirement: the stage demands a hold but none is derived/stored
                coordinator = _coordinator(required=(), readiness=())
                auth = authority(self.store, verifier=coordinator.restart_hold_requirement_satisfied)
                self.assertIsNone(auth.capture())
                ui, dialog = self.ui(auth=auth)
                ui.install_message(32810)
                self.assertNoDispatch()

    def test_missing_released_or_inconsistent_required_hold_is_refused(self):
        for name, txn, required, readiness in (
                ("released", held(activation_hold_released=True), HOLD, HOLD),
                ("stage-without-hold", transaction(lifecycle_stage=QUIESCENCE), HOLD, HOLD),
                ("plan-requires-more", held(), ("plugin.demo", "plugin.dep"), HOLD),
                ("plan-requires-none", held(), (), ()),
                ("readiness-empty", held(), HOLD, ()),
                ("hold-not-covering-readiness", held(), HOLD, ("plugin.other",)),
                ("unexpected-stage", held().__class__(**{**held().__dict__, "lifecycle_stage": FrozenLifecycleStage.ACTIVATION_RELEASED}), HOLD, HOLD)):
            with self.subTest(case=name):
                self.assertFalse(_coordinator(required=required, readiness=readiness).restart_hold_requirement_satisfied(txn))
        broken = _coordinator(required=HOLD, readiness=HOLD)
        broken._restore_resolution = Mock(side_effect=RuntimeError("manifest unavailable"))
        self.assertFalse(broken.restart_hold_requirement_satisfied(held()))

    def test_valid_derived_holds_and_hold_free_installs_are_accepted(self):
        self.assertTrue(_coordinator(required=HOLD, readiness=HOLD).restart_hold_requirement_satisfied(held()))
        config = transaction(lifecycle_stage=FrozenLifecycleStage.CONFIGURATION_AWAITING_RESTART,
                             activation_hold_ids=HOLD, activation_hold_released=False)
        self.assertTrue(_coordinator(required=HOLD, readiness=HOLD).restart_hold_requirement_satisfied(config))
        self.assertTrue(_coordinator(required=(), readiness=()).restart_hold_requirement_satisfied(transaction()))

    def test_competing_operation_before_confirmation_dispatches_nothing(self):
        self.store.create(held())
        state = {"kind": OperationKind.RESTART_REQUIRED}
        auth = RestartAuthority(frozen_store=self.store, hold_verifier=lambda t: True,
                                operation_status=lambda: SimpleNamespace(kind=state["kind"]))
        ui, dialog = self.ui(auth=auth)
        dialog.on_show = lambda: state.update(kind=OperationKind.NEEDS_ATTENTION)
        ui.install_message(32810)
        self.assertNoDispatch()
        for kind in (OperationKind.NEEDS_ATTENTION, OperationKind.UNAVAILABLE, OperationKind.NONE):
            self.assertIsNone(authority(self.store, kind=kind).capture())

    def test_restart_later_back_and_command_failure_change_nothing(self):
        self.store.create(held())
        for choose in ("cancel", None, False):
            ui, _ = self.ui(choose=choose)
            ui.install_message(32810)
        self.assertNoDispatch()
        self.assertEqual(self.store.inspect(), held())
        self.builtins.side_effect = RuntimeError("boom")
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.assertEqual(dialog.ok.call_args.args, (STRINGS[33020], STRINGS[33028]))
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.AWAITING_RESTART)

    def test_manual_unsupported_platform_and_missing_authority_are_truthful(self):
        self.visible, self.label = platform("Android", label="Android")
        self.store.create(held())
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.assertEqual(dialog.ok.call_args.args, (STRINGS[33020], STRINGS[33027]))
        self.visible, self.label = platform("Linux")
        self.store.transaction_path.unlink()
        ui, dialog = self.ui()
        ui.install_message(32810)
        self.assertEqual(dialog.ok.call_args.args, (STRINGS[33020], STRINGS[33043]))
        self.assertNoDispatch()

    def test_locks_are_held_across_dispatch_so_authority_cannot_be_replaced_in_the_gap(self):
        self.store.create(held())
        auth = authority(self.store)
        boundary = auth.capture()
        seen = {}
        def execute(command):
            try:
                self.store.transition_expected(transaction_id=held().transaction_id,
                                               expected_phase=FrozenInstallPhase.AWAITING_RESTART,
                                               new_phase=FrozenInstallPhase.NEEDS_ATTENTION,
                                               status_code="X", status_message="x")
                seen["replaced"] = True
            except Exception:
                seen["replaced"] = False
        result = auth.dispatch(restart_action.RESTART_APP, boundary, execute)
        self.assertEqual((result.requested, seen), (True, {"replaced": False}))
        self.assertEqual(self.store.inspect(), held())        # and the lock is released afterwards
        with self.store.locked():                                 # ... and the lock is free again
            pass

    def test_a_busy_owner_is_a_competing_operation_and_blocks_dispatch(self):
        self.store.create(held())
        auth = authority(self.store)
        boundary = auth.capture()
        execute = Mock()
        with self.store.locked():                              # another operation owns the transaction
            result = auth.dispatch(restart_action.RESTART_APP, boundary, execute)
        self.assertEqual((result.requested, result.code), (False, restart_action.BUSY))
        execute.assert_not_called()

    def test_only_the_two_allowlisted_commands_can_ever_be_requested(self):
        self.store.create(held())
        auth = authority(self.store)
        boundary = auth.capture()
        for capability in ("reboot", "shell", "", restart_action.MANUAL, None):
            execute = Mock()
            result = auth.dispatch(capability, boundary, execute)
            self.assertEqual(result.code, restart_action.UNSUPPORTED)
            execute.assert_not_called()
        self.assertEqual(auth.dispatch(restart_action.RESTART_APP, None, Mock()).code, restart_action.NOT_PENDING)


def _coordinator(*, required, readiness):
    coordinator = object.__new__(FrozenInstallCoordinator)
    coordinator.manifest_loader = Mock()
    coordinator._restore_resolution = Mock(return_value=(SimpleNamespace(), (), None))
    coordinator._transaction_profile = Mock(return_value=SimpleNamespace())
    coordinator._activation_hold_ids = Mock(return_value=tuple(required))
    coordinator._registry_readiness_ids = Mock(return_value=tuple(readiness))
    return coordinator


class LegacyRestartTests(RestartBase):
    def setUp(self):
        super().setUp()
        from resources.lib.transaction import ADDON_ID, TransactionStore
        from tests.test_transaction import _transaction as legacy_transaction
        self.legacy_transaction = legacy_transaction
        self.profile = self.root / "profile"
        (self.profile / "addon_data" / ADDON_ID).mkdir(parents=True)
        self.legacy = TransactionStore(str(self.profile))

    def test_legacy_awaiting_restart_needs_no_frozen_hold_and_is_actionable(self):
        self.legacy.create(self.legacy_transaction())
        auth = authority(None, self.legacy)
        self.assertIsNotNone(auth.capture())
        ui, dialog = self.ui(auth=auth)
        ui.install_message(32810)
        self.builtins.assert_called_once_with("RestartApp")
        self.assertEqual([c[0] for c in dialog.calls], ["page"])
        self.assertFalse(dialog.ok.called)                     # the old inaccurate failure text is gone

    def test_every_legacy_safety_check_is_preserved(self):
        from resources.lib.transaction import TransactionPhase
        self.assertIsNone(authority(None, self.legacy).capture())               # nothing durable
        self.legacy.create(self.legacy_transaction(phase=TransactionPhase.RESUMING))
        self.assertIsNone(authority(None, self.legacy).capture())               # incompatible phase
        self.assertIsNone(authority(None, self.legacy, kind=OperationKind.NEEDS_ATTENTION).capture())

    def test_changed_legacy_generation_or_identity_invalidates_the_choice(self):
        self.legacy.create(self.legacy_transaction())
        auth = authority(None, self.legacy)
        ui, dialog = self.ui(auth=auth)
        def replace():
            Path(self.legacy.transaction_path).unlink()
            self.legacy.create(self.legacy_transaction().__class__(**{**self.legacy_transaction().__dict__,
                                                                      "restart_attempt_count": 1}))
        dialog.on_show = replace
        ui.install_message(32810)
        self.assertNoDispatch()

    def test_corrupt_legacy_record_is_never_treated_as_pending(self):
        self.legacy.create(self.legacy_transaction())
        Path(self.legacy.transaction_path).write_text("{not json")
        self.assertIsNone(authority(None, self.legacy).capture())

    def test_mixed_authorities_require_both_to_agree_and_to_be_unchanged(self):
        self.legacy.create(self.legacy_transaction())
        self.store.create(held(phase=FrozenInstallPhase.NEEDS_ATTENTION))
        self.assertIsNone(authority(self.store, self.legacy).capture())
        self.store.transaction_path.unlink()
        self.store.create(held())
        auth = authority(self.store, self.legacy)
        boundary = auth.capture()
        self.assertTrue(boundary.frozen and boundary.legacy)
        self.assertEqual(auth.dispatch(restart_action.RESTART_APP, boundary, Mock()).code, "REQUESTED")


def kodi_stubs(*, abort=False, ok_answers=(True,), ok_error=None, modal_polls=0, session=SESSION_NEW):
    shown = []
    answers = iter(ok_answers)
    conditions = []
    polls = {"n": modal_polls}

    class Dialog:
        def ok(self, heading, body):
            if ok_error:
                raise ok_error
            shown.append((heading, body))
            return next(answers, False)

    class Monitor:
        def abortRequested(self): return abort
        def waitForAbort(self, t): return abort

    def visible(condition):
        conditions.append(condition)
        if condition in ("System.HasActiveModalDialog", "System.HasVisibleModalDialog") and polls["n"] > 0:
            polls["n"] -= 1
            return True
        return False

    xbmc = SimpleNamespace(log=Mock(), LOGINFO=1, LOGERROR=3, Monitor=Monitor, sleep=lambda ms: None,
                           getCondVisibility=visible, getInfoLabel=lambda n: "Linux (6.1.0)")
    properties = {"script.build.manager.kodi_session_id": session}       # Kodi's process-scoped window property

    class Window:
        def __init__(self, _id): pass
        def getProperty(self, key): return properties.get(key, "")
        def setProperty(self, key, value): properties[key] = value

    xbmcgui = SimpleNamespace(Window=Window, Dialog=Dialog, getCurrentWindowId=lambda: 10000)
    addon = SimpleNamespace(getLocalizedString=lambda i: STRINGS[i])
    return {"xbmc": xbmc, "xbmcgui": xbmcgui, "xbmcaddon": SimpleNamespace(Addon=lambda _id: addon)}, shown, conditions


class ServiceBase(TempCase):
    def setUp(self):
        super().setUp()
        self.store = FrozenInstallStore(self.root)
        self.presentation = PresentationStore(self.root)
        for patcher in (
                patch("resources.lib.startup.run_startup",
                      return_value=StartupStatus(StartupClassification.NO_TRANSACTION)),
                patch("resources.lib.frozen_install.default_frozen_install_root", return_value=self.root),
                patch("resources.lib.restart_action._default_hold_verifier", return_value=True),
                patch("resources.lib.restart_action._default_operation_status",
                      return_value=SimpleNamespace(kind=OperationKind.RESTART_REQUIRED))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def entries(self):
        path = self.root / FILENAME
        return json.loads(path.read_text())["entries"] if path.exists() else []

    def run_service(self, result=None, *, side_effect=None, clear=True, extra_patches=(), **stubs):
        modules, shown, conditions = kodi_stubs(**stubs)
        def frozen(**kwargs):
            if side_effect is not None:
                raise side_effect
            if clear and result is not None and result.outcome in ("complete", "failed", "needs_attention", "superseded"):
                if self.store.transaction_path.exists():
                    self.store.transaction_path.unlink()
            return result
        self.frozen = Mock(side_effect=frozen)
        patches = [patch.dict(sys.modules, modules), patch("resources.lib.frozen_install.run_frozen_install_startup", self.frozen)]
        patches += list(extra_patches)
        from contextlib import ExitStack
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            runpy.run_path(str(SERVICE))
        return shown, conditions


class ServiceIntegration(ServiceBase):
    def test_successful_continuation_shows_persistent_dialog_until_ok_then_never_again(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("complete"))
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036])])
        self.assertEqual(self.entries(), [])
        shown, _ = self.run_service(None)
        self.assertEqual(shown, [])
        self.assertEqual(self.frozen.call_count, 1)

    def test_back_dismissal_or_shutdown_never_acknowledges(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("complete"), ok_answers=(False,) * 9)
        self.assertEqual(len(shown), 5)
        self.assertEqual(self.entries()[0]["state"], "pending")
        shown, _ = self.run_service(None, abort=True)
        self.assertEqual((shown, len(self.entries())), ([], 1))
        shown, _ = self.run_service(None, ok_answers=(True,))
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036])])
        self.assertEqual(self.entries(), [])

    def test_presentation_failure_neither_acknowledges_nor_reexecutes(self):
        self.store.create(transaction())
        self.run_service(FrozenInstallResult("complete"), ok_error=RuntimeError("dialog"))
        self.assertEqual(self.entries()[0]["outcome"], "complete")
        self.run_service(None, ok_answers=(True,))
        self.assertEqual(self.frozen.call_count, 1)
        self.assertEqual(self.entries(), [])

    def test_terminal_outcomes_use_their_own_truthful_text_and_leak_nothing(self):
        for outcome in ("failed", "needs_attention"):
            with self.subTest(outcome=outcome):
                self.store.create(transaction())
                shown, _ = self.run_service(FrozenInstallResult(outcome, code="SOME_CODE", message="secret-token-123"))
                self.assertEqual(shown, [(STRINGS[OUTCOME_TEXT[outcome][0]], STRINGS[OUTCOME_TEXT[outcome][1]])])
                for path in self.root.glob("*"):
                    if path.is_file():
                        self.assertNotIn(b"secret-token-123", path.read_bytes())

    def test_intermediate_awaiting_restart_is_never_presented_as_a_result(self):
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("awaiting_restart", code="BM020_RESUME_PENDING"), clear=False)
        self.assertEqual((shown, self.entries()), ([], []))
        self.assertIsNotNone(self.store.inspect())

    def test_crash_during_continuation_is_unconfirmed_never_success(self):
        self.store.create(transaction())
        self.run_service(None, side_effect=RuntimeError("killed"))
        self.assertEqual(self.entries()[0]["state"], "continuation")
        self.store.transaction_path.unlink()
        shown, _ = self.run_service(None, ok_answers=(True,))
        self.assertEqual(shown, [(STRINGS[33035], STRINGS[33041])])

    def test_malformed_and_stale_state_cannot_fabricate_success(self):
        old = {"schema": 1, "entries": [{"id": "a" * 32, "state": "pending", "outcome": "complete", "created": 1}]}
        for raw in ("not json", '{"schema":1,"entries":[{"id":"x"}]}', json.dumps(old),
                    json.dumps({"schema": 1, "entries": [{"id": "a" * 32, "state": "pending", "outcome": "complete",
                                                         "created": 1, "extra": "x"}]})):
            with self.subTest(raw=raw[:28]):
                (self.root / FILENAME).write_text(raw)
                shown, _ = self.run_service(None, ok_answers=(True,))
                self.assertEqual(shown, [(STRINGS[33035], STRINGS[33041])])
                self.assertEqual(self.entries(), [])

    def test_gui_readiness_uses_the_supported_kodi_21_modal_conditions(self):
        self.presentation.add_result("complete")
        shown, conditions = self.run_service(None, modal_polls=3, ok_answers=(True,))
        self.assertNotIn("System.HasModalDialog", conditions)
        self.assertIn("System.HasActiveModalDialog", conditions)
        self.assertIn("System.HasVisibleModalDialog", conditions)
        self.assertEqual(len(shown), 1)                         # waited out the modal, then presented

    def test_a_competing_presentation_claim_blocks_the_dialog_without_losing_the_result(self):
        self.presentation.add_result("complete")
        with self.presentation.claim() as owned:
            self.assertTrue(owned)
            shown, _ = self.run_service(None)
        self.assertEqual((shown, len(self.entries())), ([], 1))
        shown, _ = self.run_service(None, ok_answers=(True,))
        self.assertEqual(len(shown), 1)

    def test_service_recovers_an_abandoned_reservation_on_the_first_startup_of_a_new_session(self):
        self.presentation.reserve(TARGET, SESSION_OLD)           # the previous Kodi process crashed mid-operation
        shown, _ = self.run_service(None, ok_answers=(True,), session=SESSION_NEW)
        self.assertEqual(shown, [(STRINGS[33035], STRINGS[33041])])
        self.assertEqual(self.entries(), [])

    def test_service_never_touches_a_reservation_owned_by_the_running_session(self):
        self.presentation.reserve(TARGET, SESSION_OLD)
        shown, _ = self.run_service(None, ok_answers=(True,), session=SESSION_OLD)
        self.assertEqual(shown, [])
        self.assertEqual([e["state"] for e in self.entries()], ["reserved"])

    def test_no_pending_continuation_records_nothing(self):
        shown, _ = self.run_service(FrozenInstallResult("complete"))
        self.assertEqual((shown, self.entries()), ([], []))

    def test_unavailable_store_never_blocks_the_continuation_and_the_outcome_is_shown_unsaved(self):
        self.store.create(transaction())
        blocker = self.root / FILENAME
        for patcher in (patch.object(PresentationStore, "_guard", side_effect=PresentationUnavailable("down")),):
            with patcher:
                shown, _ = self.run_service(FrozenInstallResult("complete"), ok_answers=(True,))
        self.assertEqual(self.frozen.call_count, 1)             # the protected continuation completed regardless
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036] + "\n\n" + STRINGS[UNSAVED_NOTICE_ID])])
        self.assertFalse(blocker.exists())

    def test_full_queue_never_drops_the_continuation_outcome(self):
        for _ in range(MAX_ENTRIES - 1):
            self.presentation.add_result("failed")
        self.store.create(transaction())
        self.presentation.begin_continuation()                  # takes the last slot...
        self.presentation.settle("complete")                    # ...which then holds the outcome
        self.store.transaction_path.unlink()
        self.store.create(transaction())
        shown, _ = self.run_service(FrozenInstallResult("complete"), ok_answers=(True,) * 40)
        self.assertEqual(self.frozen.call_count, 1)
        self.assertIn((STRINGS[33030], STRINGS[33036] + "\n\n" + STRINGS[UNSAVED_NOTICE_ID]), shown)


class FurtherRestartPrompt(ServiceBase):
    def run_with_restart(self, code, new_transaction, *, choose="cancel", visible=("Linux",)):
        if self.store.transaction_path.exists():
            self.store.transaction_path.unlink()
        self.store.create(transaction())
        pages = []
        builtins = Mock()
        def frozen_effect():
            if new_transaction != transaction():
                self.store.transaction_path.unlink()
                self.store.create(new_transaction)
        def show(_self, page):
            pages.append((page.title, page.body, page.actions[1][1], page.actions[0][1]))
            return choose
        visible_fn, info = platform(*visible)
        modules, shown, _ = kodi_stubs()
        modules["xbmc"].executebuiltin = builtins
        modules["xbmc"].restart = Mock()
        modules["xbmc"].getCondVisibility = visible_fn
        modules["xbmc"].getInfoLabel = info
        def run(**kwargs):
            frozen_effect()
            return FrozenInstallResult("awaiting_restart", transaction=new_transaction, code=code)
        with patch.dict(sys.modules, modules), patch.object(CreateDialogs, "_show", show), \
             patch("resources.lib.frozen_install.run_frozen_install_startup", side_effect=run):
            runpy.run_path(str(SERVICE))
        return shown, pages, builtins

    def newer(self, count=1):
        return transaction(lifecycle_restart_count=count, originating_kodi_session_id=SESSION_B)

    def test_new_restart_boundary_presents_the_actionable_dialog_without_acting(self):
        shown, pages, builtins = self.run_with_restart("CONFIGURATION_RESTART", self.newer(), choose="cancel")
        self.assertEqual(len(pages), 1)
        self.assertEqual((pages[0][0], pages[0][1]), (STRINGS[33020], STRINGS[33029]))
        builtins.assert_not_called()
        self.assertEqual(self.entries(), [])

    def test_explicit_restart_now_requests_the_command_exactly_once_never_looping(self):
        _, pages, builtins = self.run_with_restart("CONFIGURATION_RESTART", self.newer(), choose="restart")
        builtins.assert_called_once_with("RestartApp")
        self.assertEqual(len(pages), 1)

    def test_waiting_results_without_a_new_boundary_are_not_prompted(self):
        for code in ("BM020_RESUME_PENDING", "SAME_SESSION", "FROZEN_STARTUP_WAITING"):
            with self.subTest(code=code):
                _, pages, builtins = self.run_with_restart(code, transaction())
                self.assertEqual(pages, [])
                builtins.assert_not_called()

    def test_exit_only_platform_uses_exit_wording(self):
        _, pages, builtins = self.run_with_restart("CONFIGURATION_RESTART", self.newer(2), choose="restart", visible=("OSX",))
        self.assertEqual(pages[0][3], STRINGS[33025])
        builtins.assert_called_once_with("Quit")

    def test_unacknowledged_result_is_shown_before_the_restart_prompt(self):
        self.presentation.add_result("failed")
        shown, pages, _ = self.run_with_restart("CONFIGURATION_RESTART", self.newer(), choose="cancel")
        self.assertEqual(shown, [(STRINGS[33033], STRINGS[33039])])
        self.assertEqual(len(pages), 1)

    def test_baseline_helper_rejects_missing_inputs(self):
        self.assertFalse(further_restart_required(None, SimpleNamespace(outcome="awaiting_restart", transaction=transaction())))
        self.assertFalse(further_restart_required(object(), SimpleNamespace(outcome="complete", transaction=None)))


class StoreSerialization(TempCase):
    """Codex 2A/2B: read-modify-write races across independent contexts."""

    def hook_write(self, store, entered, release):
        real = store._write
        def write(entries):
            entered.set()
            release.wait(5)
            real(entries)
        store._write = write

    def run_race(self, first, second):
        """``first`` is paused inside its write while ``second`` starts; returns after both finish."""
        entered, release = threading.Event(), threading.Event()
        s1, s2 = PresentationStore(self.root), PresentationStore(self.root)
        self.hook_write(s1, entered, release)
        outcome = {}
        t1 = threading.Thread(target=lambda: outcome.setdefault("one", first(s1)))
        t1.start()
        self.assertTrue(entered.wait(5))
        t2 = threading.Thread(target=lambda: outcome.setdefault("two", second(s2)))
        t2.start()
        time.sleep(0.2)
        self.assertTrue(t2.is_alive())                         # blocked on the lock, not racing past it
        release.set()
        t1.join(5)
        t2.join(5)
        return outcome

    def test_codex_2a_acknowledgement_racing_with_a_foreground_append_loses_nothing(self):
        first = PresentationStore(self.root).add_result("failed")
        self.run_race(lambda s: s.acknowledge(first), lambda s: s.add_result("complete"))
        self.assertEqual([e.outcome for e in PresentationStore(self.root).read()], ["complete"])

    def test_codex_2b_append_racing_with_an_acknowledgement_never_resurrects_it(self):
        first = PresentationStore(self.root).add_result("failed")
        self.run_race(lambda s: s.add_result("complete"), lambda s: s.acknowledge(first))
        self.assertEqual([e.outcome for e in PresentationStore(self.root).read()], ["complete"])

    def test_every_mutation_is_serialized_reservation_settle_release_and_transition(self):
        store = PresentationStore(self.root)
        token = store.reserve(TARGET, SESSION_OLD)
        self.run_race(lambda s: s.settle_reservation(token, "complete"), lambda s: s.add_result("failed"))
        self.assertEqual([e.outcome for e in PresentationStore(self.root).read()], ["complete", "failed"])

    def test_independent_interpreters_append_without_loss_or_duplication(self):
        code = ("import sys; sys.path.insert(0, %r); from resources.lib.completion_presentation import PresentationStore;"
                "s = PresentationStore(sys.argv[1]);\nfor _ in range(3): s.add_result('failed')"
                % str(Path(__file__).resolve().parents[1]))
        procs = [subprocess.Popen([sys.executable, "-c", code, str(self.root)]) for _ in range(4)]
        self.assertEqual([p.wait(60) for p in procs], [0, 0, 0, 0])
        ids = [e.record_id for e in PresentationStore(self.root).read()]
        self.assertEqual((len(ids), len(set(ids))), (12, 12))

    def test_wrong_stale_and_non_pending_acknowledgements_change_nothing(self):
        store = PresentationStore(self.root)
        reserved = store.reserve(TARGET, SESSION_OLD)
        store.begin_continuation()
        pending = store.add_result("failed")
        marker = next(e.record_id for e in store.read() if e.state == "continuation")
        for wrong in ("0" * 32, reserved, marker, "", "x"):
            self.assertFalse(store.acknowledge(wrong))
        self.assertEqual(len(store.read()), 3)
        self.assertTrue(store.acknowledge(pending))
        self.assertFalse(store.acknowledge(pending))             # stale (already acknowledged)
        self.assertEqual(len(store.read()), 2)

    def test_contention_and_unavailable_storage_fail_closed(self):
        store = PresentationStore(self.root, )
        store.add_result("failed")
        from resources.lib.transaction import TransactionLock
        holder = TransactionLock(str(self.root / "completion_presentation.lock"))
        holder.acquire()
        try:
            with patch("resources.lib.completion_presentation._LOCK_ATTEMPTS", 2), \
                 patch("resources.lib.completion_presentation._LOCK_PAUSE", 0):
                with self.assertRaises(PresentationUnavailable):
                    store.add_result("complete")
                self.assertIsNone(ResultRecorder(store, session=lambda: SESSION_OLD).reserve(ENTRY, PROFILE))
        finally:
            holder.release()
        self.assertEqual(len(store.read()), 1)
        blocked = PresentationStore(self.root / FILENAME / "nope")           # parent is a file
        with self.assertRaises(PresentationUnavailable):
            blocked.add_result("complete")
        self.assertIsNone(ResultRecorder(blocked, session=lambda: SESSION_OLD).reserve(ENTRY, PROFILE))

    def test_interrupted_write_leaves_the_previous_state_intact(self):
        store = PresentationStore(self.root)
        store.add_result("failed")
        with patch("os.replace", side_effect=OSError("disk")):
            with self.assertRaises(PresentationUnavailable):
                store.add_result("complete")
        self.assertEqual([e.outcome for e in store.read()], ["failed"])
        self.assertEqual([p.name for p in self.root.glob(".*.tmp")], [])


class PresentationOwnership(TempCase):
    """Codex 3: one ownership mechanism shared by foreground and startup."""

    def setUp(self):
        super().setUp()
        self.store = PresentationStore(self.root)

    def test_claims_are_exclusive_across_contexts_and_released_on_every_exit(self):
        other = PresentationStore(self.root)
        with self.store.claim() as first:
            with other.claim() as second:
                self.assertEqual((first, second), (True, False))
        with other.claim() as again:
            self.assertTrue(again)
        with self.assertRaises(RuntimeError):                   # exception / shutdown inside the dialog
            with self.store.claim():
                raise RuntimeError("Kodi exiting")
        with other.claim() as after:
            self.assertTrue(after)

    def test_claims_survive_a_killed_owner_because_the_os_releases_them(self):
        code = ("import sys, time; sys.path.insert(0, %r); from resources.lib.completion_presentation import PresentationStore;"
                "c = PresentationStore(sys.argv[1]).claim(); c.__enter__(); print('held', flush=True); time.sleep(60)"
                % str(Path(__file__).resolve().parents[1]))
        proc = subprocess.Popen([sys.executable, "-c", code, str(self.root)], stdout=subprocess.PIPE)
        self.assertEqual(proc.stdout.readline().strip(), b"held")
        with self.store.claim() as during:
            self.assertFalse(during)
        proc.kill()
        proc.wait()
        proc.stdout.close()
        with self.store.claim() as after:
            self.assertTrue(after)

    def test_codex_3_foreground_never_redisplays_a_result_startup_already_acknowledged(self):
        recorder = ResultRecorder(self.store, session=lambda: SESSION_OLD)
        dialog = Mock()
        dialog.ok.return_value = True
        ui = NativeDialogs(Addon(), dialog, lambda ms: None, result_recorder=recorder)
        ui.reserve_result(ENTRY, PROFILE)
        ui.record_terminal_result("complete")
        shown = []
        present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=lambda h, b: shown.append(h) or True)
        ui.install_message(32809)
        self.assertEqual(shown, [STRINGS[33030]])
        dialog.ok.assert_not_called()                           # re-checked pending after claiming: already gone

    def test_startup_defers_to_a_foreground_presenter_that_owns_the_dialog(self):
        recorder = ResultRecorder(self.store, session=lambda: SESSION_OLD)
        token = recorder.settle(None, "complete")
        seen = {}
        def foreground_show():
            seen["startup"] = present_pending_result(self.store, text=lambda i: STRINGS[i],
                                                     ok_dialog=lambda h, b: self.fail("duplicate dialog"))
            return True
        self.assertEqual(recorder.present(token, foreground_show), "acknowledged")
        self.assertEqual(seen["startup"], "busy")
        self.assertEqual(self.store.read(), [])

    def test_foreground_waits_for_the_owner_then_rechecks_before_showing(self):
        recorder = ResultRecorder(self.store, session=lambda: SESSION_OLD)
        token = recorder.settle(None, "complete")
        with self.store.claim():
            status = recorder.present(token, lambda: self.fail("must not show while another context owns it"),
                                      claim_wait=0.0)
        self.assertEqual(status, "busy")
        self.assertTrue(self.store.is_pending(token))           # remains for the next startup

    def test_record_already_acknowledged_before_presentation_is_skipped(self):
        first = self.store.add_result("failed")
        snapshot = frozenset(e.record_id for e in self.store.pending())
        real_claim = self.store.claim
        from contextlib import contextmanager
        @contextmanager
        def claim_then_ack(wait=0.0):
            with real_claim(wait) as owned:
                PresentationStore(self.root).acknowledge(first)     # another presenter won the race
                yield owned
        self.store.claim = claim_then_ack
        ok = Mock(return_value=True)
        present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok, only=snapshot)
        ok.assert_not_called()

    def test_ownership_is_released_after_dialog_exception_back_and_abort(self):
        self.store.add_result("failed")
        for ok in (Mock(side_effect=RuntimeError("exit")), Mock(return_value=False), Mock(return_value=None)):
            present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok, attempts=1)
            with PresentationStore(self.root).claim() as free:
                self.assertTrue(free)
        self.assertEqual(present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=Mock(),
                                                abort_requested=lambda: True), "deferred")
        self.assertEqual(len(self.store.read()), 1)

    def test_no_store_mutation_lock_is_held_while_the_dialog_waits(self):
        self.store.add_result("failed")
        def dialog(h, b):
            PresentationStore(self.root).add_result("complete")  # a mutation completes during the modal
            return True
        present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=dialog)
        self.assertEqual([e.outcome for e in self.store.read()], ["complete"])

    def test_results_recorded_after_the_startup_snapshot_are_not_presented_by_startup(self):
        self.store.add_result("failed")
        snapshot = frozenset(e.record_id for e in self.store.pending())
        self.store.add_result("complete")
        ok = Mock(return_value=True)
        present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok, only=snapshot)
        ok.assert_called_once_with(STRINGS[33033], STRINGS[33039])
        self.assertEqual([e.outcome for e in self.store.read()], ["complete"])

    def test_only_a_literal_true_acknowledges(self):
        self.store.add_result("complete")
        ok = Mock()
        for answer in (False, 0, "OK", 1, None):
            ok.return_value = answer
            present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok, attempts=1)
        self.assertEqual(len(self.store.read()), 1)
        ok.return_value = True
        self.assertEqual(present_pending_result(self.store, text=lambda i: STRINGS[i], ok_dialog=ok), "acknowledged")
        self.assertEqual(self.store.read(), [])


class DurableHandoff(TempCase):
    """Codex 4: terminal results cannot vanish between completion and presentation."""

    def setUp(self):
        super().setUp()
        self.store = PresentationStore(self.root)
        self.recorder = ResultRecorder(self.store, session=lambda: SESSION_OLD)
        self.proof = lambda op, target: None                      # no evidence bound to any operation

    def dialogs(self, answer=True):
        dialog = Mock()
        dialog.ok.return_value = answer
        return NativeDialogs(Addon(), dialog, lambda ms: None, result_recorder=self.recorder), dialog

    def recover(self, transaction_for=None, session=SESSION_NEW):
        """Startup recovery as a LATER Kodi session; ``transaction_for(op)`` builds the bound transaction."""
        reserved = next((e.record_id for e in self.store.read() if e.state == "reserved"), None)
        txn = transaction_for(operation_id(reserved)) if transaction_for and reserved else None
        self.store.recover_reservations(session, txn, self.proof)
        return [(e.state, e.outcome) for e in self.store.read()]

    def test_reservation_is_durable_before_execution_and_is_not_evidence_of_success(self):
        ui, dialog = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)
        entry = json.loads((self.root / FILENAME).read_text())["entries"][0]
        self.assertEqual((entry["state"], entry["outcome"], entry["target"], entry["session"]),
                         ("reserved", "unconfirmed", TARGET, SESSION_OLD))
        self.assertEqual(self.store.pending(), [])               # never presented as a result
        ui.record_terminal_result("complete")
        ui.install_message(32809)
        self.assertEqual(self.store.read(), [])                  # settled in place, acknowledged by OK
        dialog.ok.assert_called_once_with(STRINGS[32101], STRINGS[32809])

    def test_interruption_before_execution_is_not_confirmed(self):
        ui, _ = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)
        self.assertEqual(self.recover(), [("pending", "unconfirmed")])

    def test_interruption_after_completion_recovers_only_evidence_bound_to_that_operation(self):
        ui, _ = self.dialogs()
        op = ui.reserve_result(ENTRY, PROFILE)
        self.proof = lambda o, target: "complete" if (o == op and target == TARGET) else None
        self.assertEqual(self.recover(), [("pending", "complete")])
        self.store.discard()
        ui.reserve_result(ENTRY, PROFILE)                          # a different operation: other id
        self.proof = lambda o, target: "partial" if (o == op and target == TARGET) else None
        self.assertEqual(self.recover(), [("pending", "unconfirmed")])

    def test_a_changed_applied_build_alone_is_never_proof(self):
        """Codex follow-up 1: a published build that merely differs proves nothing about THIS operation."""
        ui, _ = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)
        library = _fake_library(journal=None, applied=_assoc(ENTRY, PROFILE, "d" * 64))
        with patch("resources.lib.build_library.authoritative_build_library", return_value=library):
            self.assertEqual(self.recover_with(default_completion_evidence), [("pending", "unconfirmed")])

    def recover_with(self, evidence):
        self.proof = evidence
        return self.recover()

    def test_uncertain_outcomes_stay_uncertain_never_invented_success(self):
        cases = {
            "no-evidence": (None, None),
            "interrupted-mid-operation": (lambda op: _txn(op, FrozenInstallPhase.INSTALLING_SOFTWARE), "complete"),
            "someone-elses-transaction": (lambda op: _txn("55555555-5555-4555-8555-555555555555",
                                                          FrozenInstallPhase.NEEDS_ATTENTION), None),
            "raising-evidence": (None, RuntimeError),
        }
        for name, (txn, proof) in cases.items():
            with self.subTest(name):
                self.store.discard()
                self.recorder.reserve(ENTRY, PROFILE)
                if proof is RuntimeError:
                    self.proof = lambda op, target: (_ for _ in ()).throw(RuntimeError("probe"))
                else:
                    self.proof = (lambda op, target, p=proof: p)
                self.assertEqual(self.recover(txn), [("pending", "unconfirmed")])

    def test_transaction_bound_to_the_operation_decides_restart_and_attention(self):
        self.recorder.reserve(ENTRY, PROFILE)
        self.assertEqual(self.recover(lambda op: _txn(op, FrozenInstallPhase.AWAITING_RESTART)), [])
        self.recorder.reserve(ENTRY, PROFILE)
        self.assertEqual(self.recover(lambda op: _txn(op, FrozenInstallPhase.NEEDS_ATTENTION)),
                         [("pending", "needs_attention")])
        self.store.discard()
        self.recorder.reserve(ENTRY, PROFILE)
        self.assertEqual(self.recover(lambda op: _txn(op, FrozenInstallPhase.PUBLICATION_PENDING)),
                         [("reserved", "unconfirmed")])              # publication still resolving: decide later

    def test_default_evidence_requires_an_acknowledged_publication_journal_bound_to_the_operation(self):
        op = "4a4a4a4a-4a4a-4a4a-8a4a-4a4a4a4a4a4a"
        good = _assoc(ENTRY, PROFILE, "d" * 64)
        cases = {
            "complete": (_journal(op, good, "acknowledged"), good, False, False, "complete"),
            "partial": (_journal(op, good, "acknowledged"), good, False, True, "partial"),
            "no-journal": (None, good, False, False, None),
            "other-transaction": (_journal("55555555-5555-4555-8555-555555555555", good, "acknowledged"), good, False, False, None),
            "journal-pending": (_journal(op, good, "pending"), good, False, False, None),
            "unresolved-publication": (_journal(op, good, "acknowledged"), good, True, False, None),
            "applied-differs": (_journal(op, good, "acknowledged"), _assoc(ENTRY, PROFILE, "e" * 64), False, False, None),
            "applied-unreadable": (_journal(op, good, "acknowledged"), None, False, False, None),
            "other-target": (_journal(op, _assoc("f" * 64, PROFILE, "d" * 64), "acknowledged"),
                             _assoc("f" * 64, PROFILE, "d" * 64), False, False, None),
        }
        for name, (journal, applied, unresolved, skipped, expected) in cases.items():
            with self.subTest(name):
                library = _fake_library(journal=journal, applied=applied, unresolved=unresolved, skipped=skipped)
                with patch("resources.lib.build_library.authoritative_build_library", return_value=library):
                    self.assertEqual(default_completion_evidence(op, TARGET), expected)
        with patch("resources.lib.build_library.authoritative_build_library", side_effect=RuntimeError("down")):
            self.assertIsNone(default_completion_evidence(op, TARGET))

    def test_a_reservation_of_the_current_kodi_session_is_never_recovered(self):
        """Codex follow-up 2: a long-running operation keeps its reservation, however long it runs."""
        self.recorder.reserve(ENTRY, PROFILE)
        later = PresentationStore(self.root, clock=lambda: time.time() + 30 * 24 * 3600 - 60)
        later.recover_reservations(SESSION_OLD, None, lambda op, target: "complete")
        self.assertEqual([(e.state, e.outcome) for e in self.store.read()], [("reserved", "unconfirmed")])

    def test_a_rapid_crash_and_relaunch_recovers_on_the_first_subsequent_startup(self):
        ui, _ = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)                          # created a moment ago, by the old process
        self.assertEqual(self.recover(session=SESSION_NEW), [("pending", "unconfirmed")])

    def test_interruption_before_acknowledgement_keeps_the_result_pending(self):
        ui, dialog = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)
        ui.record_terminal_result("failed")
        dialog.ok.side_effect = RuntimeError("Kodi exited")
        with self.assertRaises(RuntimeError):
            ui.install_message(32814)
        self.assertEqual([(e.state, e.outcome) for e in self.store.read()], [("pending", "failed")])
        with self.store.claim() as free:
            self.assertTrue(free)

    def test_a_stale_reservation_never_swallows_an_unrelated_message(self):
        ui, dialog = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)                        # operation interrupted by an exception
        ui.install_message(32808)
        dialog.ok.assert_called_once_with(STRINGS[32101], STRINGS[32808])

    def test_nonterminal_attempt_releases_its_reservation(self):
        ui, _ = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)
        ui.release_result_reservation()
        self.assertEqual(self.store.read(), [])

    def test_queue_capacity_exhaustion_neither_drops_nor_hides_the_new_result(self):
        for _ in range(MAX_ENTRIES):
            self.store.add_result("failed")
        ui, dialog = self.dialogs()
        ui.reserve_result(ENTRY, PROFILE)                        # refused: no slot
        ui.record_terminal_result("complete")
        ui.install_message(32809)
        self.assertEqual(len(self.store.read()), MAX_ENTRIES)    # nothing existing was disturbed
        dialog.ok.assert_called_once_with(STRINGS[32101], STRINGS[32809] + "\n\n" + STRINGS[UNSAVED_NOTICE_ID])

    def test_persistence_failure_proceeds_honestly_and_the_notice_does_not_leak_to_later_messages(self):
        ui, dialog = self.dialogs()
        with patch.object(PresentationStore, "_guard", side_effect=PresentationUnavailable("down")):
            ui.reserve_result(ENTRY, PROFILE)
            ui.record_terminal_result("complete")
        ui.install_message(32809)
        ui.install_message(32808)
        self.assertEqual(dialog.ok.call_args_list[0].args[1], STRINGS[32809] + "\n\n" + STRINGS[UNSAVED_NOTICE_ID])
        self.assertEqual(dialog.ok.call_args_list[1].args[1], STRINGS[32808])

    def test_install_workflow_reserves_before_execution_and_records_the_confirmed_outcome(self):
        from tests.test_install_workflow import WorkflowTests
        case = WorkflowTests("test_empty_library")
        case.setUp()
        order = Mock()
        order.attach_mock(case.ui.reserve_result, "reserve")
        order.attach_mock(case.ui.record_terminal_result, "record")
        order.attach_mock(case.ui.release_result_reservation, "release")
        order.attach_mock(case.ui.install_message, "message")
        case.coordinator.install_target.side_effect = lambda *a, **k: (order.execute(), FrozenInstallResult("complete"))[1]
        case.run_flow()
        self.assertEqual(order.mock_calls, [call.reserve(case.entry.entry_id, "other"), call.execute(),
                                            call.record("complete"), call.message(32809)])
        case.setUp()
        order = Mock()
        order.attach_mock(case.ui.release_result_reservation, "release")
        order.attach_mock(case.ui.record_terminal_result, "record")
        case.coordinator.install_target.return_value = FrozenInstallResult("awaiting_restart")
        case.run_flow()
        self.assertEqual(order.mock_calls, [call.release()])

    def test_the_reserved_operation_id_reaches_the_coordinator_for_install_and_repair(self):
        from resources.lib.frozen_install import _OPERATION_ID
        from tests.test_install_workflow import WorkflowTests
        from tests.test_update_repair_workflow import RepairWorkflowTests
        op = "4a4a4a4a-4a4a-4a4a-8a4a-4a4a4a4a4a4a"
        seen = []
        def capture(*args, **kwargs):
            seen.append(_OPERATION_ID.get())
            return FrozenInstallResult("complete")
        case = WorkflowTests("test_empty_library")
        case.setUp()
        case.ui.reserve_result.return_value = op
        case.coordinator.install_target.side_effect = capture
        case.run_flow()
        repair = RepairWorkflowTests("test_changes_ready_is_reviewed_confirmed_validated_then_executed_exactly")
        repair.setUp()
        repair.ui.reserve_result.return_value = op
        repair.ui.repair_approve.return_value = True
        repair.coordinator.install_target.side_effect = capture
        repair.run_flow()
        self.assertEqual(seen, [op, op])
        self.assertIsNone(_OPERATION_ID.get())                   # the scope never outlives the call
        # a non-id reservation result (persistence unavailable) leaves the coordinator's own ids alone
        case.setUp()
        case.ui.reserve_result.return_value = None
        seen.clear()
        case.coordinator.install_target.side_effect = capture
        case.run_flow()
        self.assertEqual(seen, [None])

    def test_a_presentation_failure_never_repeats_a_completed_operation(self):
        from tests.test_install_workflow import WorkflowTests
        case = WorkflowTests("test_empty_library")
        case.setUp()
        ui, dialog = self.dialogs()
        dialog.ok.side_effect = RuntimeError("dialog failed")
        case.ui.reserve_result.side_effect = ui.reserve_result
        case.ui.record_terminal_result.side_effect = ui.record_terminal_result
        case.ui.install_message.side_effect = ui.install_message
        with self.assertRaises(Exception):
            case.run_flow()
        case.coordinator.install_target.assert_called_once()
        self.assertEqual([(e.state, e.outcome) for e in self.store.read()], [("pending", "complete")])


class RepairNoChanges(TempCase):
    """Codex 4C: an explicit Update/Repair check whose terminal outcome is 'already current'."""

    def flow(self, page_answers):
        from resources.lib.update_repair_workflow import UpdateRepairWorkflow
        from resources.lib.build_library import LibraryEntry, LibrarySource
        from resources.lib.plan import PlanTarget
        from resources.lib.plan_model import PlanState
        from tests import test_update_repair_workflow as t
        applied = LibraryEntry("a" * 64, "demo", "1.0.0", "Friendly Build", ("desk",))
        library = Mock()
        library.associated_plan_target.return_value = PlanTarget(
            "/private/manifest", "desk", "/private/frozen", library_source=LibrarySource("/private/library", applied.entry_id))
        library.get.return_value = applied
        library.list_builds.return_value = (applied,)
        service = Mock()
        service.preview.return_value = t.plan(PlanState.NO_CHANGES)
        factory = Mock()
        workflow = UpdateRepairWorkflow(library, service, Mock(), factory)
        dialog = t.Dialog(page_answers)
        store = PresentationStore(self.root)
        NativeDialogs(t.Addon(), dialog, lambda ms: None, create_dialogs=CreateDialogs(t.Addon(), show=dialog.show_page),
                      repair_provider=lambda: workflow,
                      result_recorder=ResultRecorder(store, session=lambda: SESSION_OLD)).repair()
        return store, dialog, factory

    def test_explicit_ok_acknowledges_the_recorded_no_changes_outcome(self):
        store, dialog, factory = self.flow(["check", "ok", "cancel"])
        self.assertEqual(store.read(), [])
        factory.assert_not_called()                              # never executed anything
        self.assertEqual(dialog.pages[1].actions, (("ok", "OK"),))

    def test_back_leaves_the_no_changes_outcome_pending_for_the_next_startup(self):
        store, _, _ = self.flow(["check", -1, "cancel"])
        self.assertEqual([(e.state, e.outcome) for e in store.read()], [("pending", "no_changes")])

    def test_browsing_without_an_explicit_check_records_nothing(self):
        store, dialog, _ = self.flow(["cancel"])
        self.assertEqual(store.read(), [])


class PresentationUnits(TempCase):
    def setUp(self):
        super().setUp()
        self.store = PresentationStore(self.root)

    def test_mapping_never_turns_intermediate_into_terminal(self):
        for value, expected in (("complete", "complete"), ("superseded", "complete"), ("failed", "failed"),
                                ("needs_attention", "needs_attention"), ("awaiting_restart", None),
                                ("preparation_required", None), ("cancelled", None), ("", None)):
            self.assertEqual(outcome_for_result(SimpleNamespace(outcome=value)), expected)

    def test_texts_exist_distinct_and_record_is_private_and_value_free(self):
        self.assertEqual(len({OUTCOME_TEXT[k] for k in OUTCOME_TEXT}), len(OUTCOME_TEXT))
        for heading, body in OUTCOME_TEXT.values():
            self.assertIn(heading, STRINGS)
            self.assertIn(body, STRINGS)
        self.assertIn(UNSAVED_NOTICE_ID, STRINGS)
        self.store.reserve(TARGET, SESSION_OLD)
        self.assertEqual(oct(self.store.path.stat().st_mode & 0o777), "0o600")
        data = json.loads(self.store.path.read_text())
        self.assertEqual(set(data), {"schema", "entries"})
        self.assertEqual(set(data["entries"][0]), {"id", "state", "outcome", "created", "target", "session"})

    def test_unacknowledged_results_are_never_overwritten_and_overflow_refuses(self):
        first = self.store.add_result("failed")
        self.store.begin_continuation()
        self.store.settle("complete")
        second = self.store.add_result("needs_attention")
        self.assertEqual([(e.outcome, e.state) for e in self.store.read()],
                         [("failed", "pending"), ("complete", "pending"), ("needs_attention", "pending")])
        self.assertTrue(self.store.acknowledge(second))
        self.assertEqual(self.store.read()[0].record_id, first)
        for _ in range(MAX_ENTRIES - 2):
            self.store.add_result("failed")
        with self.assertRaises(PresentationFull):
            self.store.add_result("complete")
        self.assertEqual(len(self.store.read()), MAX_ENTRIES)

    def test_begin_if_continuing_recovers_and_only_marks_a_transaction_awaiting_restart(self):
        tx = FrozenInstallStore(self.root / "tx")
        call_args = dict(evidence=lambda op, target: None, session=lambda: SESSION_NEW)
        self.assertIsNone(begin_if_continuing(self.store, tx, **call_args))
        self.assertEqual(self.store.read(), [])
        tx.create(transaction(FrozenInstallPhase.NEEDS_ATTENTION))
        self.assertIsNone(begin_if_continuing(self.store, tx, **call_args))
        tx.transaction_path.unlink()
        tx.create(transaction())
        tracker = begin_if_continuing(self.store, tx, **call_args)
        self.assertTrue(tracker.recorded)
        self.assertEqual([e.state for e in self.store.read()], ["continuation"])
        with patch.object(PresentationStore, "_guard", side_effect=PresentationUnavailable("down")):
            self.assertFalse(begin_if_continuing(self.store, tx, **call_args).recorded)   # continuation still proceeds

    def test_begin_if_continuing_recovers_a_previous_sessions_reservation_immediately(self):
        tx = FrozenInstallStore(self.root / "tx")
        token = self.store.reserve(TARGET, SESSION_OLD)
        proof = lambda op, target: "complete" if (op == operation_id(token) and target == TARGET) else None
        self.assertIsNone(begin_if_continuing(self.store, tx, proof, lambda: SESSION_OLD))     # same session: untouched
        self.assertEqual([(e.state, e.outcome) for e in self.store.read()], [("reserved", "unconfirmed")])
        self.assertIsNone(begin_if_continuing(self.store, tx, proof, lambda: SESSION_NEW))     # next launch: first startup
        self.assertEqual([(e.state, e.outcome) for e in self.store.read()], [("pending", "complete")])

    def test_a_transaction_carrying_the_reserved_operation_id_is_evidence_at_startup(self):
        tx = FrozenInstallStore(self.root / "tx")
        token = self.store.reserve(TARGET, SESSION_OLD)
        tx.create(transaction(FrozenInstallPhase.NEEDS_ATTENTION, transaction_id=operation_id(token)))
        begin_if_continuing(self.store, tx, lambda op, target: None, lambda: SESSION_NEW)
        self.assertEqual([(e.state, e.outcome) for e in self.store.read()], [("pending", "needs_attention")])


def _txn(transaction_id, phase):
    return transaction(phase, transaction_id=transaction_id)


def _assoc(entry, profile, fingerprint):
    return SimpleNamespace(entry_id=entry, device_profile_id=profile, resolution_fingerprint=fingerprint)


def _journal(transaction_id, candidate, state):
    return SimpleNamespace(transaction_id=transaction_id, candidate=candidate, state=state)


def _fake_library(*, journal, applied, unresolved=False, skipped=False):
    from resources.lib.frozen_resolution import InstallResolution
    library = Mock()
    library.publication_journal.return_value = journal
    library.pending_publication.return_value = object() if unresolved else None
    library.current_applied_association.return_value = applied
    record = SimpleNamespace(resolution=InstallResolution.SKIPPED if skipped else InstallResolution.EXACT)
    library._resolution.return_value = SimpleNamespace(records=(record,))
    return library


class SessionInitialization(TempCase):
    """Codex 1: Kodi session initialization is atomic across independent interpreter contexts."""

    class Window:
        """A shared global window whose first read by thread 'A' can be stalled (Codex's interleaving)."""
        def __init__(self, preset=""):
            self.properties = {"script.build.manager.kodi_session_id": preset} if preset else {}
            self.a_read, self.a_go = threading.Event(), threading.Event()
            self.stall = False

        def getProperty(self, key):
            value = self.properties.get(key, "")
            if self.stall and threading.current_thread().name == "A" and not self.a_read.is_set():
                self.a_read.set()
                self.a_go.wait(5)                        # A has read the property, then stalls
            return value

        def setProperty(self, key, value):
            self.properties[key] = value

    def get(self, window, token, lock_path=None):
        from resources.lib.session import get_current_kodi_session_id
        return get_current_kodi_session_id(window=window, token_factory=lambda: token, lock_path=lock_path)

    def exact_codex_interleaving(self, lock_path):
        window = self.Window()
        window.stall = True
        out = {}
        a = threading.Thread(name="A", target=lambda: out.setdefault("a", self.get(window, SESSION_OLD, lock_path)))
        a.start()
        self.assertTrue(window.a_read.wait(5))            # interpreter A read the (empty) property
        b = threading.Thread(name="B", target=lambda: out.setdefault("b", self.get(window, SESSION_NEW, lock_path)))
        b.start()                                         # interpreter B initializes... or must wait for A
        time.sleep(0.2)
        window.a_go.set()
        a.join(5)
        b.join(5)
        return window, out

    def test_codex_interleaving_both_callers_obtain_one_established_identity(self):
        for lock_path in (None, str(self.root / "kodi_session.lock")):          # seam lock and the cross-context file lock
            with self.subTest(lock="file" if lock_path else "seam"):
                window, out = self.exact_codex_interleaving(lock_path)
                self.assertEqual(out["a"], out["b"])
                self.assertEqual(window.properties["script.build.manager.kodi_session_id"], out["a"])

    def test_the_live_reservation_survives_recovery_after_the_race(self):
        """Through the production initialization and reservation-recovery paths."""
        from resources.lib.session import get_current_kodi_session_id
        window = self.Window()
        window.stall = True
        out = {}
        a = threading.Thread(name="A", target=lambda: out.setdefault("a", self.get(window, SESSION_OLD)))
        a.start()
        window.a_read.wait(5)
        store = PresentationStore(self.root)
        b_session = {}
        def interpreter_b():
            b_session["id"] = self.get(window, SESSION_NEW)
            ResultRecorder(store, session=lambda: b_session["id"]).reserve(ENTRY, PROFILE)   # an ACTIVE completion
        b = threading.Thread(name="B", target=interpreter_b)
        b.start()
        time.sleep(0.2)
        window.a_go.set()
        a.join(5)
        b.join(5)
        startup_session = get_current_kodi_session_id(window=window)           # a startup in the same process
        self.assertEqual(startup_session, b_session["id"])
        store.recover_reservations(startup_session, None, lambda op, target: None)
        self.assertEqual([(e.state, e.outcome) for e in store.read()], [("reserved", "unconfirmed")])
        self.assertEqual(sum(1 for e in store.read() if e.state == "pending"), 0)    # no unconfirmed + complete pair

    def test_independent_interpreters_all_obtain_the_same_identity(self):
        shared = self.root / "window.json"
        shared.write_text("{}")
        code = ("import sys, json, time, uuid; sys.path.insert(0, %r)\n"
                "from resources.lib.session import get_current_kodi_session_id\n"
                "class W:\n"
                "    def getProperty(self, k):\n"
                "        with open(sys.argv[1]) as f: return json.load(f).get(k, '')\n"
                "    def setProperty(self, k, v):\n"
                "        with open(sys.argv[1]) as f: d = json.load(f)\n"
                "        d[k] = v\n"
                "        with open(sys.argv[1], 'w') as f: json.dump(d, f)\n"
                "def factory():\n"
                "    time.sleep(0.1)\n"
                "    return str(uuid.uuid4())\n"
                "print(get_current_kodi_session_id(window=W(), token_factory=factory, lock_path=sys.argv[2]))\n"
                % str(Path(__file__).resolve().parents[1]))
        procs = [subprocess.Popen([sys.executable, "-c", code, str(shared), str(self.root / "kodi_session.lock")],
                                  stdout=subprocess.PIPE) for _ in range(6)]
        ids = {p.communicate(timeout=60)[0].strip() for p in procs}
        self.assertEqual(len(ids), 1)
        self.assertEqual(ids, {json.loads(shared.read_text())["script.build.manager.kodi_session_id"].encode()})

    def test_an_established_identity_is_never_overwritten_and_needs_no_lock(self):
        from resources.lib.transaction import TransactionLock
        window = self.Window(preset=SESSION_OLD)
        lock_path = str(self.root / "kodi_session.lock")
        holder = TransactionLock(lock_path)
        holder.acquire()
        try:
            self.assertEqual(self.get(window, SESSION_NEW, lock_path), SESSION_OLD)
        finally:
            holder.release()
        self.assertEqual(window.properties["script.build.manager.kodi_session_id"], SESSION_OLD)

    def test_a_genuine_process_restart_gets_a_new_identity_and_a_malformed_value_is_replaced(self):
        self.assertNotEqual(self.get(self.Window(), SESSION_OLD), self.get(self.Window(), SESSION_NEW))
        window = self.Window(preset="not-a-uuid")
        self.assertEqual(self.get(window, SESSION_NEW), SESSION_NEW)

    def test_contention_or_lock_failure_never_fabricates_an_identity(self):
        from resources.lib import session as session_module
        from resources.lib.session import SessionIdentityError
        from resources.lib.transaction import TransactionLock
        lock_path = str(self.root / "kodi_session.lock")
        holder = TransactionLock(lock_path)
        holder.acquire()
        window = self.Window()
        try:
            with patch.object(session_module, "_LOCK_ATTEMPTS", 3), patch.object(session_module, "_LOCK_PAUSE", 0):
                with self.assertRaises(SessionIdentityError):
                    self.get(window, SESSION_OLD, lock_path)
        finally:
            holder.release()
        self.assertEqual(window.properties, {})                       # nothing authoritative was invented
        blocked = str(self.root / "kodi_session.lock" / "child.lock")       # the parent is a file: unusable
        with self.assertRaises(SessionIdentityError):
            self.get(self.Window(), SESSION_OLD, blocked)
        modules = {"xbmcgui": SimpleNamespace(Window=lambda _id: self.Window())}        # production path, no profile dir
        with patch.dict(sys.modules, modules), patch.object(session_module, "_default_lock_path", return_value=None):
            with self.assertRaises(SessionIdentityError):
                session_module.get_current_kodi_session_id()

    def test_session_lock_is_a_leaf_that_cannot_deadlock_with_other_locks(self):
        """Holding the presentation, claim and transaction locks never blocks session initialization."""
        store = PresentationStore(self.root)
        frozen = FrozenInstallStore(self.root / "frozen")
        done = {}
        def init():
            done["id"] = self.get(self.Window(), SESSION_NEW, str(self.root / "kodi_session.lock"))
        with store._guard(), store.claim(), frozen.locked():
            worker = threading.Thread(target=init)
            worker.start()
            worker.join(5)
        self.assertEqual(done.get("id"), SESSION_NEW)
        # and nothing is acquired while the session lock is held
        from resources.lib.transaction import TransactionLock
        acquired = []
        real = TransactionLock.acquire
        window = self.Window()
        def factory():
            acquired.append(sorted(Path(p).name for p in self.root.glob("*.lock")))
            return SESSION_OLD
        with patch.object(TransactionLock, "acquire", autospec=True,
                          side_effect=lambda lock: (acquired.append(Path(lock.path).name), real(lock))[1]):
            from resources.lib.session import get_current_kodi_session_id
            get_current_kodi_session_id(window=window, token_factory=factory, lock_path=str(self.root / "kodi_session.lock"))
        self.assertEqual([a for a in acquired if isinstance(a, str)], ["kodi_session.lock"])


class DeferredPublicationRecovery(ServiceBase):
    """Codex 2: a publication-pending reservation resolves in the SAME startup, after backend recovery."""

    OP_TXN = staticmethod(lambda op, phase: transaction(phase, transaction_id=op))

    def run_publication_startup(self, *, session=SESSION_NEW, journal=True, unresolved=False,
                                recovery="completes", ok_answers=(True,), skip_second_recovery=False):
        token = self.presentation.reserve(TARGET, SESSION_OLD)
        op = operation_id(token)
        self.store.create(self.OP_TXN(op, FrozenInstallPhase.PUBLICATION_PENDING))
        candidate = _assoc(ENTRY, PROFILE, "d" * 64)
        library = _fake_library(journal=_journal(op, candidate, "acknowledged") if journal else None,
                                applied=candidate, unresolved=unresolved)
        order = []
        def backend_recovery(**kwargs):
            order.append("backend-publication-recovery")
            if recovery == "completes":
                self.store.transaction_path.unlink()               # publication recovery finished and cleared it
                return FrozenInstallResult("complete")
            return FrozenInstallResult("needs_attention", code="APPLIED_PUBLICATION_PENDING")
        real_recover = PresentationStore.recover_reservations
        def spy(store_self, *args, **kwargs):
            order.append("reservation-recovery")
            return real_recover(store_self, *args, **kwargs)
        patches = [patch("resources.lib.build_library.authoritative_build_library", return_value=library),
                   patch.object(PresentationStore, "recover_reservations", spy)]
        if skip_second_recovery:                                    # the service dies right after backend recovery
            patches.append(patch("resources.lib.completion_presentation.recover_deferred_reservations"))
        self.library = library
        modules, shown, _ = kodi_stubs(session=session, ok_answers=ok_answers)
        self.frozen = Mock(side_effect=backend_recovery)
        from contextlib import ExitStack
        with ExitStack() as stack:
            for item in [patch.dict(sys.modules, modules),
                         patch("resources.lib.frozen_install.run_frozen_install_startup", self.frozen)] + patches:
                stack.enter_context(item)
            runpy.run_path(str(SERVICE))
        return shown, order

    def test_exact_pre_hook_publication_recovery_settlement_sequence_presents_in_the_same_startup(self):
        shown, order = self.run_publication_startup()
        self.assertEqual(order, ["reservation-recovery", "backend-publication-recovery", "reservation-recovery"])
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036])])      # a verified terminal result, this startup
        self.assertEqual(self.entries(), [])                               # acknowledged: consumed
        self.assertEqual(self.frozen.call_count, 1)                        # no duplicate operation execution

    def test_a_still_unresolved_publication_remains_deferred(self):
        shown, _ = self.run_publication_startup(recovery="unresolved")
        self.assertEqual(shown, [])
        self.assertEqual([(e["state"], e["outcome"]) for e in self.entries()], [("reserved", "unconfirmed")])

    def test_uncertain_outcomes_never_become_fabricated_success(self):
        for name, kwargs in (("no-journal", dict(journal=False)), ("unresolved-publication", dict(unresolved=True))):
            with self.subTest(name):
                self.store.transaction_path.unlink() if self.store.transaction_path.exists() else None
                self.presentation.discard()
                shown, _ = self.run_publication_startup(**kwargs)
                self.assertEqual(shown, [(STRINGS[33035], STRINGS[33041])])
                self.assertNotIn(STRINGS[33036], json.dumps(shown))

    def test_same_session_reservations_are_untouched(self):
        shown, _ = self.run_publication_startup(session=SESSION_OLD)
        self.assertEqual(shown, [])
        self.assertEqual([e["state"] for e in self.entries()], ["reserved"])

    def test_interruption_before_the_second_recovery_is_resolved_by_the_next_startup(self):
        shown, _ = self.run_publication_startup(skip_second_recovery=True)
        self.assertEqual((shown, [e["state"] for e in self.entries()]), ([], ["reserved"]))
        modules, shown, _ = kodi_stubs(session="cccccccc-cccc-4ccc-8ccc-cccccccccccc", ok_answers=(True,))
        with patch.dict(sys.modules, modules), \
             patch("resources.lib.build_library.authoritative_build_library", return_value=self.library), \
             patch("resources.lib.frozen_install.run_frozen_install_startup", return_value=None):
            runpy.run_path(str(SERVICE))
        self.assertEqual(shown, [(STRINGS[33030], STRINGS[33036])])          # the verified outcome, never lost
        self.assertEqual(self.entries(), [])

    def test_no_duplicate_result_on_the_following_startup(self):
        self.run_publication_startup()
        modules, shown, _ = kodi_stubs(session=SESSION_NEW)
        with patch.dict(sys.modules, modules), patch("resources.lib.frozen_install.run_frozen_install_startup",
                                                     return_value=None):
            runpy.run_path(str(SERVICE))
        self.assertEqual((shown, self.entries()), ([], []))

    def test_recovery_hook_never_raises_and_touches_nothing_without_reservations(self):
        from resources.lib.completion_presentation import recover_deferred_reservations
        recover_deferred_reservations(self.presentation, FrozenInstallStore(self.root / "tx"), lambda *a: None, lambda: SESSION_NEW)
        self.assertEqual(self.presentation.read(), [])
        self.presentation.reserve(TARGET, SESSION_OLD)
        with patch.object(PresentationStore, "_guard", side_effect=PresentationUnavailable("down")):
            recover_deferred_reservations(self.presentation, FrozenInstallStore(self.root / "tx"), lambda *a: None, lambda: SESSION_NEW)
        self.assertEqual([e.state for e in self.presentation.read()], ["reserved"])


class CompositionRoots(unittest.TestCase):
    def test_foreground_and_service_inject_the_reviewed_services(self):
        root = Path(__file__).resolve().parents[1]
        default = (root / "default.py").read_text()
        service = (root / "service.py").read_text()
        for needle in ("restart_service=RestartService()", "result_recorder=ResultRecorder()"):
            self.assertIn(needle, default)
        self.assertIn("restart_service=RestartService()", service)
        self.assertNotIn("System.HasModalDialog", service)

    def test_presentation_layer_imports_no_engine_module(self):
        import ast
        source = (Path(__file__).resolve().parents[1] / "resources/lib/ui/native_dialogs.py").read_text()
        modules = {n.module for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)}
        self.assertFalse({m for m in modules if m.startswith(("resources.lib.restart_action",
                         "resources.lib.completion_presentation", "resources.lib.frozen_install"))})


if __name__ == "__main__":
    unittest.main()
