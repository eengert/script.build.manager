"""D-054: the frozen installer replaces installed add-on versions with the exact saved ones, safely and recoverably.

Isolated fixtures only: an in-memory Kodi backend, a temporary profile, a fake updater policy. No Kodi, no device.
"""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from resources.lib.addon_replacement import (
    InstalledDependent, ReplacementJournal, ReplacementState,
)
from resources.lib.artifacts import ArtifactStore
from resources.lib.frozen import (
    AddonCaptureNode, CaptureStatus, DependencyEdge, FrozenBuildManifest, ProvenanceStatus,
    InstalledMetadata, InstalledOrigin,
)
from resources.lib.frozen_install import (
    FrozenInstallCoordinator, FrozenInstallPhase, FrozenInstallStore, FrozenInstalledAddon,
    FrozenLifecycleStage, run_frozen_install_startup, select_compatible_installed,
)
from resources.lib.addon_zip import validated_root
from resources.lib.frozen_resolution import FrozenInstallResolutionManifest, InstallResolution, resolution_fingerprint
from resources.lib.startup import StartupClassification, StartupStatus
from resources.lib.update_guard import AddonUpdatePolicy
from tests.builtin_evidence import SyntheticBuiltinBackend, close_python
from tests.test_frozen_install import FakePolicy, InMemoryRegistryBackend, SESSION_A, SESSION_B, _zip

DEP, APP, SKIN, OTHER = ("script.module.bm054.dep", "plugin.video.bm054.app", "skin.bm054.fixture",
                         "plugin.video.bm054.unmanaged")
OLD_BYTES = {DEP: b"old dependency bytes", APP: b"old application bytes", SKIN: b"old skin bytes"}


class DyingBackend(SyntheticBuiltinBackend):
    """A backend whose process 'dies' (a BaseException nothing catches) right after one swap completed."""

    die_after = None

    def swap_exact(self, entry, zip_bytes, rollback_root):
        result = super().swap_exact(entry, zip_bytes, rollback_root)
        if entry.addon_id == self.die_after:
            raise KeyboardInterrupt("simulated process death")
        return result


class Base(unittest.TestCase):
    backend_class = SyntheticBuiltinBackend

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.artifacts = ArtifactStore(self.root / "artifacts")
        self.store = FrozenInstallStore(self.root / "profile")
        self.policy = FakePolicy(AddonUpdatePolicy.NOTIFY_ONLY)
        self.backend = self.backend_class()
        self.configured = []
        self.manifest = self.build_manifest()

    # -- fixtures ------------------------------------------------------------------------------------
    def build_manifest(self, *, skin=True):
        metas = {}
        requires = {DEP: (), APP: ((DEP, "1.0.0"),), SKIN: ()}
        for addon_id in (DEP, APP) + ((SKIN,) if skin else ()):
            metas[addon_id] = self.artifacts.import_zip(
                _zip(addon_id, "1.0.0", requires=requires[addon_id]),
                expected_addon_id=addon_id, expected_version="1.0.0", source="test")
        nodes = [
            AddonCaptureNode(DEP, "1.0.0", "xbmc.python.module", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[DEP]),
            AddonCaptureNode(APP, "1.0.0", "xbmc.python.pluginsource", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[APP], dependency_edges=(DependencyEdge(DEP, "1.0.0", False, (APP,)),)),
            AddonCaptureNode("xbmc.python", "3.0.1", "system", True, ProvenanceStatus.UNKNOWN, system=True),
        ]
        if skin:
            nodes.append(AddonCaptureNode(SKIN, "1.0.0", "xbmc.gui.skin", True,
                                          ProvenanceStatus.VERIFIED_REPOSITORY, artifact=metas[SKIN]))
        return close_python(FrozenBuildManifest(
            schema_version=1, build_id="bm054-fixture", name="D-054 fixture", created_at="2026-12-11T00:00:00Z",
            kodi_version="21.1", platform="macos", capture_status=CaptureStatus.COMPLETE, addons=tuple(nodes)))

    def install_old(self, **versions):
        """Pre-install add-ons at versions other than the saved ``1.0.0``: ``dep='0.5.0'`` or ``app=('2.0.0', False)``."""
        for key, value in versions.items():
            addon_id = {"dep": DEP, "app": APP, "skin": SKIN}[key]
            version, enabled = value if isinstance(value, tuple) else (value, True)
            self.backend.installed[addon_id] = FrozenInstalledAddon(addon_id, version, enabled)
            self.backend.artifacts[addon_id] = OLD_BYTES[addon_id]

    def runner(self, request, **kwargs):
        self.configured.append(request)
        return SimpleNamespace(outcome="complete", reconcile_result=SimpleNamespace(success=True, action_results=()))

    def coordinator(self, *, session=SESSION_A, configure=True, backend=None, **kwargs):
        return FrozenInstallCoordinator(
            store=self.store, artifact_store=self.artifacts, policy_backend=self.policy,
            installer=backend or self.backend, session_id_provider=lambda: session,
            manifest_loader=lambda _path: self.manifest,
            registry_backend=InMemoryRegistryBackend(backend or self.backend),
            configuration_runner=self.runner if configure else None, **kwargs)

    def install(self, coordinator=None, **kwargs):
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            return (coordinator or self.coordinator()).install(
                self.manifest, manifest_path="/fixture.json", device_profile_id="test", **kwargs)

    def journal(self):
        return ReplacementJournal(self.store.root).load()

    def assertCommitted(self):
        self.assertIsNone(self.journal(), "the journal must be cleared once the operation is verified")
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)
        self.assertEqual(self.backend.kept, {}, "no kept copy may outlive a verified operation")

    def versions(self, *ids):
        return {a: self.backend.installed[a].version for a in (ids or (DEP, APP, SKIN)) if a in self.backend.installed}


