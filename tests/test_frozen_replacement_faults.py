"""D-054 adversarial: a failure injected at EVERY backend call of a replacing install must end in a state that is
either complete or recoverable to exactly the original one. Isolated fixtures only."""
import unittest
from unittest.mock import patch

from resources.lib.addon_replacement import ReplacementJournal
from resources.lib.frozen_install import FrozenInstallPhase
from resources.lib.update_guard import AddonUpdatePolicy
from tests.test_frozen_replacement import APP, DEP, OLD_BYTES, SKIN, Base

CALLS = ("get_addon_details", "set_addon_enabled", "swap_exact", "restore_previous", "discard_previous",
         "replacement_facts")


class Counter:
    """Counts backend calls; raises ``RuntimeError`` at call number ``fail_at`` (0 = never)."""

    def __init__(self, backend, fail_at):
        self.backend, self.fail_at, self.count, self.armed = backend, fail_at, 0, True
        self.patches = []
        for name in CALLS:
            original = getattr(backend, name)
            self.patches.append(patch.object(backend, name, self.wrap(name, original)))

    def wrap(self, name, original):
        def call(*args, **kwargs):
            if self.armed:
                self.count += 1
                if self.count == self.fail_at:
                    raise RuntimeError("injected failure in %s" % name)
            return original(*args, **kwargs)
        return call

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


class EveryFault(Base):
    def scenario(self, fail_at, *, active_skin):
        self.setUp()
        self.backend.active_skin = SKIN if active_skin else "skin.estuary"
        self.install_old(dep="0.5.0", app="2.0.0", skin="0.9.0")
        with Counter(self.backend, fail_at) as counter:
            result = self.install()
            counter.armed = False
        return result, counter.count

    def check(self, fail_at, active_skin):
        label = "fail_at=%d skin=%s" % (fail_at, "active" if active_skin else "inactive")
        result, total = self.scenario(fail_at, active_skin=active_skin)
        replaced = (DEP, APP, SKIN)
        if result.outcome == "complete":
            self.assertEqual(self.versions(*replaced), {DEP: "1.0.0", APP: "1.0.0", SKIN: "1.0.0"}, label)
            self.assertEqual(self.backend.kept, {} if fail_at == 0 else self.backend.kept, label)
            return total
        if result.outcome == "awaiting_restart":
            # Only the active-skin boundary: everything verified at its saved version, still undoable.
            self.assertTrue(active_skin, label)
            self.assertEqual(self.versions(*replaced), {DEP: "1.0.0", APP: "1.0.0", SKIN: "1.0.0"}, label)
            self.assertIsNotNone(self.journal(), label)
        transaction = self.store.inspect()
        if transaction is not None and transaction.phase.value == "finalizing":
            coordinator = self.coordinator()
            self.assertIsNone(coordinator.replacement_recovery_offer(), label)
            self.assertEqual(coordinator.retry_replacement_finalization(transaction).outcome, "complete", label)
            self.assertEqual(self.versions(*replaced), dict.fromkeys(replaced, "1.0.0"), label)
            self.assertEqual(self.backend.restore_calls, [], label)
            self.assertCommitted()
            return total
        # Whatever happened, every add-on is at its saved version (done) or its previous one (undone): never between.
        for addon_id, old in ((DEP, "0.5.0"), (APP, "2.0.0"), (SKIN, "0.9.0")):
            self.assertIn(self.backend.installed[addon_id].version, (old, "1.0.0"), "%s %s" % (label, addon_id))
        # Evidence is kept for every add-on that is not provably back at its previous version.
        record = self.journal()
        for addon_id, old in ((DEP, "0.5.0"), (APP, "2.0.0"), (SKIN, "0.9.0")):
            if self.backend.installed[addon_id].version != old and record is not None and record.entry(addon_id):
                self.assertIn(record.entry(addon_id).token, self.backend.kept, "%s %s" % (label, addon_id))
        # And an explicit abandon, with no faults, always returns every replaced add-on to its previous state.
        if self.store.inspect() is not None:
            done = self.coordinator(session=self.session()).abandon()
            self.assertEqual(done.outcome, "complete", "%s %s %s" % (label, done.code, done.message))
            for addon_id, old in ((DEP, "0.5.0"), (APP, "2.0.0"), (SKIN, "0.9.0")):
                installed = self.backend.installed[addon_id]
                self.assertEqual(installed.version, old, "%s %s" % (label, addon_id))
                self.assertEqual(self.backend.artifacts[addon_id], OLD_BYTES[addon_id], "%s %s" % (label, addon_id))
                self.assertTrue(installed.enabled, "%s %s enabled" % (label, addon_id))
            self.assertIsNone(self.journal(), label)
            self.assertEqual(self.backend.kept, {}, label)
            self.assertIsNone(self.store.inspect(), label)
            self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY, label)
        return total

    def session(self):
        from tests.test_frozen_install import SESSION_A
        return SESSION_A

    def test_a_failure_at_every_backend_call_is_recoverable_with_an_inactive_skin(self):
        total = self.check(0, False)
        self.assertGreater(total, 20)
        for n in range(1, total + 1):
            with self.subTest(fail_at=n):
                self.check(n, False)

    def test_a_failure_at_every_backend_call_is_recoverable_with_the_active_skin(self):
        total = self.check(0, True)
        for n in range(1, total + 1):
            with self.subTest(fail_at=n):
                self.check(n, True)


class StaleJournalTests(Base):
    """A leftover journal of a finished operation must never be mistaken for the current one."""

    def test_abandon_never_rolls_back_a_journal_that_belongs_to_another_operation(self):
        from resources.lib.addon_replacement import ReplacementEntry, ReplacementRecord, ReplacementState
        self.install_old(dep="0.5.0")
        self.assertEqual(self.install().outcome, "complete")           # DEP is now at 1.0.0, committed
        stale = ReplacementRecord("44444444-4444-4444-8444-444444444444", (
            ReplacementEntry(DEP, "0.5.0", "1.0.0", "a" * 64, ReplacementEntry.new_token(), True,
                             state=ReplacementState.VERIFIED),))
        ReplacementJournal(self.store.root).save(stale)                 # e.g. a commit whose cleanup was lost
        self.backend.installed[APP] = type(self.backend.installed[APP])(APP, "1.0.0", True, True)   # needs attention
        self.install()
        self.assertIsNotNone(self.store.inspect())
        done = self.coordinator().abandon()
        self.assertEqual(done.outcome, "complete")
        self.assertEqual(self.versions(DEP), {DEP: "1.0.0"})            # the finished operation is not undone
        self.assertEqual(self.backend.restore_calls, [])


if __name__ == "__main__":
    unittest.main()
