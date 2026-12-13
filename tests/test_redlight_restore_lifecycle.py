"""Red Light restart-based restore: the real adapter driven by the real frozen lifecycle.

The BM-022 coordinator, hold, restart boundary and resume are the production ones.
Only the Kodi package installer and the process restart are synthetic.  The
configuration runner uses the production Red Light adapter, structured-resource
manager and protected overlay store against disposable profiles with fake values.
"""
import json
import io
import sqlite3
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

from resources.lib.artifacts import ArtifactStore
from resources.lib.config import ConfigurationManager
from resources.lib.frozen import (
    AddonCaptureNode, CaptureStatus, FrozenBuildManifest, InstalledMetadata, InstalledOrigin, ProvenanceStatus,
    _parse_dependency_edges,
)
from resources.lib.frozen_install import (
    FrozenInstallCoordinator, FrozenInstallPhase, FrozenInstallStore, FrozenInstalledAddon, FrozenLifecycleStage,
    active_activation_hold_ids,
)
from resources.lib.frozen_resolution import InstallResolution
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
from resources.lib.transaction import TransactionStore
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

    def real_reconcile_lifecycle(self, *, requests_version="2.31.0", owner_version="2.6.8"):
        """Run BM-022 with production BuildManager, resource adapter, and real source files."""
        from resources.lib.addon_zip import publish_package
        from resources.lib.build_manager import BuildManager
        from resources.lib.dependencies import DependencyResolver
        from resources.lib.inspector import InstalledAddon, KodiState
        from resources.lib.installed_addon_source import InstalledAddonSourceResolver
        from resources.lib.manifest import AddonEntry, BuildInfo, ConfigDeclarations, PrivateOverlayRef
        from resources.lib.restart_coordinator import RestartCapability, RestartCoordinator
        from tests.test_build_manager import _Owners, _desired

        sources = _fake_redlight_package(self.root)
        restart_store = TransactionStore(str(self.profile_root))
        self.store = FrozenInstallStore(restart_store.directory)
        addons_root = sources.installed_source.addons_root
        requests = "script.module.requests"
        changed = {REDLIGHT_ADDON_ID: (owner_version, "2.6.7"), requests: (requests_version, "2.30.0")}
        imports = {
            REDLIGHT_ADDON_ID: ((requests, "2.19.1"),),
            requests: (("script.module.urllib3", "1.26.16"), ("script.module.idna", "3.4.0"),
                       ("script.module.chardet", "5.1.0")),
        }
        packed = self.root / "packed-fixtures"
        packed.mkdir()
        nodes = []
        for source in (sources.installed_source, *sources.python_dependency_sources):
            aid = source.addon_id
            descriptor = source.installed_root / "addon.xml"
            xml = ET.fromstring(descriptor.read_bytes())
            if aid in imports:
                requires = ET.SubElement(xml, "requires")
                for child, version in imports[aid]:
                    ET.SubElement(requires, "import", addon=child, version=version)
            current, saved = changed.get(aid, (source.version, source.version))
            xml.set("version", current)
            descriptor.write_bytes(ET.tostring(xml))
            if aid in changed:
                self.backend.installed[aid] = FrozenInstalledAddon(aid, current, True)
            if aid == requests:
                # The retained provider requires one module its saved version did not.
                requires = xml.find("requires")
                requires.remove(next(item for item in requires if item.get("addon") == "script.module.chardet"))
            xml.set("version", saved)
            saved_xml = ET.tostring(xml)
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                for path in sorted(source.installed_root.rglob("*")):
                    if path.is_file():
                        archive.writestr(path.relative_to(addons_root).as_posix(),
                                         saved_xml if path == descriptor else path.read_bytes())
            artifact = self.artifacts.import_zip(data.getvalue(), expected_addon_id=aid, expected_version=saved)
            nodes.append(AddonCaptureNode(
                aid, saved, "xbmc.python.module", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                artifact=artifact, dependency_edges=_parse_dependency_edges(saved_xml, aid)))
            if aid not in changed:
                source.installed_root.rename(packed / aid)

        def read_metadata(aid):
            if aid not in self.backend.installed:
                return None
            return InstalledMetadata((addons_root / aid / "addon.xml").read_bytes(), InstalledOrigin.HOME)

        self.backend.read_installed_metadata = read_metadata
        register = self.backend.install_exact

        def install_package(aid, version, archive):
            if aid not in self.backend.installed:
                publish_package(archive, aid, addons_root / aid, version)
            return register(aid, version, archive)

        self.backend.install_exact = install_package
        self.manifest = replace(self.manifest, addons=tuple(nodes))
        self.overlay = replace(self.overlay, target_build_id=f"sha256:{self.manifest.fingerprint()}")
        self.overlay_store.save(self.overlay)
        self.meta = replace(self.meta, fingerprint=self.overlay.fingerprint)
        self.profile = replace(
            _desired(addons=tuple(AddonEntry(n.addon_id, "enabled") for n in nodes),
                     private=PrivateOverlayRef("local_file", overlay_id="restore-overlay", required=True)),
            build=BuildInfo(self.manifest.build_id, "1.0.0"),
            config=ConfigDeclarations(structured_private_resources=(self.declaration,)),
        )
        owners = _Owners(self.profile, (), (), {}).owners

        def inspect():
            return KodiState("macos", "21.3", "", tuple(
                InstalledAddon(a.addon_id, a.enabled, a.version)
                for a in self.backend.installed.values()))

        resolver = InstalledAddonSourceResolver(lambda: addons_root)
        manager = ConfigurationManager(NullBackend())
        adapter = self._adapter()
        overlay_manager = PrivateOverlayManager(
            manager, store=self.overlay_store,
            structured_resource_manager=StructuredPrivateResourceManager({adapter.adapter_id: adapter}))
        build_manager = BuildManager(replace(
            owners, inspector=SimpleNamespace(inspect=inspect), config_manager=manager,
            dependency_resolver=DependencyResolver(SimpleNamespace(
                get_addon_details=self.backend.get_addon_details,
                read_addon_xml=lambda aid: read_metadata(aid).xml_bytes if aid in self.backend.installed else None)),
            private_overlay_manager=overlay_manager, installed_addon_source_resolver=resolver,
            frozen_manifest_loader=lambda _path: self.manifest))
        root_patch = patch("resources.lib.frozen_install.default_frozen_install_root", return_value=self.store.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.coordinator = lambda session: FrozenInstallCoordinator(
            store=self.store, artifact_store=self.artifacts, policy_backend=self.policy, installer=self.backend,
            manifest_loader=lambda _path: self.manifest, session_id_provider=lambda: session,
            configuration_runner=RestartCoordinator(
                build_manager, store=restart_store,
                capability_resolver=lambda: RestartCapability.MANUAL_APP_RESTART_REQUIRED,
                session_id_provider=lambda: session).reconcile,
            registry_backend=InMemoryRegistryBackend(self.backend),
            installed_addon_source_resolver=resolver,
            private_overlay_metadata_provider=lambda _p, _f: (
                self.meta.overlay_id, self.meta.fingerprint, self.meta.required))
        return addons_root, overlay_manager

    def test_retained_owner_and_requests_with_exact_provider_reconcile_through_restart(self):
        _, manager = self.real_reconcile_lifecycle()
        for node in self.manifest.addons:
            if node.addon_id in (REDLIGHT_ADDON_ID, "script.module.requests"):
                self.artifacts.artifact_path(node.artifact.sha256).unlink()
        first = self.install()
        self.assertEqual(first.outcome, "awaiting_restart", first)
        self.assertFalse(self.db.exists())
        self.assertFalse(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        records = {r.addon_id: r for r in first.transaction.resolution_records}
        for aid in (REDLIGHT_ADDON_ID, "script.module.requests"):
            self.assertIs(records[aid].resolution, InstallResolution.RETAINED)
            self.assertEqual(records[aid].artifact_sha256, "")
        self.assertIs(records["script.module.urllib3"].resolution, InstallResolution.EXACT)
        with patch.object(manager, "apply", wraps=manager.apply) as apply:
            result = self.resume()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        context = apply.call_args.kwargs["owner_contexts"][REDLIGHT_ADDON_ID]
        self.assertEqual(context.installed_source.frozen_transaction_id, first.transaction.transaction_id)
        self.assertEqual(context.installed_source.artifact_sha256, "")
        self.assertIn("script.module.urllib3", self.backend.install_calls)
        self.assertEqual(
            {item.addon_id: bool(item.installed_metadata_sha256) for item in context.python_dependency_sources},
            {"script.module.requests": True, "script.module.urllib3": False,
             "script.module.idna": False, "script.module.chardet": False})
        self.assertEqual(_rows(self.db)["trakt.token"], FAKE)
        prepared = manager.prepare(
            self.profile.private_overlay, (), resource_declarations=(self.declaration,),
            source_software_fingerprint=self.manifest.fingerprint())
        self.assertTrue(manager.verify_configured_resources(prepared))
        self.assertTrue(self.backend.installed[REDLIGHT_ADDON_ID].enabled)
        self.assertEqual(active_activation_hold_ids(self.store), frozenset())
        self.assertEqual(self.policy.calls, [AddonUpdatePolicy.NEVER_CHECK, AddonUpdatePolicy.NOTIFY_ONLY])
        self.assertIsNone(self.store.inspect())
        self.assertIsNone(TransactionStore(str(self.profile_root)).inspect())
        self.assertIsNone(self.coordinator(SESSION_B).replacement_journal.load())

    def test_unsupported_retained_requests_refuses_before_creating_hold(self):
        self.real_reconcile_lifecycle(requests_version="2.32.0")
        result = self.install()
        self.assertEqual(result.outcome, "failed", result)
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.calls, [])
        self.assertEqual(self.backend.enable_calls, [])
        self.assertEqual(self.backend.install_calls, [])
        self.assertFalse(self.db.exists())

    def test_unsupported_resource_owner_refuses_before_creating_hold(self):
        self.real_reconcile_lifecycle(owner_version="2.7.0")
        result = self.install()
        self.assertEqual(result.outcome, "failed", result)
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.calls, [])
        self.assertEqual(self.backend.enable_calls, [])
        self.assertFalse(self.db.exists())

    def test_unavailable_retained_module_root_refuses_before_creating_hold(self):
        addons_root, _ = self.real_reconcile_lifecycle()
        (addons_root / "script.module.requests" / "lib" / "requests").rename(self.root / "displaced")
        result = self.install()
        self.assertEqual(result.outcome, "failed", result)
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.calls, [])
        self.assertEqual(self.backend.enable_calls, [])

    def test_changed_retained_descriptor_after_reconcile_preflight_cannot_be_imported(self):
        addons_root, manager = self.real_reconcile_lifecycle()
        first = self.install()
        self.assertEqual(first.outcome, "awaiting_restart", first)
        real_apply = manager.apply

        def change_descriptor(*args, **kwargs):
            path = addons_root / "script.module.requests" / "addon.xml"
            path.write_bytes(path.read_bytes() + b"\n")
            return real_apply(*args, **kwargs)

        with patch.object(manager, "apply", side_effect=change_descriptor) as apply:
            result = self.resume()
        apply.assert_called_once()
        self.assertEqual(result.outcome, "needs_attention", result)
        self.assertFalse(self.db.exists())
        self.assertEqual(active_activation_hold_ids(self.store), frozenset({REDLIGHT_ADDON_ID}))
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)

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