class CompatibilityFirstTests(Base):
    def setUp(self):
        super().setUp()
        # These fixtures use the shared plugin ZIP builder for each package.
        self.manifest = replace(self.manifest, addons=tuple(
            replace(n, addon_type="xbmc.python.pluginsource") if not n.system else n
            for n in self.manifest.addons if n.addon_id != SKIN))

    def observe(self, aid, version, *, origin=InstalledOrigin.HOME, requires=(), abi=None):
        self.backend.installed[aid] = FrozenInstalledAddon(aid, version, True)
        xml = validated_root(_zip(aid, version, requires=requires, abi=abi), aid, version).xml_bytes
        self.backend.platform_metadata[aid] = InstalledMetadata(xml, origin)

    def test_retain_older_application_and_newer_home_versions_and_record_actual_identity(self):
        self.observe(DEP, "0.5.0", origin=InstalledOrigin.APPLICATION)
        self.observe(APP, "2.0.0", requires=((DEP, "0.5.0", False, "0.5.0"),))
        result = self.install()
        self.assertEqual(result.outcome, "complete", result)
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertEqual(self.backend.install_calls, [])
        self.assertEqual(self.backend.replace_calls, [])
        self.assertEqual(self.backend.repository_calls, [])
        resolution = FrozenInstallResolutionManifest.from_dict(result.resolution_manifest.to_dict())
        self.assertEqual({r.addon_id: r.resolved_version for r in resolution.records},
                         self.versions(DEP, APP))
        self.assertTrue(all(r.resolution is InstallResolution.RETAINED and not r.artifact_sha256
                            for r in resolution.records))
        self.assertCommitted()

    def test_missing_parent_uses_saved_artifact_and_incompatible_abi_forces_dependency_replacement(self):
        self.observe(DEP, "2.0.0", abi="2.0.0")
        result = self.install()
        self.assertEqual(result.outcome, "complete", result)
        self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})
        self.assertEqual(self.backend.install_calls, [APP])
        self.assertEqual(self.backend.replace_calls, [(DEP, "2.0.0", "1.0.0")])
        self.assertEqual(self.backend.repository_calls, [])
        self.assertCommitted()

    def test_a_new_compatible_version_is_reassessed_and_old_review_cannot_apply(self):
        self.observe(DEP, "2.0.0")
        self.observe(APP, "1.5.0", requires=((DEP, "1.0.0"),))
        first = select_compatible_installed(self.manifest, self.artifacts, self.backend, {})
        reviewed = resolution_fingerprint(tuple(first.values()))
        self.observe(DEP, "2.1.0")
        current = select_compatible_installed(self.manifest, self.artifacts, self.backend, first)
        self.assertEqual(current[DEP].resolved_version, "2.1.0")
        result = self.install(reviewed_retained=reviewed)
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(self.backend.replace_calls, [])
        self.assertEqual(self.policy.calls, [])
        self.assertCommitted()

    def test_missing_archive_does_not_trigger_acquisition_for_compatible_installed_copy(self):
        self.observe(DEP, "2.0.0")
        dependency = next(node for node in self.manifest.addons if node.addon_id == DEP)
        self.artifacts.artifact_path(dependency.artifact.sha256).unlink()
        result = self.install()
        self.assertEqual(result.outcome, "complete", result)
        self.assertEqual(self.backend.install_calls, [APP])
        self.assertEqual(self.backend.repository_calls, [])
        self.assertEqual(self.backend.replace_calls, [])
        self.assertCommitted()

    def test_restart_refuses_changed_retained_descriptor_before_configuration(self):
        skin = next(n for n in self.build_manifest().addons if n.addon_id == SKIN)
        self.manifest = replace(self.manifest, addons=(*self.manifest.addons, skin))
        self.observe(DEP, "2.0.0")
        self.install_old(skin="0.9.0")
        self.backend.active_skin = SKIN
        first = self.install()
        self.assertEqual(first.outcome, "awaiting_restart", first)
        metadata = self.backend.platform_metadata[DEP]
        self.backend.platform_metadata[DEP] = replace(metadata, xml_bytes=metadata.xml_bytes + b"\n")
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            result = self.coordinator(session=SESSION_B).resume_after_restart(current_session_id=SESSION_B)
        self.assertEqual(result.outcome, "needs_attention", result)
        self.assertEqual(self.configured, [])
        self.assertIsNotNone(self.journal())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)

    def test_bundle_only_and_bundled_duplicate_mismatches_can_complete_together(self):
        versions = {
            "game.controller.default": ("1.0.42", "1.0.46", InstalledOrigin.APPLICATION),
            "game.controller.keyboard": ("1.1.43", "1.1.47", InstalledOrigin.APPLICATION),
            "game.controller.mouse": ("1.0.26", "1.0.30", InstalledOrigin.APPLICATION),
            "metadata.themoviedb.org.python": ("4.0.0", "3.2.2", InstalledOrigin.HOME),
            "metadata.tvshows.themoviedb.org.python": ("1.7.14", "1.7.13", InstalledOrigin.HOME),
        }
        nodes = []
        for aid, (saved, current, origin) in versions.items():
            artifact = self.artifacts.import_zip(_zip(aid, saved), expected_addon_id=aid, expected_version=saved)
            nodes.append(AddonCaptureNode(aid, saved, "xbmc.python.pluginsource", True,
                                         ProvenanceStatus.VERIFIED_REPOSITORY, artifact=artifact))
            self.observe(aid, current, origin=origin)
        self.backend.not_replaceable.update(versions)
        self.manifest = replace(self.manifest, addons=tuple(nodes))
        result = self.install()
        self.assertEqual(result.outcome, "complete", result)
        self.assertEqual({r.addon_id: r.resolved_version for r in result.resolution_manifest.records},
                         {aid: version[1] for aid, version in versions.items()})
        self.assertEqual(self.backend.install_calls, [])
        self.assertEqual(self.backend.replace_calls, [])
        self.assertCommitted()


