"""D-054 finding 5: a user can recover a failed replacement from Build Status, safely and without editing files.

Three layers: the coordinator's offer and guarded recovery (in-memory Kodi), the thin service the dialogs call, and the
Build Status dialog flow itself (review, separate final confirmation, result), with every restriction on abandoning
held, publication-pending and skin-approval operations preserved.
"""
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from resources.lib import frozen_install
from resources.lib.addon_replacement import ReplacementJournal, ReplacementRecord, ReplacementState
from resources.lib.frozen_install import (
    FrozenInstallPhase, FrozenInstalledAddon, ReplacementRecoveryItem, ReplacementRecoveryOffer,
)
from resources.lib.replacement_recovery import ReplacementRecovery
from resources.lib.ui import recovery_view
from resources.lib.ui.create_dialogs import CreateDialogs
from resources.lib.ui.native_dialogs import NativeDialogs
from resources.lib.ui.recovery_view import RecoveryOutcome
from resources.lib.update_guard import AddonUpdatePolicy
from tests.test_frozen_replacement import APP, DEP, OLD_BYTES, OTHER, Base
from tests.test_status_ui import STRINGS, status as status_fixture

HELD = "plugin.video.bm054.held"


class RecoveryBase(Base):
    def failed_with_incomplete_rollback(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.fail_swap[APP] = RuntimeError("disk full")
        self.backend.fail_restore[DEP] = RuntimeError("cannot restore")
        result = self.install()
        self.assertEqual(result.code, "REPLACEMENT_ROLLBACK_INCOMPLETE")
        self.backend.fail_restore.clear()

    def failed_and_rolled_back(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.fail_swap[APP] = RuntimeError("disk full")
        result = self.install()
        self.assertEqual(result.code, "REPLACEMENT_FAILED_ROLLED_BACK")

    def failed_later(self):
        self.install_old(dep="0.5.0", app="2.0.0")

        def failing(request, **kwargs):
            raise RuntimeError("configuration failed")

        coordinator = self.coordinator()
        coordinator.configuration_runner = failing
        self.assertEqual(self.install(coordinator).outcome, "needs_attention")

    def assertNothingRecovered(self):
        self.assertIsNotNone(self.store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)


class OfferTests(RecoveryBase):
    def test_nothing_is_offered_without_a_transaction(self):
        self.assertIsNone(self.coordinator().replacement_recovery_offer())

    def test_a_rolled_back_failure_is_offered_with_nothing_left_to_put_back(self):
        self.failed_and_rolled_back()
        offer = self.coordinator().replacement_recovery_offer()
        self.assertEqual((offer.status_code, offer.items), ("REPLACEMENT_FAILED_ROLLED_BACK", ()))

    def test_an_incomplete_rollback_lists_each_add_on_and_whether_it_is_already_back(self):
        self.failed_with_incomplete_rollback()
        offer = self.coordinator().replacement_recovery_offer()
        self.assertEqual({(i.addon_id, i.from_version, i.to_version, i.restored) for i in offer.items},
                         {(DEP, "0.5.0", "1.0.0", False),         # its restore failed: still to be put back
                          (APP, "2.0.0", "1.0.0", True)})         # its swap never happened: already as it was

    def test_a_later_failure_after_the_replacement_is_offered_too(self):
        self.failed_later()
        offer = self.coordinator().replacement_recovery_offer()
        self.assertIsNotNone(offer)
        self.assertEqual({i.addon_id for i in offer.items}, {DEP, APP})

    def test_a_needs_attention_transaction_unrelated_to_replacement_is_not_offered(self):
        self.backend.installed[DEP] = FrozenInstalledAddon(DEP, "1.0.0", True, True)        # a broken add-on
        self.assertEqual(self.install().outcome, "needs_attention")
        self.assertIsNone(self.coordinator().replacement_recovery_offer())

    def test_every_restriction_on_abandoning_is_a_reason_not_to_offer(self):
        self.failed_and_rolled_back()
        transaction = self.store.inspect()
        coordinator = self.coordinator()
        altered = {
            "an unreleased activation hold": replace(transaction, activation_hold_ids=(APP,),
                                                     activation_hold_released=False),
            "durable publication ownership": replace(transaction, phase=FrozenInstallPhase.PUBLICATION_PENDING),
            "a skin approval protocol": SimpleNamespace(**{**transaction.__dict__, "skin_approval": object()}),
            "a transaction still in progress": replace(transaction, phase=FrozenInstallPhase.INSTALLING_SOFTWARE),
        }
        for label, value in altered.items():
            with self.subTest(label), patch.object(coordinator, "_safe_inspect", return_value=value):
                self.assertIsNone(coordinator.replacement_recovery_offer(), label)

    def test_an_unreadable_journal_is_not_offered(self):
        self.failed_with_incomplete_rollback()
        (self.store.root / "frozen_replacement_journal.json").write_bytes(b"not json")
        self.assertIsNone(self.coordinator().replacement_recovery_offer())

    def test_offering_changes_nothing(self):
        self.failed_with_incomplete_rollback()
        before = (self.store.inspect(), self.journal(), dict(self.backend.installed), list(self.policy.calls))
        for _ in range(2):
            self.coordinator().replacement_recovery_offer()
        self.assertEqual(before, (self.store.inspect(), self.journal(), dict(self.backend.installed),
                                  list(self.policy.calls)))


class ReadOnlyOfferTests(RecoveryBase):
    """Build Status shows Recover without ever changing anything: no lock file, no directory, no write."""

    def tree(self, root):
        return sorted((str(p.relative_to(root)), p.stat().st_mtime_ns) for p in root.rglob("*"))

    def test_an_offer_read_from_a_profile_that_has_no_store_creates_nothing(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "never-created"
            self.assertIsNone(frozen_install.read_replacement_recovery_offer(root))
            self.assertFalse(root.exists())

    def test_the_read_only_offer_equals_the_coordinators_and_changes_no_file(self):
        self.failed_with_incomplete_rollback()
        before = self.tree(self.store.root)
        offer = frozen_install.read_replacement_recovery_offer(self.store.root)
        self.assertEqual(offer, self.coordinator().replacement_recovery_offer())
        self.assertEqual(self.tree(self.store.root), before)                    # not even a lock file's timestamp

    def test_an_unreadable_transaction_is_no_offer_and_no_crash(self):
        self.failed_and_rolled_back()
        (self.store.root / "frozen_install_transaction.json").write_bytes(b"{not json")
        self.assertIsNone(frozen_install.read_replacement_recovery_offer(self.store.root))

    def test_the_runtime_service_reads_its_offer_without_building_a_coordinator(self):
        from resources.lib import replacement_recovery as module
        built = []
        service = module.ReplacementRecovery(lambda: built.append(1) or SimpleNamespace(),
                                             offer_reader=lambda: "the offer")
        self.assertEqual(service.offer(), "the offer")
        self.assertEqual(built, [])


class RecoverTests(RecoveryBase):
    def test_recovery_restores_the_versions_the_update_setting_and_clears_the_operation(self):
        self.failed_with_incomplete_rollback()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        result = coordinator.recover_failed_replacement(offer)
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertEqual(self.backend.artifacts[DEP], OLD_BYTES[DEP])
        self.assertTrue(all(self.backend.installed[a].enabled for a in (DEP, APP)))
        self.assertIsNone(self.journal())
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)         # the person's own setting
        self.assertEqual(self.backend.kept, {})

    def test_recovery_after_a_rolled_back_failure_only_releases_the_operation(self):
        self.failed_and_rolled_back()
        coordinator = self.coordinator()
        result = coordinator.recover_failed_replacement(coordinator.replacement_recovery_offer())
        self.assertEqual(result.outcome, "complete")
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_recovery_after_a_later_failure_restores_what_was_replaced_and_leaves_the_rest(self):
        self.failed_later()
        coordinator = self.coordinator()
        result = coordinator.recover_failed_replacement(coordinator.replacement_recovery_offer())
        self.assertEqual(result.outcome, "complete")
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertIn("1.0.0", self.versions("skin.bm054.fixture").values())             # what was installed stays
        self.assertIsNone(self.store.inspect())

    def test_a_journal_that_cannot_be_made_durable_stops_before_any_change_and_is_recoverable(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        real = ReplacementJournal.save
        calls = []

        def save(journal, record):
            calls.append(1)
            if len(calls) == 1:
                raise frozen_install.ReplacementJournalError("the journal directory could not be synchronised")
            return real(journal, record)

        with patch.object(ReplacementJournal, "save", save):
            result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"),
                         (result.code, result.message))
        self.assertEqual(self.backend.replace_calls, [])                         # nothing was exchanged
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        self.assertIsNotNone(offer)                                              # not stranded without a way out
        self.assertEqual(coordinator.recover_failed_replacement(offer).outcome, "complete")
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_a_later_failure_stays_recoverable_after_a_failed_update_setting_restoration(self):
        """The status of a later (non-replacement) failure is not one of the replacement codes; once the journal is
        gone only the persisted recovery marker keeps Recover on offer."""
        self.failed_later()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        self.assertNotIn(offer.status_code, frozen_install.REPLACEMENT_RECOVERY_CODES)
        self.policy.fail_after = len(self.policy.calls)
        first = coordinator.recover_failed_replacement(offer)
        self.assertEqual((first.outcome, first.code), ("needs_attention", "UPDATE_POLICY_RESTORE_FAILED"))
        self.assertIsNone(self.journal())                                    # the evidence that justified it is gone
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        again = self.coordinator().replacement_recovery_offer()
        self.assertIsNotNone(again)                                           # ... and the way out is still there
        self.assertEqual(again.status_code, "REPLACEMENT_RECOVERY_PENDING")
        self.policy.fail_after = None
        done = self.coordinator()
        self.assertEqual(done.recover_failed_replacement(again).outcome, "complete")
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)
        self.assertIsNone(self.store.inspect())

    def test_a_failure_to_clear_the_transaction_leaves_recover_on_offer(self):
        self.failed_later()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        real = self.store.clear_expected
        calls = []

        def clear(**kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk trouble")
            return real(**kwargs)

        with patch.object(self.store, "clear_expected", clear):
            first = coordinator.recover_failed_replacement(offer)
        self.assertEqual((first.outcome, first.code), ("needs_attention", "FROZEN_TRANSACTION_CLEAR_FAILED"))
        again = self.coordinator().replacement_recovery_offer()
        self.assertIsNotNone(again)
        self.assertEqual(self.coordinator().recover_failed_replacement(again).outcome, "complete")

    def test_an_offer_whose_items_changed_since_it_was_shown_is_refused(self):
        self.failed_with_incomplete_rollback()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        shown = ReplacementRecoveryOffer(offer.transaction_id, offer.status_code, offer.items[:1])
        refused = coordinator.recover_failed_replacement(shown)
        self.assertEqual(refused.code, "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
        self.assertNothingRecovered()

    def test_abandon_given_another_transactions_id_does_nothing(self):
        self.failed_and_rolled_back()
        result = self.coordinator().abandon(expected_transaction_id="33333333-3333-4333-8333-333333333333")
        self.assertEqual(result.code, "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
        self.assertNothingRecovered()

    def test_a_failed_update_setting_restoration_keeps_the_operation_open_and_can_be_repeated(self):
        self.failed_with_incomplete_rollback()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        self.policy.fail_after = len(self.policy.calls)                  # the next write to the setting fails
        first = coordinator.recover_failed_replacement(offer)
        self.assertEqual((first.outcome, first.code), ("needs_attention", "UPDATE_POLICY_RESTORE_FAILED"))
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})        # the versions are back
        self.assertIsNotNone(self.store.inspect())                       # never waived: the transaction stays
        self.policy.fail_after = None
        second = self.coordinator()
        again = second.recover_failed_replacement(second.replacement_recovery_offer())
        self.assertEqual(again.outcome, "complete")
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)
        self.assertIsNone(self.store.inspect())

    def test_a_recovery_that_cannot_restore_everything_keeps_the_evidence(self):
        self.failed_with_incomplete_rollback()
        self.backend.fail_restore[DEP] = RuntimeError("still cannot")
        coordinator = self.coordinator()
        result = coordinator.recover_failed_replacement(coordinator.replacement_recovery_offer())
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_ROLLBACK_INCOMPLETE"))
        self.assertIsNotNone(self.journal())
        self.assertIn(self.journal().entry(DEP).token, self.backend.kept)
        self.assertNothingRecovered()

    def test_an_offer_for_another_transaction_or_one_already_finished_does_nothing(self):
        self.failed_and_rolled_back()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        stale = ReplacementRecoveryOffer("33333333-3333-4333-8333-333333333333", offer.status_code, offer.items)
        refused = coordinator.recover_failed_replacement(stale)
        self.assertEqual((refused.outcome, refused.code), ("failed", "REPLACEMENT_RECOVERY_NOT_AVAILABLE"))
        self.assertNothingRecovered()
        self.assertEqual(coordinator.recover_failed_replacement(offer).outcome, "complete")
        again = coordinator.recover_failed_replacement(offer)             # the operation is gone now
        self.assertEqual((again.outcome, again.code), ("failed", "REPLACEMENT_RECOVERY_NOT_AVAILABLE"))
        self.assertEqual(coordinator.recover_failed_replacement(None).code, "REPLACEMENT_RECOVERY_NOT_AVAILABLE")

    def test_holds_that_were_released_no_longer_defer_anything(self):
        """``activation_hold_ids`` stays on the transaction after the release; only the unreleased ones are holds."""
        self.failed_with_incomplete_rollback()
        transaction = self.store.inspect()
        self.store.transition_expected(
            transaction_id=transaction.transaction_id, expected_phase=transaction.phase, new_phase=transaction.phase,
            activation_hold_ids=(APP,), activation_hold_released=True)
        coordinator = self.coordinator()
        result = coordinator.recover_failed_replacement(coordinator.replacement_recovery_offer())
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertTrue(self.backend.installed[APP].enabled)                    # re-enabled: the hold had ended

    def test_a_held_operation_is_never_recovered_even_if_an_offer_exists(self):
        self.failed_and_rolled_back()
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        held = replace(self.store.inspect(), activation_hold_ids=(APP,), activation_hold_released=False)
        with patch.object(coordinator, "_safe_inspect", return_value=held):
            result = coordinator.recover_failed_replacement(offer)
        self.assertEqual(result.code, "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
        self.assertNothingRecovered()

    def test_recovery_that_would_cross_an_activation_hold_defers_and_finishes_once_it_ends(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.imports = {APP: ((OTHER, False),), OTHER: ((HELD, False),), HELD: ()}
        self.backend.installed[OTHER] = FrozenInstalledAddon(OTHER, "1.0.0", False)
        self.backend.installed[HELD] = FrozenInstalledAddon(HELD, "1.0.0", False)
        self.backend.fail_swap[APP] = RuntimeError("disk full")
        with patch.object(frozen_install, "active_activation_hold_ids", return_value=frozenset({HELD})):
            result = self.install()
            self.assertEqual(result.code, "REPLACEMENT_ACTIVATION_DEFERRED")
            self.assertFalse(self.backend.installed[APP].enabled)                    # not forced across the hold
            self.assertFalse(self.backend.installed[HELD].enabled)
            coordinator = self.coordinator()
            offer = coordinator.replacement_recovery_offer()
            self.assertIsNotNone(offer)
            deferred = coordinator.recover_failed_replacement(offer)
            self.assertEqual((deferred.outcome, deferred.code), ("needs_attention", "REPLACEMENT_ACTIVATION_DEFERRED"))
            self.assertIsNotNone(self.journal())                                     # the obligation is not dropped
        done = self.coordinator()
        finished = done.recover_failed_replacement(done.replacement_recovery_offer())
        self.assertEqual(finished.outcome, "complete", (finished.code, finished.message))
        self.assertTrue(self.backend.installed[APP].enabled)                         # the final enabled state is kept
        self.assertIsNone(self.journal())
        self.assertIsNone(self.store.inspect())


class VerifiedInstallTests(RecoveryBase):
    def test_a_failure_after_final_validation_never_offers_to_undo_the_verified_build(self):
        """The updater policy is restored last; if that fails the build is still verified and final, so Recover
        (which would roll every replaced add-on back) must not be on offer."""
        self.install_old(dep="0.5.0", app="2.0.0")
        self.policy.fail_after = 1                                           # the restore (second write) fails
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "UPDATE_POLICY_RESTORE_FAILED"),
                         (result.code, result.message))
        self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})
        record = self.journal()
        self.assertTrue(record is None or all(e.state is ReplacementState.COMMITTED for e in record.entries))
        self.assertIsNone(self.coordinator().replacement_recovery_offer())

    def test_abandon_never_undoes_a_committed_build_even_on_demand(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.policy.fail_after = 1
        self.install()
        self.policy.fail_after = None
        before = len(self.backend.restore_calls)
        done = self.coordinator().abandon()
        self.assertEqual(done.outcome, "complete", (done.code, done.message))
        self.assertEqual(len(self.backend.restore_calls), before)
        self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})


    def test_failed_commit_marker_cannot_offer_rollback(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.policy.fail_after = 1
        save = ReplacementJournal.save

        def refuse_commit(journal, record):
            if any(e.state is ReplacementState.COMMITTED for e in record.entries):
                raise OSError("commit marker write failed")
            return save(journal, record)

        with patch.object(ReplacementJournal, "save", refuse_commit):
            self.assertEqual(self.install().outcome, "needs_attention")
        coordinator = self.coordinator()
        self.assertIsNone(coordinator.replacement_recovery_offer())
        self.assertEqual(coordinator.abandon().code, "UPDATE_POLICY_RESTORE_FAILED")
        self.assertEqual(len(self.backend.kept), 2)
        self.assertIsNone(coordinator.replacement_recovery_offer())
        self.policy.fail_after = None
        self.assertEqual(coordinator.abandon().outcome, "complete")
        self.assertEqual(self.backend.restore_calls, [])
        self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})

    def test_finalization_fence_failure_never_makes_validation_rollback_eligible(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        transition = self.store.transition_expected

        def fail_fence(**kwargs):
            if kwargs["new_phase"] is FrozenInstallPhase.FINALIZING:
                raise OSError("cannot write finalization fence")
            return transition(**kwargs)

        with patch.object(self.store, "transition_expected", side_effect=fail_fence):
            self.assertEqual(self.install().code, "REPLACEMENT_FINALIZATION_PENDING")
        transaction = self.store.inspect()
        self.assertIs(transaction.phase, FrozenInstallPhase.VALIDATING)
        self.assertIsNone(self.coordinator().replacement_recovery_offer())
        self.assertEqual(self.coordinator().abandon().code, "REPLACEMENT_FINALIZATION_PENDING")
        self.assertEqual(self.backend.restore_calls, [])
        def startup():
            return frozen_install.run_frozen_install_startup(
                bm020_status=None, store=self.store, artifact_store=self.artifacts,
                policy_backend=self.policy, installer=self.backend, manifest_loader=lambda _: self.manifest,
                session_id_provider=lambda: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")

        live = self.backend.installed[APP]
        self.backend.installed[APP] = replace(live, enabled=False)
        enable_calls = list(self.backend.enable_calls)
        self.assertEqual(startup().code, "FINAL_STATE_VALIDATION_FAILED")
        self.assertEqual(self.store.inspect(), transaction)
        self.assertEqual(self.backend.enable_calls, enable_calls)
        self.assertIsNone(self.coordinator().replacement_recovery_offer())
        self.backend.installed[APP] = live

        result = startup()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertCommitted()

    def test_visible_commit_marker_needs_a_barrier_before_cleanup(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        journal = ReplacementJournal(self.store.root)
        sync = ReplacementJournal._sync

        def block_committed(marker):
            record = marker.load()
            if record is not None and all(e.state is ReplacementState.COMMITTED for e in record.entries):
                raise frozen_install.ReplacementJournalError("directory sync failed")
            sync(marker)

        with patch.object(ReplacementJournal, "_sync", block_committed):
            self.assertEqual(self.install().code, "REPLACEMENT_FINALIZATION_PENDING")
            self.assertTrue(all(e.state is ReplacementState.COMMITTED for e in journal.load().entries))
            self.assertEqual(len(self.backend.kept), 2)
            self.assertEqual(self.coordinator().abandon().code, "REPLACEMENT_FINALIZATION_PENDING")
            self.assertEqual(len(self.backend.kept), 2)
            self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)
        result = self.coordinator().retry_replacement_finalization(self.store.inspect())
        self.assertEqual(result.outcome, "complete")
        self.assertCommitted()

    def test_missing_journal_before_cleanup_refuses_to_finalize(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.policy.fail_after = 1
        self.assertEqual(self.install().code, "UPDATE_POLICY_RESTORE_FAILED")
        ReplacementJournal(self.store.root).clear()
        self.policy.fail_after = None
        coordinator = self.coordinator()
        self.assertEqual(coordinator.abandon().code, "REPLACEMENT_FINALIZATION_PENDING")
        self.assertIs(self.store.inspect().phase, FrozenInstallPhase.FINALIZING)
        self.assertEqual(len(self.backend.kept), 2)
        self.assertEqual(self.backend.restore_calls, [])


    def test_held_replacement_failure_can_retry_restoration_without_abandon(self):
        self.failed_with_incomplete_rollback()
        tx = self.store.inspect()
        self.store.transition_expected(
            transaction_id=tx.transaction_id, expected_phase=tx.phase, new_phase=tx.phase,
            lifecycle_stage=frozen_install.FrozenLifecycleStage.INSTALLING_SOFTWARE,
            status_code=tx.status_code, activation_hold_ids=(APP,), activation_hold_released=False)
        self.backend.installed[APP] = replace(self.backend.installed[APP], enabled=False)
        coordinator = self.coordinator()
        offer = coordinator.replacement_recovery_offer()
        self.assertIsNotNone(offer)
        self.assertTrue(offer.held)
        self.policy.policy = AddonUpdatePolicy.NOTIFY_ONLY
        calls = list(self.backend.restore_calls)
        self.assertEqual(coordinator.recover_failed_replacement(offer).code, "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
        self.assertEqual(self.backend.restore_calls, calls)
        self.policy.policy = AddonUpdatePolicy.NEVER_CHECK
        stale = replace(offer, held_ids=(DEP,))
        self.assertEqual(coordinator.recover_failed_replacement(stale).code, "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
        self.assertEqual(self.backend.restore_calls, calls)
        result = coordinator.recover_failed_replacement(offer)
        self.assertEqual(result.code, "REPLACEMENT_HELD_RESTORED")
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertFalse(self.store.inspect().activation_hold_released)
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)
        self.assertIsNotNone(self.journal())
        self.assertEqual(coordinator.abandon().code, "HELD_LIFECYCLE_CANNOT_BE_ABANDONED")


    def test_held_recovery_retries_exact_install_and_finishes_after_restart(self):
        from resources.lib.private_overlay import PrivateOverlayMetadata
        from resources.lib.startup import StartupClassification, StartupStatus
        from tests.test_frozen_replacement import SESSION_A, SESSION_B

        self.install_old(dep="0.5.0")
        self.backend.fail_swap[DEP] = RuntimeError("swap failed")
        self.backend.fail_restore[DEP] = RuntimeError("restore failed")
        profile = SimpleNamespace(config=SimpleNamespace(
            structured_private_resources=(SimpleNamespace(owner_addon_id=APP, configure_before_activation=True),),
            private_settings=(),
        ))
        overlay = PrivateOverlayMetadata("held-overlay", "sha256:" + "8" * 64, False, True)
        sessions = [SESSION_A]
        terminal_session = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        configured = []

        def configure(request):
            self.assertEqual(sessions[0], terminal_session)
            self.assertFalse(self.backend.installed[APP].enabled)
            self.assertFalse(self.store.inspect().activation_hold_released)
            self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)
            configured.append(request)
            private = SimpleNamespace(succeeded=True, resource_results=(SimpleNamespace(succeeded=True),))
            action = SimpleNamespace(owner_result=SimpleNamespace(private_result=private))
            return SimpleNamespace(outcome="complete", reconcile_result=SimpleNamespace(
                success=True, private_overlay=overlay, action_results=(action,)))

        coordinator = self.coordinator()
        coordinator.session_id_provider = lambda: sessions[0]
        coordinator.configuration_runner = configure
        with (
            patch.object(frozen_install.FrozenInstallCoordinator, "_configuration_profile", return_value=profile),
            patch.object(frozen_install.FrozenInstallCoordinator, "_check_private_ownership_compatibility"),
            patch.object(frozen_install.FrozenInstallCoordinator, "_private_overlay_metadata",
                         return_value=(overlay.overlay_id, overlay.fingerprint, overlay.required)),
        ):
            initial = coordinator.install(self.manifest, manifest_path="/fixture.json",
                configuration_manifest_path="/configuration.json", device_profile_id="test")
            self.assertEqual(initial.code, "REPLACEMENT_ROLLBACK_INCOMPLETE", initial)
            restore = coordinator.replacement_recovery_offer()
            self.backend.fail_restore.clear()
            self.assertEqual(coordinator.recover_failed_replacement(restore).code, "REPLACEMENT_HELD_RESTORED")
            continuation = coordinator.replacement_recovery_offer()
            self.assertIsNotNone(continuation)
            self.assertTrue(continuation.continue_install)
            self.assertEqual(coordinator.recover_failed_replacement(restore).code,
                             "REPLACEMENT_RECOVERY_NOT_AVAILABLE")

            # Drift in the restored version must leave the same reviewed offer in place.
            old = self.backend.installed[DEP]
            self.backend.installed[DEP] = replace(old, version="0.6.0")
            self.assertEqual(coordinator.recover_failed_replacement(continuation).code,
                             "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
            self.assertEqual(coordinator.replacement_recovery_offer(), continuation)
            self.backend.installed[DEP] = old
            self.backend.installed[APP] = FrozenInstalledAddon(APP, "1.0.0", True)
            self.assertEqual(coordinator.recover_failed_replacement(continuation).code,
                             "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
            del self.backend.installed[APP]
            with patch.object(self.backend, "discard_previous", side_effect=OSError("cleanup sync failed")):
                self.assertEqual(coordinator.recover_failed_replacement(continuation).code,
                                 "REPLACEMENT_RECOVERY_NOT_AVAILABLE")
            self.assertEqual(coordinator.replacement_recovery_offer(), continuation)

            # A crash after the retry claim still has the old rolled-back
            # journal, so startup can reconstruct a fresh recovery offer.
            with patch.object(coordinator, "_replace_installed_versions", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    coordinator.recover_failed_replacement(continuation)
            self.assertTrue(all(entry.state is ReplacementState.ROLLED_BACK for entry in self.journal().entries))
            self.assertEqual(coordinator.abandon().code, "HELD_LIFECYCLE_CANNOT_BE_ABANDONED")
            sessions[0] = SESSION_B
            recovered = coordinator.recover_interrupted_replacements()
            self.assertEqual(recovered.code, "REPLACEMENT_RECOVERED_AFTER_INTERRUPTION")
            restore = coordinator.replacement_recovery_offer()
            self.assertFalse(restore.continue_install)
            self.assertEqual(coordinator.recover_failed_replacement(restore).code, "REPLACEMENT_HELD_RESTORED")
            continuation = coordinator.replacement_recovery_offer()

            self.backend.fail_swap.clear()
            staged = coordinator.recover_failed_replacement(continuation)
            self.assertEqual(staged.outcome, "awaiting_restart", staged)
            self.assertEqual(staged.transaction.transaction_id, initial.transaction.transaction_id)
            self.assertFalse(staged.transaction.activation_hold_released)
            self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)
            self.assertEqual(coordinator.resume_after_restart().code, "SAME_SESSION")
            self.assertEqual(configured, [])

            sessions[0] = terminal_session

            def startup():
                return frozen_install.run_frozen_install_startup(
                    bm020_status=StartupStatus(StartupClassification.NO_TRANSACTION),
                    store=self.store, artifact_store=self.artifacts, policy_backend=self.policy,
                    installer=self.backend, registry_backend=coordinator.registry_backend,
                    manifest_loader=lambda _: self.manifest, session_id_provider=lambda: sessions[0],
                    configuration_runner=configure)

            self.policy.fail_after = len(self.policy.calls)
            with patch.object(frozen_install, "default_frozen_install_root", return_value=self.store.root):
                self.assertEqual(startup().code, "UPDATE_POLICY_RESTORE_FAILED")
                self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.FINALIZING)
                self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)
                self.assertIsNotNone(self.journal())
                self.policy.fail_after = None
                finished = startup()
            self.assertEqual(finished.outcome, "complete", finished)
        self.assertEqual(len(configured), 1)
        self.assertTrue(self.backend.installed[APP].enabled)
        self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})
        self.assertCommitted()
        self.assertIsNone(coordinator.replacement_recovery_offer())

    def test_finalization_fence_requires_a_fresh_barrier_on_retry(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        store_type = frozen_install.FrozenInstallStore
        with patch.object(store_type, "_fsync_directory_strict", side_effect=OSError("sync unavailable")):
            self.assertEqual(self.install().code, "REPLACEMENT_FINALIZATION_PENDING")
            transaction = self.store.inspect()
            self.assertIs(transaction.phase, FrozenInstallPhase.FINALIZING)
            self.assertTrue(all(e.state is ReplacementState.VERIFIED for e in self.journal().entries))
            self.assertEqual(self.coordinator().retry_replacement_finalization(transaction).code,
                             "REPLACEMENT_FINALIZATION_PENDING")
            self.assertEqual(len(self.backend.kept), 2)
        self.assertEqual(self.coordinator().retry_replacement_finalization(transaction).outcome, "complete")
        self.assertCommitted()


class CommitOrderTests(RecoveryBase):
    """Cleanup order: committed journal, then the kept copies, then the journal itself (the index to the evidence)."""

    def record_calls(self):
        events = []
        real_save, real_clear, real_discard = ReplacementJournal.save, ReplacementJournal.clear, self.backend.discard_previous

        def save(journal, record):
            events.append(("save", tuple(sorted(e.state.value for e in record.entries))))
            return real_save(journal, record)

        def clear(journal):
            events.append(("clear",))
            return real_clear(journal)

        def discard(entry, root):
            events.append(("discard", entry.addon_id))
            return real_discard(entry, root)

        patches = (patch.object(ReplacementJournal, "save", save), patch.object(ReplacementJournal, "clear", clear),
                   patch.object(self.backend, "discard_previous", discard))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return events

    def test_the_commit_marks_the_journal_committed_before_anything_is_discarded_and_clears_it_last(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        events = self.record_calls()
        self.assertEqual(self.install().outcome, "complete")
        tail = events[-4:]
        self.assertEqual(tail[0], ("save", ("committed", "committed")))
        self.assertEqual(sorted(e[1] for e in tail[1:3]), [APP, DEP])
        self.assertEqual({e[0] for e in tail[1:3]}, {"discard"})
        self.assertEqual(tail[3], ("clear",))

    def interrupted_commit(self, step):
        """Crash the commit at ``step`` (1: after COMMITTED was saved, 2: after the first discard, 3: before clear)."""
        self.install_old(dep="0.5.0", app="2.0.0")
        counter = {"n": 0}
        real_discard, real_clear = self.backend.discard_previous, ReplacementJournal.clear

        def discard(entry, root):
            counter["n"] += 1
            if (step == 1 and counter["n"] == 1) or (step == 2 and counter["n"] == 2):
                raise KeyboardInterrupt("process died")
            return real_discard(entry, root)

        def clear(journal):
            if step == 3:
                raise KeyboardInterrupt("process died")
            return real_clear(journal)

        with patch.object(self.backend, "discard_previous", discard), patch.object(ReplacementJournal, "clear", clear):
            with self.assertRaises(KeyboardInterrupt):
                self.install()

    def test_no_interruption_of_the_commit_leaves_something_that_can_be_undone(self):
        for step in (1, 2, 3):
            with self.subTest(interrupted_at_step=step):
                self.tearDown()
                self.setUp()
                self.interrupted_commit(step)
                record = self.journal()
                self.assertIsNotNone(record)
                self.assertTrue(all(e.state is ReplacementState.COMMITTED for e in record.entries))
                restores_before = len(self.backend.restore_calls)
                done = self.coordinator(session="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa").abandon()
                self.assertEqual(done.outcome, "complete", (done.code, done.message))
                self.assertEqual(len(self.backend.restore_calls), restores_before)       # nothing was undone
                self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})    # the verified result stays
                self.assertNotIn("restored to their previous versions", done.message)
                self.assertIsNone(self.journal())
                self.assertEqual(self.backend.kept, {})

    def test_cleanup_and_owner_clear_boundaries_recover_without_reapplying(self):
        for boundary in ("resolution", "unlink", "owner_clear"):
            with self.subTest(boundary=boundary):
                self.tearDown()
                self.setUp()
                self.install_old(dep="0.5.0", app="2.0.0")
                original_clear = ReplacementJournal.clear

                def stop_after_unlink(journal):
                    original_clear(journal)
                    raise KeyboardInterrupt

                store = frozen_install.FrozenInstallStore
                scope = {
                    "resolution": patch.object(store, "save_resolution_manifest", side_effect=KeyboardInterrupt),
                    "unlink": patch.object(ReplacementJournal, "clear", stop_after_unlink),
                    "owner_clear": patch.object(store, "clear_expected", side_effect=KeyboardInterrupt),
                }[boundary]
                with scope, self.assertRaises(KeyboardInterrupt):
                    self.install()
                owner = self.store.inspect()
                coordinator = self.coordinator()
                self.assertIsNone(coordinator.replacement_recovery_offer())
                gate = frozen_install.ensure_frozen_install_guard(store=self.store, policy_backend=self.policy)
                self.assertEqual(gate.code, "REPLACEMENT_FINALIZATION_PENDING")
                self.assertEqual(self.store.inspect(), owner)
                self.assertEqual(coordinator.retry_replacement_finalization(owner).outcome, "complete")
                self.assertEqual(self.backend.restore_calls, [])
                self.assertCommitted()


    def test_a_committed_journal_left_behind_is_only_tidied_by_the_next_operation(self):
        self.install_old(dep="0.5.0")
        self.interrupted_commit(3)
        stale = ReplacementRecord("44444444-4444-4444-8444-444444444444", tuple(
            replace(e, state=ReplacementState.COMMITTED) for e in self.journal().entries))
        ReplacementJournal(self.store.root).save(stale)
        self.assertTrue(self.coordinator()._settle_stale_journal(stale))
        self.assertIsNone(self.journal())


class ServiceTests(unittest.TestCase):
    OFFER = ReplacementRecoveryOffer("11111111-1111-4111-8111-111111111111", "REPLACEMENT_FAILED_ROLLED_BACK", ())

    def service(self, **methods):
        coordinator = SimpleNamespace(**methods)
        return ReplacementRecovery(lambda: coordinator)

    def test_outcomes_are_a_closed_set_mapped_from_the_coordinators_result(self):
        cases = {
            ("complete", ""): RecoveryOutcome.RESTORED,
            ("needs_attention", "UPDATE_POLICY_RESTORE_FAILED"): RecoveryOutcome.POLICY_NOT_RESTORED,
            ("needs_attention", "REPLACEMENT_ROLLBACK_INCOMPLETE"): RecoveryOutcome.INCOMPLETE,
            ("needs_attention", "REPLACEMENT_ACTIVATION_DEFERRED"): RecoveryOutcome.DEFERRED,
            ("failed", "REPLACEMENT_RECOVERY_NOT_AVAILABLE"): RecoveryOutcome.NOT_AVAILABLE,
            ("needs_attention", "FROZEN_TRANSACTION_CLEAR_FAILED"): RecoveryOutcome.FAILED,
            ("needs_attention", "SOMETHING_NEW"): RecoveryOutcome.FAILED,
        }
        for (outcome, code), expected in cases.items():
            with self.subTest(code=code or outcome):
                service = self.service(recover_failed_replacement=lambda offer, o=outcome, c=code:
                                       SimpleNamespace(outcome=o, code=c, message="raw text never shown"))
                self.assertIs(service.recover(self.OFFER), expected)

    def test_a_failure_to_even_ask_is_never_an_offer_and_never_a_crash(self):
        def explode(*args):
            raise RuntimeError("Kodi unavailable")

        service = ReplacementRecovery(explode)
        self.assertIsNone(service.offer())
        self.assertIs(service.recover(self.OFFER), RecoveryOutcome.FAILED)

    def test_the_offer_is_the_coordinators_own(self):
        service = self.service(replacement_recovery_offer=lambda: self.OFFER)
        self.assertIs(service.offer(), self.OFFER)


class FakeAddon:
    def getLocalizedString(self, identifier):
        return STRINGS[identifier]


class FakeDialog:
    def __init__(self):
        self.ok_calls = []

    def ok(self, heading, body):
        self.ok_calls.append((heading, body))

    def select(self, *args, **kwargs):
        raise AssertionError("no native selection expected")

    def textviewer(self, *args, **kwargs):
        raise AssertionError("no native viewer expected")


class StatusRecoveryUiTests(unittest.TestCase):
    """The Build Status page, scripted page by page. ``script`` lists the action chosen on each page in turn."""

    OFFER = ReplacementRecoveryOffer("11111111-1111-4111-8111-111111111111", "REPLACEMENT_ROLLBACK_INCOMPLETE", (
        ReplacementRecoveryItem(DEP, "0.5.0", "1.0.0", False),
        ReplacementRecoveryItem(APP, "2.0.0", "1.0.0", True)))

    def run_ui(self, script, offer=OFFER, outcome=RecoveryOutcome.RESTORED, offers_later=None):
        pages, calls = [], []
        choices = iter(script)
        offers = iter(offers_later if offers_later is not None else [])

        def show(page):
            pages.append(page)
            action = next(choices)
            keys = [key for key, _ in page.actions]
            if action in keys:
                assert page.activate(201 + keys.index(action))
                return page.result
            return 'cancel'

        class Service:
            def offer(self_inner):
                return next(offers, offer) if offers_later is not None else offer

            def recover(self_inner, given):
                calls.append(given)
                return outcome

        dialog = FakeDialog()
        ui = NativeDialogs(FakeAddon(), dialog, lambda _ms: None, lambda: status_fixture(),
                           create_dialogs=CreateDialogs(FakeAddon(), show=show), recovery_provider=lambda: Service())
        ui.status()
        return pages, calls, dialog

    def labels(self, page):
        return [label for _key, label in page.actions]

    def test_without_an_offer_build_status_is_exactly_as_before(self):
        pages, calls, _ = self.run_ui(['cancel'], offer=None)
        self.assertEqual([key for key, _ in pages[0].actions], ['check_again', 'cancel'])
        self.assertEqual(pages[0].focus, 201)
        self.assertNotIn(STRINGS[recovery_view.S_STATUS_HINT], pages[0].body)
        self.assertEqual(calls, [])

    def test_with_an_offer_recover_is_a_primary_action_and_focus_stays_on_check_again(self):
        pages, calls, _ = self.run_ui(['cancel'])
        page = pages[0]
        self.assertEqual([key for key, _ in page.actions], ['recover', 'check_again', 'cancel'])
        self.assertEqual(page.focus, 202)                                     # opening the page never lands on Recover
        self.assertIn(STRINGS[recovery_view.S_STATUS_HINT], page.body)
        self.assertEqual(calls, [])

    def test_the_review_says_what_is_restored_what_is_not_and_the_update_setting(self):
        pages, calls, _ = self.run_ui(['recover', 'cancel', 'cancel'])
        review = pages[1]
        self.assertEqual(review.title, STRINGS[recovery_view.S_TITLE])
        self.assertEqual([key for key, _ in review.actions], ['recover', 'cancel'])
        self.assertEqual(review.focus, 202)                                   # Back is focused first
        for needle in (STRINGS[recovery_view.S_INTRO],
                       STRINGS[recovery_view.S_WILL_RESTORE] % (DEP, "0.5.0", "1.0.0"),
                       STRINGS[recovery_view.S_ALREADY_BACK] % (APP, "2.0.0"),
                       STRINGS[recovery_view.S_POLICY_LINE], STRINGS[recovery_view.S_NOT_UNDONE]):
            self.assertIn(needle, review.body)
        self.assertLess(review.body.index(DEP), review.body.index(APP))        # what still has to be put back first
        self.assertEqual(calls, [])

    def test_held_recovery_review_and_confirmation_describe_retained_protections(self):
        offer = replace(self.OFFER, held_ids=(HELD,))
        pages, calls, _ = self.run_ui(['recover', 'recover', 'cancel', 'cancel'], offer=offer)
        self.assertIn(STRINGS[recovery_view.S_HELD_POLICY], pages[1].body)
        self.assertNotIn(STRINGS[recovery_view.S_POLICY_LINE], pages[1].body)
        self.assertEqual(pages[2].body, STRINGS[recovery_view.S_HELD_CONFIRM])
        self.assertEqual(pages[2].focus, 202)
        self.assertEqual(calls, [])

    def test_continue_saved_install_requires_its_own_confirmation(self):
        offer = replace(self.OFFER, held_ids=(HELD,), status_code="REPLACEMENT_HELD_RESTORED",
                        items=tuple(replace(item, restored=True) for item in self.OFFER.items))
        script = ['recover', 'recover', 'cancel', 'cancel']
        pages, calls, _ = self.run_ui(script, offer=offer)
        self.assertIn(STRINGS[recovery_view.S_CONTINUE_HINT], pages[0].body)
        self.assertIn(STRINGS[recovery_view.S_CONTINUE_REVIEW], pages[1].body)
        self.assertEqual(pages[2].body, STRINGS[recovery_view.S_CONTINUE_CONFIRM])
        self.assertEqual(pages[2].focus, 202)
        self.assertEqual(calls, [])
        _, calls, dialog = self.run_ui(['recover', 'recover', 'confirm', 'cancel'], offer=offer,
                                       outcome=RecoveryOutcome.RESTART_REQUIRED)
        self.assertEqual(calls, [offer])
        self.assertIn(STRINGS[recovery_view.RESULT_TEXT[RecoveryOutcome.RESTART_REQUIRED]], dialog.ok_calls[0])

    def test_back_at_the_review_changes_nothing(self):
        for dismissal in ('cancel', -1):
            with self.subTest(dismissal):
                pages, calls, dialog = self.run_ui(['recover', dismissal, 'cancel'])
                self.assertEqual(calls, [])
                self.assertEqual(dialog.ok_calls, [])
                self.assertEqual(len(pages), 3)                               # back on Build Status

    def test_approval_needs_the_separate_final_modal_and_back_there_changes_nothing(self):
        pages, calls, dialog = self.run_ui(['recover', 'recover', 'cancel', 'cancel'])
        confirmation = pages[2]
        self.assertEqual([key for key, _ in confirmation.actions], ['confirm', 'cancel'])
        self.assertEqual(confirmation.focus, 202)                             # Back is focused first
        self.assertEqual(confirmation.title, STRINGS[recovery_view.S_TITLE])
        self.assertEqual(confirmation.body, STRINGS[recovery_view.S_CONFIRM_BODY])
        self.assertEqual((calls, dialog.ok_calls), ([], []))

    def test_dismissing_the_final_modal_any_other_way_changes_nothing(self):
        pages, calls, dialog = self.run_ui(['recover', 'recover', -1, 'cancel'])
        self.assertEqual((calls, dialog.ok_calls), ([], []))

    def test_only_the_final_modals_confirm_runs_the_recovery_once_for_the_offer_shown(self):
        pages, calls, dialog = self.run_ui(['recover', 'recover', 'confirm', 'cancel'])
        self.assertEqual(calls, [self.OFFER])
        self.assertEqual(dialog.ok_calls, [(STRINGS[recovery_view.S_TITLE],
                                            STRINGS[recovery_view.RESULT_TEXT[RecoveryOutcome.RESTORED]])])

    def test_every_outcome_has_a_plain_message_and_the_page_is_rechecked_afterwards(self):
        for outcome in RecoveryOutcome:
            with self.subTest(outcome):
                pages, calls, dialog = self.run_ui(['recover', 'recover', 'confirm', 'cancel'], outcome=outcome,
                                                   offers_later=[self.OFFER, None])
                self.assertEqual(dialog.ok_calls[0][1], STRINGS[recovery_view.RESULT_TEXT[outcome]])
                self.assertEqual(len(pages), 4)                               # status, review, confirm, status again
                self.assertEqual([k for k, _ in pages[3].actions], ['check_again', 'cancel'])   # no offer any more

    def test_a_service_that_misbehaves_is_a_failure_message_not_a_crash(self):
        class Bad:
            def offer(self):
                return StatusRecoveryUiTests.OFFER

            def recover(self, offer):
                raise RuntimeError("secret internal detail /Users/someone")

        choices = iter(['recover', 'recover', 'confirm', 'cancel'])

        def show(page):
            action = next(choices)
            keys = [key for key, _ in page.actions]
            if action in keys:
                page.activate(201 + keys.index(action))
                return page.result
            return 'cancel'

        dialog = FakeDialog()
        NativeDialogs(FakeAddon(), dialog, lambda _ms: None, lambda: status_fixture(),
                      create_dialogs=CreateDialogs(FakeAddon(), show=show), recovery_provider=lambda: Bad()).status()
        self.assertEqual(dialog.ok_calls[0][1], STRINGS[recovery_view.RESULT_TEXT[RecoveryOutcome.FAILED]])
        self.assertNotIn("secret", json.dumps(dialog.ok_calls))

    def test_a_provider_that_cannot_be_built_means_no_offer(self):
        def provider():
            raise RuntimeError("cannot build")

        ui = NativeDialogs(FakeAddon(), FakeDialog(), lambda _ms: None, lambda: status_fixture(),
                           recovery_provider=provider)
        self.assertIsNone(ui.recovery_offer())
        self.assertIsNone(NativeDialogs(FakeAddon(), FakeDialog(), lambda _ms: None).recovery_offer())


class ViewTests(unittest.TestCase):
    def test_every_string_the_view_can_show_exists_and_every_argument_is_constrained(self):
        for string_id in recovery_view.RECOVERY_TEXT_IDS:
            self.assertIn(string_id, STRINGS)
        with self.assertRaises(ValueError):
            recovery_view.Line(99999)
        with self.assertRaises(ValueError):
            recovery_view.Line(recovery_view.S_ALREADY_BACK, ("[B]bold[/B]", "1.0"))
        with self.assertRaises(ValueError):
            recovery_view.Line(recovery_view.S_ALREADY_BACK, ("x" * 65, "1.0"))

    def test_a_long_list_is_capped_with_a_count(self):
        items = tuple(ReplacementRecoveryItem("script.module.m%d" % n, "1.0", "2.0", False) for n in range(20))
        lines = recovery_view.review_lines(ReplacementRecoveryOffer("t", "REPLACEMENT_FAILED_ROLLED_BACK", items))
        self.assertEqual(sum(l.string_id == recovery_view.S_WILL_RESTORE for l in lines), recovery_view.MAX_LISTED)
        self.assertEqual([l.args for l in lines if l.string_id == recovery_view.S_MORE_ITEMS], [(8,)])

    def test_an_add_on_that_cannot_be_named_safely_is_counted_never_shown_and_never_breaks_the_page(self):
        items = (ReplacementRecoveryItem("script.module.fine", "1.0", "2.0", False),
                 ReplacementRecoveryItem("script.module." + "x" * 80, "1.0", "2.0", False))      # a legal 94-char id
        lines = recovery_view.review_lines(ReplacementRecoveryOffer("t", "REPLACEMENT_FAILED_ROLLED_BACK", items))
        self.assertEqual([l.args for l in lines if l.string_id == recovery_view.S_WILL_RESTORE],
                         [("script.module.fine", "1.0", "2.0")])
        self.assertEqual([l.args for l in lines if l.string_id == recovery_view.S_MORE_ITEMS], [(1,)])

    def test_a_restored_skin_that_kodi_is_showing_comes_with_a_restart_line(self):
        skin = ReplacementRecoveryItem("skin.demo", "1.0", "2.0", False, True)
        lines = recovery_view.review_lines(ReplacementRecoveryOffer("t", "REPLACEMENT_FAILED_ROLLED_BACK", (skin,)))
        self.assertIn(recovery_view.S_RESTART_SKIN, [l.string_id for l in lines])
        plain = ReplacementRecoveryItem("script.module.demo", "1.0", "2.0", False)
        lines = recovery_view.review_lines(ReplacementRecoveryOffer("t", "REPLACEMENT_FAILED_ROLLED_BACK", (plain,)))
        self.assertNotIn(recovery_view.S_RESTART_SKIN, [l.string_id for l in lines])

    def test_nothing_to_put_back_is_said_plainly(self):
        lines = recovery_view.review_lines(ReplacementRecoveryOffer("t", "REPLACEMENT_FAILED_ROLLED_BACK", ()))
        self.assertEqual([l.string_id for l in lines], [recovery_view.S_INTRO, recovery_view.S_NOTHING_TO_PUT_BACK,
                                                        recovery_view.S_POLICY_LINE, recovery_view.S_NOT_UNDONE])

    def test_no_internal_path_or_fingerprint_can_enter_the_text(self):
        for line in recovery_view.review_lines(self_offer()):
            text = (STRINGS[line.string_id] % line.args) if line.args else STRINGS[line.string_id]
            for forbidden in ("/Users", "sha256", "token", "journal", "special://"):
                self.assertNotIn(forbidden, text)


def self_offer():
    return ReplacementRecoveryOffer("t", "REPLACEMENT_FAILED_ROLLED_BACK",
                                    (ReplacementRecoveryItem("script.module.demo", "1.0.0", "2.0.0", False),))


if __name__ == "__main__":
    unittest.main()
