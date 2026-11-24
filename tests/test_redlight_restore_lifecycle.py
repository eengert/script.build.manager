"""Red Light restart-based restore: the real adapter driven by the real frozen lifecycle.

The BM-022 coordinator, hold, restart boundary and resume are the production ones.
Only the Kodi package installer and the process restart are synthetic.  The
configuration runner uses the production Red Light adapter, structured-resource
manager and protected overlay store against disposable profiles with fake values.
"""
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from resources.lib.artifacts import ArtifactStore
from resources.lib.config import ConfigurationManager
from resources.lib.frozen import (
    AddonCaptureNode, CaptureStatus, FrozenBuildManifest, ProvenanceStatus,
)
from resources.lib.frozen_install import (
    FrozenInstallCoordinator, FrozenInstallPhase, FrozenInstallStore, FrozenLifecycleStage,
    active_activation_hold_ids,
)
from resources.lib.private_overlay import (
    PrivateOverlay, PrivateOverlayManager, PrivateOverlayMetadata, PrivateOverlayStore,
)
from resources.lib.private_resource import (
    ResourceLifecycle, StructuredPrivateResourceManager, StructuredPrivateResourceOverlay,
    StructuredPrivateValue, StructuredResourceFieldDeclaration,
)
from resources.lib.redlight_resource import (
    REDLIGHT_ADDON_ID, REDLIGHT_RESOURCE_ID, REDLIGHT_SCHEMA_ID, RedLightSettingsAdapter,
    redlight_declaration,
)
from resources.lib.update_guard import AddonUpdatePolicy
from tests.builtin_evidence import SyntheticBuiltinBackend
from tests.test_frozen_install import (
    FakePolicy, InMemoryRegistryBackend, SESSION_A, SESSION_B, _zip,
)
from tests.test_private_resource import NullBackend, _fake_redlight_package

FAKE = "RESTORE_FAKE_TRAKT_TOKEN"


def _rows(path: Path) -> dict:
    with tempfile.TemporaryDirectory() as t:
        copy = Path(t) / "settings.db"
        copy.write_bytes(path.read_bytes())
        for s in ("-wal",):
            w = Path(str(path) + s)
            if w.exists():
                Path(str(copy) + s).write_bytes(w.read_bytes())
        c = sqlite3.connect(copy)
        try:
            return {r[0]: r[1] for r in c.execute("SELECT setting_id, setting_value FROM settings")}
        finally:
            c.close()


class RedLightRestoreLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.artifacts = ArtifactStore(self.root / "artifacts")
        self.store = FrozenInstallStore(self.root / "transaction")
        self.policy = FakePolicy(AddonUpdatePolicy.NOTIFY_ONLY)
        self.backend = SyntheticBuiltinBackend()
        self.profile_root = self.root / "kodi-profile"
        self.profile_root.mkdir()
        self.fields = (StructuredResourceFieldDeclaration("trakt.token", "string", True, "token"),)
        self.declaration = redlight_declaration(fields=self.fields)
        owner_zip = _zip(REDLIGHT_ADDON_ID, "2.6.8")
        meta = self.artifacts.import_zip(owner_zip, expected_addon_id=REDLIGHT_ADDON_ID,
                                         expected_version="2.6.8", source="test")
        self.manifest = FrozenBuildManifest(
            schema_version=1, build_id="redlight-restore", name="Red Light restore",
            created_at="2026-11-24T00:00:00Z", kodi_version="21.3", platform="macos",
            capture_status=CaptureStatus.COMPLETE,
            addons=(AddonCaptureNode(REDLIGHT_ADDON_ID, "2.6.8", "xbmc.python.pluginsource", True,
                                     ProvenanceStatus.VERIFIED_REPOSITORY, artifact=meta),))
        self.overlay_store = PrivateOverlayStore(self.root / "protected")
        self.resource_overlay = StructuredPrivateResourceOverlay(
            REDLIGHT_RESOURCE_ID, REDLIGHT_ADDON_ID, "2.6.8", REDLIGHT_SCHEMA_ID,
            (StructuredPrivateValue("trakt.token", "string", FAKE),))
        self.overlay = PrivateOverlay("restore-overlay", "redlight-restore", (),
                                      resources=(self.resource_overlay,))
        self.overlay_store.save(self.overlay)
        self.meta = PrivateOverlayMetadata("restore-overlay", self.overlay.fingerprint, True, True)
        self.profile = SimpleNamespace(
            frozen_install_policies=(), private_overlay=SimpleNamespace(overlay_id="restore-overlay"),
            build=SimpleNamespace(id=self.manifest.build_id),
            config=SimpleNamespace(private_settings=(), structured_private_resources=(self.declaration,)))
        self.source = None
        self.runs = []

    # -- helpers ------------------------------------------------------------------
    def _adapter(self):
        return RedLightSettingsAdapter(
            self.profile_root, lifecycle=ResourceLifecycle.QUIESCED,
            activation_hold_provider=lambda _a: bool(active_activation_hold_ids(self.store)),
            enabled_state_provider=lambda a: self.backend.installed[a].enabled)

    @property
    def db(self) -> Path:
        return self._adapter().database_path

    def runner(self, _request):
        """Production adapter + manager; initialize only when genuinely absent."""
        adapter = self._adapter()
        resources = StructuredPrivateResourceManager({adapter.adapter_id: adapter})
        if not adapter.database_path.exists():
            self.source = self.source or _fake_redlight_package(self.root)
            resources.initialize((self.declaration,), owner_contexts={REDLIGHT_ADDON_ID: self.source})
        manager = PrivateOverlayManager(ConfigurationManager(NullBackend()), store=self.overlay_store,
                                        structured_resource_manager=resources)
        ref = type("Ref", (), {"type": "local_file", "overlay_id": "restore-overlay", "required": True})()
        prepared = manager.prepare(ref, (), build_id="redlight-restore",
                                   resource_declarations=(self.declaration,))
        applied = manager.apply(prepared)
        self.runs.append(applied)
        private = SimpleNamespace(succeeded=applied.succeeded,
                                  resource_results=tuple(applied.resource_results))
        reconcile = SimpleNamespace(
            success=applied.succeeded,
            action_results=(SimpleNamespace(owner_result=SimpleNamespace(private_result=private)),),
            private_overlay=self.meta)
        return SimpleNamespace(outcome="complete" if applied.succeeded else "failed",
                               reconcile_result=reconcile)

    def coordinator(self, session):
        return FrozenInstallCoordinator(
            store=self.store, artifact_store=self.artifacts, policy_backend=self.policy,
            installer=self.backend, manifest_loader=lambda _p: self.manifest,
            session_id_provider=lambda: session, configuration_runner=self.runner,
            registry_backend=InMemoryRegistryBackend(self.backend),
            private_overlay_metadata_provider=lambda _p, _f: (
                self.meta.overlay_id, self.meta.fingerprint, self.meta.required))

    def install(self):
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", return_value=self.profile):
            return self.coordinator(SESSION_A).install(
                self.manifest, manifest_path="/m.json", configuration_manifest_path="/c.json",
                device_profile_id="test", interactive=False)

    def resume(self, session=SESSION_B):
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", return_value=self.profile):
            return self.coordinator(session).resume_after_restart(current_session_id=session)

    # -- scenarios ------------------------------------------------------------------
    def test_fresh_install_holds_owner_disabled_and_checkpoints_before_any_configuration(self):
        first = self.install()
        self.assertEqual(first.outcome, "awaiting_restart")
        txn = self.store.inspect()
        self.assertEqual(txn.lifecycle_stage, FrozenLifecycleStage.QUIESCENCE_AWAITING_RESTART)
        self.assertEqual(txn.phase, FrozenInstallPhase.AWAITING_RESTART)
        self.assertFalse(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        self.assertEqual(active_activation_hold_ids(self.store), frozenset({REDLIGHT_ADDON_ID}))
        self.assertFalse(self.db.exists())          # nothing initialized pre-restart
        self.assertEqual(self.runs, [])
        self.assertNotIn(FAKE, json.dumps(txn.to_dict()))

    def test_restart_resume_initializes_absent_resource_applies_overlay_and_activates(self):
        self.install()
        self.assertFalse(self.db.exists())
        result = self.resume()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        rows = _rows(self.db)
        self.assertEqual(rows["trakt.token"], FAKE)
        self.assertIn("aiostreams.instance_name", rows)      # package defaults seeded by owner
        self.assertTrue(self.backend.installed[REDLIGHT_ADDON_ID].enabled)   # reactivated last
        self.assertIsNone(self.store.inspect())                               # transaction complete
        self.assertEqual(active_activation_hold_ids(self.store), frozenset())
        self.assertTrue(all(r.succeeded for r in self.runs))
        self.assertNotIn(FAKE, json.dumps([r.to_dict() for r in self.runs]))

    def test_repeated_reconciliation_after_completion_changes_nothing(self):
        self.install()
        self.resume()
        before = self.db.read_bytes()
        rows = _rows(self.db)
        self.runner(None)
        self.assertFalse(self.runs[-1].changed)
        self.assertEqual(_rows(self.db), rows)
        self.assertEqual(self.db.read_bytes(), before)

    def test_existing_database_preserves_unrelated_rows(self):
        self.db.parent.mkdir(parents=True)
        c = sqlite3.connect(self.db)
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("CREATE TABLE settings (setting_id text not null unique, setting_type text, "
                  "setting_default text, setting_value text)")
        c.execute("INSERT INTO settings VALUES ('trakt.token','string','','old-token')")
        c.execute("INSERT INTO settings VALUES ('ordinary.preference','string','d','keep-me')")
        c.execute("INSERT INTO settings VALUES ('generated.name','name','','generated')")
        c.commit(); c.close()
        before = {k: v for k, v in _rows(self.db).items() if k != "trakt.token"}
        self.install()
        self.assertEqual(self.resume().outcome, "complete")
        rows = _rows(self.db)
        self.assertEqual(rows["trakt.token"], FAKE)
        self.assertEqual({k: rows[k] for k in before}, before)

    def test_preexisting_enabled_owner_is_disabled_and_not_configured_until_restart(self):
        from resources.lib.frozen_install import FrozenInstalledAddon
        self.backend.installed[REDLIGHT_ADDON_ID] = FrozenInstalledAddon(REDLIGHT_ADDON_ID, "2.6.8", True)
        first = self.install()
        self.assertEqual(first.outcome, "awaiting_restart")
        self.assertFalse(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        self.assertEqual(self.runs, [])

    def test_same_session_resume_is_refused_as_an_unproven_restart(self):
        self.install()
        result = self.resume(SESSION_A)
        self.assertEqual(result.outcome, "awaiting_restart")
        self.assertEqual(result.code, "SAME_SESSION")
        self.assertEqual(self.runs, [])
        self.assertFalse(self.db.exists())
        self.assertFalse(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.AWAITING_RESTART)

    def test_interrupted_restart_resumes_safely_after_a_second_attempt(self):
        self.install()
        self.resume(SESSION_A)                               # restart not yet happened
        self.assertEqual(self.resume(SESSION_B).outcome, "complete")
        self.assertEqual(_rows(self.db)["trakt.token"], FAKE)

    def test_owner_reactivated_during_restart_boundary_is_not_configured(self):
        self.install()
        from resources.lib.frozen_install import FrozenInstalledAddon
        self.backend.installed[REDLIGHT_ADDON_ID] = FrozenInstalledAddon(REDLIGHT_ADDON_ID, "2.6.8", True)
        result = self.resume()
        self.assertNotEqual(result.outcome, "complete")
        self.assertEqual(self.runs, [])
        self.assertFalse(self.db.exists())
        self.assertEqual(active_activation_hold_ids(self.store), frozenset({REDLIGHT_ADDON_ID}))

    def test_missing_overlay_fails_closed_and_keeps_hold_without_creating_state(self):
        self.install()
        self.overlay_store.path_for("restore-overlay").unlink()
        result = self.resume()
        self.assertNotEqual(result.outcome, "complete")
        self.assertEqual(active_activation_hold_ids(self.store), frozenset({REDLIGHT_ADDON_ID}))
        self.assertFalse(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        self.assertIsNotNone(self.store.inspect())

    def test_incompatible_existing_database_fails_closed_unchanged_and_held(self):
        path = self._adapter().database_path
        path.parent.mkdir(parents=True)
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE settings (setting_id text, other text)")
        c.execute("INSERT INTO settings VALUES ('trakt.token','x')")
        c.commit(); c.close()
        before = path.read_bytes()
        self.install()
        result = self.resume()
        self.assertNotEqual(result.outcome, "complete")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(active_activation_hold_ids(self.store), frozenset({REDLIGHT_ADDON_ID}))
        self.assertFalse(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        self.assertNotIn(FAKE, json.dumps(self.store.inspect().to_dict()))


if __name__ == "__main__":
    unittest.main()