class ReplacementTests(Base):
    def test_an_upgrade_and_a_downgrade_in_one_build_end_at_the_saved_versions(self):
        self.install_old(dep="0.5.0", app="2.0.0")                 # one older, one newer than saved 1.0.0
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertEqual(self.versions()[DEP], "1.0.0")
        self.assertEqual(self.versions()[APP], "1.0.0")
        self.assertEqual(self.backend.replace_calls,
                         [(DEP, "0.5.0", "1.0.0"), (APP, "2.0.0", "1.0.0")])      # dependencies first
        self.assertCommitted()

    def test_only_the_exact_saved_bytes_are_installed_and_nothing_is_fetched(self):
        self.install_old(dep="0.5.0")
        saved = self.artifacts.read_bytes(next(n for n in self.manifest.addons if n.addon_id == DEP).artifact.sha256)
        with patch.object(self.backend, "resolve_repository_current", side_effect=AssertionError("fetched")):
            result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertEqual(self.backend.artifacts[DEP], saved)
        self.assertEqual(self.backend.repository_calls, [])

    def test_enabled_add_ons_are_stopped_dependents_first_and_restarted_dependencies_first(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.assertEqual(self.install().outcome, "complete")
        toggles = [(a, e) for a, e in self.backend.enable_calls if a in (DEP, APP)]
        self.assertEqual(toggles[:2], [(APP, False), (DEP, False)])
        self.assertEqual(toggles[2:4], [(DEP, True), (APP, True)])
        self.assertTrue(all(self.backend.installed[a].enabled for a in (DEP, APP)))

    def test_a_disabled_add_on_stays_disabled_and_is_never_started(self):
        self.install_old(dep=("0.5.0", False))
        self.assertEqual(self.install().outcome, "complete")
        self.assertEqual(self.backend.installed[DEP].version, "1.0.0")
        # The build wants it enabled, so finalisation (not the replacement) enables it; it was never stopped first.
        self.assertNotIn((DEP, False), self.backend.enable_calls)

    def test_an_add_on_the_build_wants_disabled_is_not_started_by_the_replacement(self):
        self.manifest = replace(self.manifest, addons=tuple(
            replace(n, desired_enabled=False) if n.addon_id == DEP else n for n in self.manifest.addons))
        self.install_old(dep="0.5.0")
        self.assertEqual(self.install().outcome, "complete")
        self.assertFalse(self.backend.installed[DEP].enabled)
        self.assertNotIn((DEP, True), self.backend.enable_calls)

    def test_add_ons_outside_the_build_and_matching_ones_are_never_touched(self):
        self.install_old(dep="0.5.0", app="1.0.0")                 # app already matches
        self.backend.installed[OTHER] = FrozenInstalledAddon(OTHER, "7.7.7", True)
        self.backend.artifacts[OTHER] = b"unmanaged"
        self.assertEqual(self.install().outcome, "complete")
        self.assertEqual(self.backend.installed[OTHER], FrozenInstalledAddon(OTHER, "7.7.7", True))
        self.assertEqual(self.backend.artifacts[OTHER], b"unmanaged")
        self.assertEqual([c[0] for c in self.backend.replace_calls], [DEP])
        self.assertNotIn(OTHER, [a for a, _ in self.backend.enable_calls])
        self.assertNotIn(APP, [a for a, _ in self.backend.enable_calls])

    def test_a_missing_add_on_is_still_installed_not_replaced_in_the_same_operation(self):
        self.install_old(dep="0.5.0")
        result = self.install()
        self.assertEqual(result.outcome, "complete")
        self.assertIn(APP, self.backend.install_calls)
        self.assertEqual([c[0] for c in self.backend.replace_calls], [DEP])

    def test_the_updater_policy_is_quarantined_for_the_whole_operation_and_restored_after(self):
        self.install_old(dep="0.5.0")
        seen = []
        original = self.backend.swap_exact

        def spy(entry, data, root):
            seen.append(self.policy.policy)
            return original(entry, data, root)

        with patch.object(self.backend, "swap_exact", spy):
            self.assertEqual(self.install().outcome, "complete")
        self.assertEqual(seen, [AddonUpdatePolicy.NEVER_CHECK])
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_repeating_a_finished_operation_replaces_nothing(self):
        self.install_old(dep="0.5.0")
        self.assertEqual(self.install().outcome, "complete")
        calls = list(self.backend.replace_calls)
        self.assertEqual(self.install().outcome, "complete")
        self.assertEqual(self.backend.replace_calls, calls)

    def test_a_broken_add_on_is_not_repaired_by_replacement(self):
        self.backend.installed[DEP] = FrozenInstalledAddon(DEP, "0.5.0", True, True)
        result = self.install()
        self.assertEqual(result.outcome, "needs_attention")
        self.assertEqual(self.backend.replace_calls, [])


class RefusalTests(Base):
    """Refused before the first mutation: no transaction, no policy write, nothing changed."""

    def assertRefusedUntouched(self, result, code):
        self.assertEqual((result.outcome, result.code), ("failed", code), (result.code, result.message))
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.calls, [])
        self.assertEqual(self.backend.replace_calls, [])
        self.assertEqual(self.backend.enable_calls, [])
        self.assertIsNone(self.journal())

    def test_a_non_replaceable_add_on_is_refused(self):
        self.install_old(dep="0.5.0")
        self.backend.not_replaceable.add(DEP)
        self.assertRefusedUntouched(self.install(), "REPLACEMENT_NOT_PERMITTED")

    def test_an_unmanaged_add_on_that_needs_the_installed_version_blocks_a_downgrade(self):
        self.install_old(dep="3.0.0")
        self.backend.dependents[DEP] = (InstalledDependent(OTHER, True, "3.0.0"),)
        self.assertRefusedUntouched(self.install(), "REPLACEMENT_BREAKS_DEPENDENT")

    def test_facts_that_cannot_be_read_never_permit_a_replacement(self):
        self.install_old(dep="0.5.0")
        with patch.object(self.backend, "replacement_facts", return_value=None):
            self.assertRefusedUntouched(self.install(), "REPLACEMENT_NOT_PERMITTED")

    def test_a_version_that_cannot_be_journalled_is_refused_before_anything_changes(self):
        self.backend.installed[DEP] = FrozenInstalledAddon(DEP, "0.5.0 beta\n../x", True)
        self.assertRefusedUntouched(self.install(), "REPLACEMENT_NOT_PERMITTED")

    def test_a_backend_without_replacement_support_refuses(self):
        self.install_old(dep="0.5.0")
        from resources.lib.frozen_install import FrozenArtifactBackend
        with patch.object(self.backend, "replacement_facts", FrozenArtifactBackend.replacement_facts.__get__(self.backend)):
            self.assertRefusedUntouched(self.install(), "REPLACEMENT_NOT_PERMITTED")


class FailureAndRollbackTests(Base):
    def test_a_failed_swap_restores_everything_changed_so_far_and_says_so(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.fail_swap[APP] = RuntimeError("disk full")      # dep swaps fine, app fails
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"))
        self.assertEqual(self.versions(), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertEqual(self.backend.artifacts[DEP], OLD_BYTES[DEP])        # the previous files are back
        self.assertTrue(all(self.backend.installed[a].enabled for a in (DEP, APP)))   # enabled state restored
        self.assertIsNone(self.journal())
        self.assertEqual(self.backend.kept, {})
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.NEEDS_ATTENTION)

    def test_a_replacement_that_does_not_verify_is_rolled_back(self):
        self.install_old(dep="0.5.0")
        original = self.backend.swap_exact

        def wrong_version(entry, data, root):
            original(entry, data, root)
            return FrozenInstalledAddon(entry.addon_id, "9.9.9", True)      # Kodi registered something else

        with patch.object(self.backend, "swap_exact", wrong_version):
            result = self.install()
        self.assertEqual(result.code, "REPLACEMENT_FAILED_ROLLED_BACK")
        self.assertEqual(self.versions()[DEP], "0.5.0")
        self.assertEqual(self.backend.artifacts[DEP], OLD_BYTES[DEP])

    def test_an_add_on_that_will_not_stop_is_not_replaced(self):
        self.install_old(dep="0.5.0")
        original = self.backend.set_addon_enabled

        def refuse(addon_id, enabled):
            if addon_id == DEP and enabled is False:
                return self.backend.installed[DEP]                   # still enabled
            return original(addon_id, enabled)

        with patch.object(self.backend, "set_addon_enabled", refuse):
            result = self.install()
        self.assertEqual(result.code, "REPLACEMENT_FAILED_ROLLED_BACK")
        self.assertEqual(self.backend.replace_calls, [])
        self.assertEqual(self.versions()[DEP], "0.5.0")

    def test_a_failed_rollback_keeps_the_journal_and_kept_copies_as_evidence(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.fail_swap[APP] = RuntimeError("disk full")
        self.backend.fail_restore[DEP] = RuntimeError("cannot restore")
        result = self.install()
        self.assertEqual(result.code, "REPLACEMENT_ROLLBACK_INCOMPLETE")
        record = self.journal()
        self.assertIsNotNone(record)
        self.assertEqual({e.addon_id for e in record.entries}, {DEP, APP})
        self.assertIn(record.entry(DEP).token, self.backend.kept)               # the old copy is still there
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)     # still protected

    def test_abandon_finishes_a_rollback_that_could_not_complete(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.fail_swap[APP] = RuntimeError("disk full")
        self.backend.fail_restore[DEP] = RuntimeError("cannot restore")
        self.install()
        coordinator = self.coordinator()
        refused = coordinator.abandon()
        self.assertEqual((refused.outcome, refused.code), ("needs_attention", "REPLACEMENT_ROLLBACK_INCOMPLETE"))
        self.assertIsNotNone(self.journal())                                     # still the evidence
        self.backend.fail_restore.clear()
        done = self.coordinator().abandon()
        self.assertEqual(done.outcome, "complete")
        self.assertIn("previous versions", done.message)
        self.assertEqual(self.versions(), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertEqual(self.backend.artifacts[DEP], OLD_BYTES[DEP])
        self.assertIsNone(self.journal())
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_a_later_failure_leaves_the_replaced_versions_and_abandon_restores_the_previous_ones(self):
        self.install_old(dep="0.5.0", app="2.0.0")

        result = self.install(self.failing_configuration())
        self.assertEqual(result.outcome, "needs_attention")
        self.assertEqual(self.versions(DEP, APP), {DEP: "1.0.0", APP: "1.0.0"})   # the saved versions are in place
        self.assertIsNotNone(self.journal())                                     # not committed: still undoable
        done = self.coordinator().abandon()
        self.assertEqual(done.outcome, "complete")
        self.assertEqual(self.versions(DEP, APP), {DEP: "0.5.0", APP: "2.0.0"})   # replaced ones are restored ...
        self.assertEqual(self.versions(SKIN), {SKIN: "1.0.0"})                      # ... what was newly installed stays
        self.assertEqual(self.backend.artifacts[APP], OLD_BYTES[APP])
        self.assertIsNone(self.journal())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def failing_configuration(self):
        def failing_runner(request, **kwargs):
            raise RuntimeError("configuration failed")
        coordinator = self.coordinator()
        coordinator.configuration_runner = failing_runner
        return coordinator

    def test_abandon_without_any_replacement_behaves_as_before(self):
        self.backend.installed[DEP] = FrozenInstalledAddon(DEP, "1.0.0", True, True)     # broken: needs attention
        self.assertEqual(self.install().outcome, "needs_attention")
        done = self.coordinator().abandon()
        self.assertEqual((done.outcome, done.message),
                         ("complete", "frozen installation explicitly abandoned; software was not rolled back"))


class InterruptedOperationTests(Base):
    backend_class = DyingBackend

    def test_a_process_death_mid_operation_is_recovered_by_a_fresh_process(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.die_after = DEP                                  # dies after the first swap, before the second
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        # What a new Kodi session finds: an unfinished transaction, a journal, one add-on already replaced.
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.INSTALLING_SOFTWARE)
        record = self.journal()
        self.assertEqual(record.entry(DEP).state, ReplacementState.SWAPPING)
        self.assertEqual(record.entry(APP).state, ReplacementState.PLANNED)
        self.assertEqual(self.versions()[DEP], "1.0.0")
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)
        self.backend.die_after = None
        fresh = FrozenInstallStore(self.root / "profile")
        coordinator = FrozenInstallCoordinator(
            store=fresh, artifact_store=self.artifacts, policy_backend=self.policy, installer=self.backend,
            session_id_provider=lambda: SESSION_B)
        done = coordinator.abandon()
        self.assertEqual(done.outcome, "complete", (done.code, done.message))
        self.assertEqual(self.versions(), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertEqual(self.backend.artifacts[DEP], OLD_BYTES[DEP])
        self.assertTrue(all(self.backend.installed[a].enabled for a in (DEP, APP)))   # stopped add-ons are back on
        self.assertIsNone(self.journal())
        self.assertIsNone(fresh.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)
        self.assertEqual(self.backend.kept, {})

    def crash(self):
        self.install_old(dep="0.5.0", app="2.0.0")
        self.backend.die_after = DEP
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        self.backend.die_after = None

    def startup(self, session=SESSION_B):
        status = StartupStatus(StartupClassification.NO_TRANSACTION)
        return run_frozen_install_startup(
            bm020_status=status, store=FrozenInstallStore(self.root / "profile"), artifact_store=self.artifacts,
            policy_backend=self.policy, installer=self.backend, registry_backend=InMemoryRegistryBackend(self.backend),
            manifest_loader=lambda _path: self.manifest, session_id_provider=lambda: session)

    def test_the_next_startup_restores_the_replaced_add_ons_by_itself_then_waits_for_an_explicit_abandon(self):
        self.crash()
        result = self.startup()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_RECOVERED_AFTER_INTERRUPTION"),
                         (result.code, result.message))
        self.assertEqual(self.versions(), {DEP: "0.5.0", APP: "2.0.0"})
        self.assertEqual(self.backend.artifacts[DEP], OLD_BYTES[DEP])
        self.assertTrue(all(self.backend.installed[a].enabled for a in (DEP, APP)))
        self.assertIsNone(self.journal())
        self.assertEqual(self.backend.kept, {})
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.NEEDS_ATTENTION)
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)       # quarantine stays until abandon
        again = self.startup()                                                     # idempotent: nothing more to do
        self.assertEqual(again.outcome, "needs_attention")
        self.assertEqual(self.backend.replace_calls, [(DEP, "0.5.0", "1.0.0")])
        done = self.coordinator(session=SESSION_B).abandon()
        self.assertEqual(done.outcome, "complete")
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_a_restore_that_fails_at_startup_keeps_every_kept_copy(self):
        self.crash()
        self.backend.fail_restore[DEP] = RuntimeError("cannot restore")
        result = self.startup()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_ROLLBACK_INCOMPLETE"))
        self.assertIsNotNone(self.journal())
        self.assertIn(self.journal().entry(DEP).token, self.backend.kept)

    def test_the_same_session_is_never_recovered_from_under_itself(self):
        self.crash()
        self.assertIsNone(self.coordinator(session=SESSION_A).recover_interrupted_replacements())
        self.assertEqual(self.versions(DEP), {DEP: "1.0.0"})                         # untouched
        self.assertIsNotNone(self.journal())

    def test_a_startup_with_nothing_to_recover_does_nothing(self):
        self.assertIsNone(self.coordinator(session=SESSION_B).recover_interrupted_replacements())
        self.install_old(dep="0.5.0")
        self.assertEqual(self.install().outcome, "complete")
        self.assertIsNone(self.coordinator(session=SESSION_B).recover_interrupted_replacements())

    def test_a_crash_leaves_the_next_install_blocked_until_the_operation_is_recovered(self):
        self.install_old(dep="0.5.0")
        self.backend.die_after = DEP
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        self.backend.die_after = None
        again = self.install()
        self.assertNotEqual(again.outcome, "complete")
        self.assertEqual(self.backend.replace_calls, [(DEP, "0.5.0", "1.0.0")])      # nothing further was changed


class ActiveSkinTests(Base):
    """The skin Kodi is showing is replaced last, never stopped, and configuration waits for a restart."""

    def setUp(self):
        super().setUp()
        self.backend.active_skin = SKIN

    def test_the_active_skin_is_replaced_without_being_stopped_and_a_restart_is_required_before_configuration(self):
        self.install_old(dep="0.5.0", skin="0.9.0")
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("awaiting_restart", "REPLACEMENT_RESTART_REQUIRED"),
                         (result.code, result.message))
        self.assertEqual(self.versions()[SKIN], "1.0.0")
        self.assertEqual([c[0] for c in self.backend.replace_calls], [DEP, SKIN])      # skin last
        self.assertNotIn(SKIN, [a for a, _ in self.backend.enable_calls])               # never stopped
        self.assertEqual(self.configured, [])                                           # no configuration yet
        transaction = self.store.inspect()
        self.assertEqual((transaction.phase, transaction.lifecycle_stage),
                         (FrozenInstallPhase.AWAITING_RESTART, FrozenLifecycleStage.REPLACEMENT_AWAITING_RESTART))
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NEVER_CHECK)            # protected across the restart
        self.assertIsNotNone(self.journal())                                            # still undoable until verified

    def test_the_same_session_cannot_continue(self):
        self.install_old(skin="0.9.0")
        self.install()
        again = self.install()
        self.assertEqual((again.outcome, again.code), ("awaiting_restart", "SAME_SESSION"))
        self.assertEqual(self.configured, [])
        self.assertEqual(len(self.backend.replace_calls), 1)

    def test_a_new_session_configures_verifies_and_commits(self):
        self.install_old(skin="0.9.0")
        self.install()
        resumed = self.coordinator(session=SESSION_B)
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            result = resumed.resume_after_restart(current_session_id=SESSION_B)
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertEqual(len(self.configured), 1)                                       # configuration ran once, now
        self.assertEqual(len(self.backend.replace_calls), 1)                             # nothing replaced twice
        self.assertCommitted()

    def test_the_startup_service_continues_the_operation_without_a_restart_transaction(self):
        self.install_old(skin="0.9.0")
        self.install()
        status = StartupStatus(StartupClassification.NO_TRANSACTION)
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            result = run_frozen_install_startup(
                bm020_status=status, store=self.store, artifact_store=self.artifacts, policy_backend=self.policy,
                installer=self.backend, registry_backend=InMemoryRegistryBackend(self.backend),
                manifest_loader=lambda _path: self.manifest, session_id_provider=lambda: SESSION_B,
                configuration_runner=self.runner)
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertCommitted()

    def test_the_restart_action_may_be_offered_for_this_boundary(self):
        self.install_old(skin="0.9.0")
        self.install()
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            self.assertTrue(self.coordinator().restart_hold_requirement_satisfied(self.store.inspect()))

    def test_abandoning_the_boundary_restores_the_previous_skin_version(self):
        self.install_old(dep="0.5.0", skin="0.9.0")
        self.install()
        done = self.coordinator().abandon()
        self.assertEqual(done.outcome, "complete", (done.code, done.message))
        self.assertEqual(self.versions(DEP, SKIN), {DEP: "0.5.0", SKIN: "0.9.0"})
        self.assertEqual(self.backend.artifacts[SKIN], OLD_BYTES[SKIN])
        self.assertIsNone(self.store.inspect())

    def test_a_skin_that_is_not_active_is_replaced_like_any_other_add_on(self):
        self.backend.active_skin = "skin.estuary"
        self.install_old(skin="0.9.0")
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertIn((SKIN, False), self.backend.enable_calls)                          # stopped, replaced, started
        self.assertEqual(self.versions()[SKIN], "1.0.0")


class HeldAddOnTests(Base):
    """An add-on held disabled by the private-resource lifecycle is replaced but never started by the replacement."""

    def test_a_held_add_on_is_replaced_and_left_disabled(self):
        self.install_old(app="2.0.0")
        from resources.lib.frozen_install import validate_frozen_install_plan
        from resources.lib.frozen_resolution import default_exact_record
        plan = validate_frozen_install_plan(self.manifest, self.artifacts, ())
        records = {n.addon_id: default_exact_record(n) for n in plan.executable_install_order}
        coordinator = self.coordinator()
        transaction = SimpleNamespace(transaction_id="22222222-2222-4222-8222-222222222222")
        restart = coordinator._replace_installed_versions(transaction, plan, records, (APP,))
        self.assertFalse(restart)
        self.assertEqual(self.backend.installed[APP].version, "1.0.0")
        self.assertFalse(self.backend.installed[APP].enabled)                            # held: not started
        self.assertNotIn((APP, True), self.backend.enable_calls)

    def test_a_journal_from_another_operation_is_never_reused_or_discarded_while_it_still_matters(self):
        self.install_old(dep="0.5.0")
        from resources.lib.addon_replacement import ReplacementEntry, ReplacementRecord
        from resources.lib.frozen_install import validate_frozen_install_plan
        from resources.lib.frozen_resolution import default_exact_record
        stale = ReplacementRecord("33333333-3333-4333-8333-333333333333", (
            ReplacementEntry(OTHER, "1.0.0", "2.0.0", "a" * 64, ReplacementEntry.new_token(), True,
                             state=ReplacementState.SWAPPED),))
        ReplacementJournal(self.store.root).save(stale)
        plan = validate_frozen_install_plan(self.manifest, self.artifacts, ())
        records = {n.addon_id: default_exact_record(n) for n in plan.executable_install_order}
        transaction = SimpleNamespace(transaction_id="22222222-2222-4222-8222-222222222222")
        with self.assertRaises(Exception):
            self.coordinator()._replace_installed_versions(transaction, plan, records, ())
        self.assertEqual(self.journal(), stale)                                           # untouched evidence
        self.assertEqual(self.backend.replace_calls, [])


if __name__ == "__main__":
    unittest.main()
