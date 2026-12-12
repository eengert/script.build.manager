"""D-054 end to end on real directories: the production runtime backend and coordinator against a disk-backed
model of Kodi 21.3 (``tests/kodi_native_model.py``: asynchronous ``UpdateLocalAddons``, recursive enabling, the
real JSON-RPC dependency shape). No real Kodi."""
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from resources.lib import frozen_install
from resources.lib.addon_replacement import ReplacementJournal
from resources.lib.artifacts import ArtifactStore
from resources.lib.frozen import (
    AddonCaptureNode, CaptureStatus, DependencyEdge, FrozenBuildManifest, ProvenanceStatus,
)
from resources.lib.frozen_install import (
    FrozenInstallCoordinator, FrozenInstallPhase, FrozenInstallStore, FrozenLifecycleStage,
    KodiRuntimeFrozenArtifactBackend,
)
from resources.lib.update_guard import AddonUpdatePolicy
from resources.lib.frozen_install import FrozenInstalledAddon
from tests.builtin_evidence import SyntheticBuiltinBackend, close_python
from tests.kodi_native_model import NativeKodi
from tests.test_frozen_install import FakePolicy, SESSION_A, SESSION_B, _zip
from tests.test_frozen_replacement import APP, DEP, OTHER, SKIN

SAVED = "1.0.0"
INCOMPATIBLE_IMPORT = ("script.module.bm054.unavailable", "1.0.0")


class RuntimeBackend(KodiRuntimeFrozenArtifactBackend):
    """The production runtime backend, with only the native proof of Kodi's own add-ons (``xbmc.python``) supplied
    by the same explicit stand-in the other lifecycle tests use. Everything D-054 adds is the production code."""

    def __init__(self):
        super().__init__()
        self.installed = {}
        self.builtin_state = {"xbmc.python": FrozenInstalledAddon("xbmc.python", "3.0.1", True),
                              "xbmc.core": FrozenInstalledAddon("xbmc.core", "0.1.0", True)}
        self.builtin_abis = {"xbmc.python": "3.0.0", "xbmc.core": "0.1.0"}
        self.builtin_checks = []

    read_verified_builtin_metadata = SyntheticBuiltinBackend.read_verified_builtin_metadata
    verify_builtin_requirement = SyntheticBuiltinBackend.verify_builtin_requirement


def extract(root, addon_id, version, requires=(), extra=None):
    data = _zip(addon_id, version, requires=requires)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(root)
    for name, content in (extra or {}).items():
        path = Path(root) / addon_id / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def snapshot(path):
    path = Path(path)
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


class KodiBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home, self.application = self.root / "home" / "addons", self.root / "app" / "addons"
        self.profile = self.root / "home" / "userdata" / "addon_data" / "script.build.manager"
        for path in (self.home, self.application, self.profile):
            path.mkdir(parents=True)
        self.data = self.root / "home" / "userdata" / "addon_data"
        self.artifacts = ArtifactStore(self.profile / "frozen-artifacts")
        self.store = FrozenInstallStore(self.profile)
        self.policy = FakePolicy(AddonUpdatePolicy.NOTIFY_ONLY)
        self.configured = []
        self.saved_abi = {}              # saved package -> its <backwards-compatibility abi> (set before build_manifest)
        self.build_manifest()

    def start_kodi(self):
        self.kodi = NativeKodi(self.home, self.application, self.profile)
        modules = {"xbmc": SimpleNamespace(executeJSONRPC=self.kodi.executeJSONRPC,
                                           executebuiltin=self.kodi.executebuiltin, log=lambda *a, **k: None,
                                           sleep=lambda *_: None,
                                           LOGINFO=1),
                   "xbmcvfs": SimpleNamespace(translatePath=self.kodi.translate)}
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("_WAIT_TIMEOUT", 0.4), ("_WAIT_INTERVAL", 0.02)):
            wait = patch.object(KodiRuntimeFrozenArtifactBackend, name, value)
            wait.start()
            self.addCleanup(wait.stop)
        self.backend = RuntimeBackend()
        self.addCleanup(self.backend.close)

    def build_manifest(self):
        requires = {DEP: (), APP: ((DEP, "1.0.0"),), SKIN: ()}
        self.saved = {}
        metas = {}
        for addon_id in (DEP, APP, SKIN):
            data = _zip(addon_id, SAVED, requires=requires[addon_id], abi=self.saved_abi.get(addon_id))
            metas[addon_id] = self.artifacts.import_zip(data, expected_addon_id=addon_id, expected_version=SAVED,
                                                        source="test")
            self.saved[addon_id] = data
        nodes = [
            AddonCaptureNode(DEP, SAVED, "xbmc.python.pluginsource", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[DEP]),
            AddonCaptureNode(APP, SAVED, "xbmc.python.pluginsource", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[APP], dependency_edges=(DependencyEdge(DEP, "1.0.0", False, (APP,)),)),
            AddonCaptureNode(SKIN, SAVED, "xbmc.python.pluginsource", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[SKIN]),
            AddonCaptureNode("xbmc.python", "3.0.1", "system", True, ProvenanceStatus.UNKNOWN, system=True),
        ]
        self.manifest = close_python(FrozenBuildManifest(
            schema_version=1, build_id="bm054-kodi", name="D-054 Kodi fixture", created_at="2026-12-11T00:00:00Z",
            kodi_version="21.3", platform="macos", capture_status=CaptureStatus.COMPLETE, addons=tuple(nodes)))

    def lay_down(self, addon_id, version, **kwargs):
        requires = {APP: ((DEP, "1.0.0"),)}.get(addon_id, ())
        if addon_id in (APP, DEP, SKIN) and version != SAVED:
            # Replacement safety tests need an actual incompatibility under D-055.
            requires += (INCOMPATIBLE_IMPORT,)
        extract(self.home, addon_id, version, requires=requires, extra={"resources/lib/old_only.py": b"" + (
            ("old %s %s\n" % (addon_id, version)).encode())} | kwargs.get("extra", {}))
        # The add-on's own settings and data (in ``userdata/addon_data``) are never part of a replacement.
        (self.data / addon_id).mkdir(parents=True, exist_ok=True)
        (self.data / addon_id / "settings.xml").write_bytes(("<settings>%s user</settings>" % addon_id).encode())

    def coordinator(self, session=SESSION_A, **kwargs):
        def runner(request, **kw):
            self.configured.append(request)
            return SimpleNamespace(outcome="complete",
                                   reconcile_result=SimpleNamespace(success=True, action_results=()))
        return FrozenInstallCoordinator(
            store=self.store, artifact_store=self.artifacts, policy_backend=self.policy, installer=self.backend,
            session_id_provider=lambda: session, manifest_loader=lambda _p: self.manifest,
            configuration_runner=runner, **kwargs)

    def install(self, coordinator=None):
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            return (coordinator or self.coordinator()).install(
                self.manifest, manifest_path="/fixture.json", device_profile_id="test")

    def expected_tree(self, addon_id):
        out = io.BytesIO(self.saved[addon_id])
        with tempfile.TemporaryDirectory() as scratch, zipfile.ZipFile(out) as archive:
            archive.extractall(scratch)
            return snapshot(Path(scratch) / addon_id)

    def addons_directory(self):
        return sorted(p.name for p in self.home.iterdir())

    def user_data(self):
        return {a: snapshot(self.data / a) for a in (DEP, APP, SKIN, OTHER) if (self.data / a).exists()}


class ReplacementOnDisk(KodiBase):
    def test_upgrade_and_downgrade_replace_the_directories_with_exactly_the_saved_package(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        self.lay_down(OTHER, "7.7.7")                       # unmanaged
        before_other = snapshot(self.home / OTHER)
        before_user = self.user_data()
        self.start_kodi()
        self.kodi.disabled.discard(DEP)
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), self.expected_tree(addon_id), addon_id)
            self.assertEqual(self.kodi.registry[addon_id]["version"], SAVED)
            self.assertIn(addon_id, self.kodi.enabled)
        self.assertEqual(snapshot(self.home / OTHER), before_other)                   # unmanaged: untouched
        self.assertEqual(self.user_data(), before_user)                               # settings and data: untouched
        self.assertNotIn("UpdateLocalAddons", [])                                    # (registry refreshed below)
        self.assertGreaterEqual(self.kodi.builtins.count("UpdateLocalAddons"), 2)
        self.assertEqual([n for n in self.addons_directory() if n.startswith(".")], [])
        self.assertFalse((self.profile / "replaced").exists() and any((self.profile / "replaced").iterdir()))
        self.assertIsNone(ReplacementJournal(self.profile).load())
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_a_registry_that_never_shows_the_new_version_rolls_back_to_the_original_files(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        before = {a: snapshot(self.home / a) for a in (DEP, APP)}
        self.start_kodi()
        self.kodi.drop_refresh = True                       # the refresh message is never processed
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"),
                         (result.code, result.message))
        self.kodi.drop_refresh = False
        self.kodi.find_addons()
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), before[addon_id], addon_id)   # byte for byte
            self.assertEqual(self.kodi.registry[addon_id]["version"], {"0.5.0": "0.5.0"}.get(
                self.kodi.registry[addon_id]["version"], "2.0.0"))
        self.assertEqual(self.kodi.registry[DEP]["version"], "0.5.0")
        self.assertEqual(self.kodi.registry[APP]["version"], "2.0.0")
        self.assertEqual([n for n in self.addons_directory() if n.startswith(".")], [])
        self.assertIsNone(ReplacementJournal(self.profile).load())

    def test_process_death_mid_operation_is_recovered_by_abandon_in_a_new_process(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        before = {a: snapshot(self.home / a) for a in (DEP, APP)}
        self.start_kodi()
        refreshes = []

        def die_on_the_second_swap(kodi):
            refreshes.append(1)
            if len(refreshes) == 2:                          # dependency verified; app directory swapped, unverified
                raise KeyboardInterrupt("process died")

        self.kodi.on_refresh = die_on_the_second_swap
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        self.assertEqual(snapshot(self.home / APP), self.expected_tree(APP))        # half done, as after a crash
        self.assertEqual(self.store.inspect().phase, FrozenInstallPhase.INSTALLING_SOFTWARE)
        self.kodi.on_refresh = None
        # A new session: new store object, new backend, same disk.
        self.backend.close()
        self.backend = RuntimeBackend()
        self.addCleanup(self.backend.close)
        fresh_store = FrozenInstallStore(self.profile)
        done = FrozenInstallCoordinator(
            store=fresh_store, artifact_store=self.artifacts, policy_backend=self.policy, installer=self.backend,
            session_id_provider=lambda: SESSION_B).abandon()
        self.assertEqual(done.outcome, "complete", (done.code, done.message))
        self.kodi.find_addons()
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), before[addon_id], addon_id)
        self.assertEqual((self.kodi.registry[DEP]["version"], self.kodi.registry[APP]["version"]), ("0.5.0", "2.0.0"))
        self.assertEqual([n for n in self.addons_directory() if n.startswith(".")], [])
        self.assertIsNone(fresh_store.inspect())
        self.assertEqual(self.policy.policy, AddonUpdatePolicy.NOTIFY_ONLY)

    def test_the_next_startup_restores_the_directories_of_an_interrupted_operation(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        before = {a: snapshot(self.home / a) for a in (DEP, APP)}
        self.start_kodi()
        refreshes = []

        def die_on_the_second_swap(kodi):
            refreshes.append(1)
            if len(refreshes) == 2:
                raise KeyboardInterrupt("process died")

        self.kodi.on_refresh = die_on_the_second_swap
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        self.kodi.on_refresh = None
        from resources.lib.startup import StartupClassification, StartupStatus
        result = frozen_install.run_frozen_install_startup(
            bm020_status=StartupStatus(StartupClassification.NO_TRANSACTION), store=FrozenInstallStore(self.profile),
            artifact_store=self.artifacts, policy_backend=self.policy, installer=self.backend,
            manifest_loader=lambda _p: self.manifest, session_id_provider=lambda: SESSION_B)
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_RECOVERED_AFTER_INTERRUPTION"),
                         (result.code, result.message))
        self.kodi.find_addons()
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), before[addon_id], addon_id)
        self.assertEqual([n for n in self.addons_directory() if n.startswith(".")], [])
        self.assertIsNone(ReplacementJournal(self.profile).load())
        self.assertFalse((self.profile / "replaced").exists() and any((self.profile / "replaced").iterdir()))

    def test_a_platform_provided_add_on_is_never_replaced(self):
        extract(self.application, DEP, "0.5.0")             # Kodi itself ships this one; nothing in the home folder
        before = snapshot(self.application / DEP)
        self.start_kodi()
        result = self.install()
        self.assertNotEqual(result.outcome, "complete")
        self.assertEqual(snapshot(self.application / DEP), before)
        self.assertFalse((self.home / DEP).exists())
        self.assertEqual(self.kodi.builtins, [])             # nothing was even refreshed

    def test_a_symlinked_add_on_directory_is_never_swapped(self):
        elsewhere = self.root / "elsewhere"
        extract(elsewhere, DEP, "0.5.0")
        (self.home / DEP).symlink_to(elsewhere / DEP)
        before = snapshot(elsewhere / DEP)
        self.start_kodi()
        result = self.install()
        self.assertNotEqual(result.outcome, "complete")
        self.assertTrue((self.home / DEP).is_symlink())
        self.assertEqual(snapshot(elsewhere / DEP), before)
        self.assertEqual(self.store.inspect(), None)         # refused before any transaction existed

    def test_an_unmanaged_add_on_that_needs_the_installed_version_blocks_the_downgrade(self):
        self.lay_down(DEP, "3.0.0")
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "3.0.0", False, "3.0.0"),))   # minversion 3.0.0
        before = snapshot(self.home / DEP)
        self.start_kodi()
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("failed", "REPLACEMENT_BREAKS_DEPENDENT"))
        self.assertEqual(snapshot(self.home / DEP), before)
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.calls, [])

    def test_the_active_skin_is_swapped_in_place_never_stopped_and_waits_for_a_restart(self):
        self.lay_down(SKIN, "0.9.0")
        self.lay_down(DEP, SAVED)
        self.lay_down(APP, SAVED)
        self.start_kodi()
        self.kodi.skin = SKIN
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("awaiting_restart", "REPLACEMENT_RESTART_REQUIRED"),
                         (result.code, result.message))
        self.assertEqual(snapshot(self.home / SKIN), self.expected_tree(SKIN))
        self.assertIn(SKIN, self.kodi.enabled)
        transaction = self.store.inspect()
        self.assertEqual(transaction.lifecycle_stage, FrozenLifecycleStage.REPLACEMENT_AWAITING_RESTART)
        self.assertEqual(self.configured, [])
        # New session: continue, configure, commit; the kept copy of the old skin is released only now.
        self.assertTrue(any((self.profile / "replaced").iterdir()))
        resumed = self.coordinator(session=SESSION_B)
        with patch.object(FrozenInstallCoordinator, "_configuration_profile", staticmethod(lambda *a: None)):
            final = resumed.resume_after_restart(current_session_id=SESSION_B)
        self.assertEqual(final.outcome, "complete", (final.code, final.message))
        self.assertEqual(len(self.configured), 1)
        self.assertFalse(any((self.profile / "replaced").iterdir()))
        self.assertIsNone(ReplacementJournal(self.profile).load())


HELD = "plugin.video.bm054.held"


class NativeRegistryTests(KodiBase):
    """Finding 1: ``UpdateLocalAddons`` is only posted; the registry catches up later. Waiting is not failing."""

    def test_a_slow_refresh_is_waited_for_during_replacement(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        self.kodi.refresh_delay = 6                       # six JSON-RPC calls pass before the rescan is processed
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertGreater(self.kodi.stale_reads, 0)      # the test really did see rows from before the rescan
        for addon_id in (DEP, APP):
            self.assertEqual(self.kodi.registry[addon_id]["version"], SAVED)
        self.assertEqual(self.kodi.refreshes, 1 + self.kodi.builtins.count("UpdateLocalAddons"))

    def test_a_slow_refresh_is_waited_for_during_rollback_too(self):
        """The registry has already caught up with the new dependency when the application's swap fails; undoing the
        dependency then meets a registry that still shows the new version until the posted rescan is processed."""
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        before = {a: snapshot(self.home / a) for a in (DEP, APP)}
        self.start_kodi()
        self.kodi.refresh_delay = 0
        real_swap = frozen_install.AddonSwapper.swap
        stale_before_rollback = []

        def swap(swapper, entry, data):
            if entry.addon_id == APP:
                self.assertEqual(self.kodi.registry[DEP]["version"], SAVED)          # the registry did catch up
                self.kodi.refresh_delay = 6                                            # ... but the rollback's will not
                stale_before_rollback.append(self.kodi.stale_reads)
                raise frozen_install.ReplacementStateUncertain("the second swap fails")
            return real_swap(swapper, entry, data)

        with patch.object(frozen_install.AddonSwapper, "swap", swap):
            result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"),
                         (result.code, result.message))
        self.assertGreater(self.kodi.stale_reads, stale_before_rollback[0])           # stale rows were answered
        self.kodi.settle()
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), before[addon_id], addon_id)
        self.assertEqual((self.kodi.registry[DEP]["version"], self.kodi.registry[APP]["version"]), ("0.5.0", "2.0.0"))
        self.assertEqual({DEP, APP} - self.kodi.enabled, set())                       # enabled state restored too
        self.assertIsNone(ReplacementJournal(self.profile).load())

    def test_a_restore_refreshes_even_when_the_files_were_already_back(self):
        """A crash after the directories were restored but before Kodi was told leaves the registry on the new copy;
        'unchanged on disk' must not skip the refresh."""
        from resources.lib.addon_replacement import AddonSwapper, ReplacementEntry
        self.lay_down(DEP, "0.5.0")
        self.start_kodi()
        entry = ReplacementEntry(DEP, "0.5.0", SAVED, "a" * 64, ReplacementEntry.new_token(), True)
        rollback = self.profile / "replaced"
        self.backend.swap_exact(entry, self.saved[DEP], rollback)
        self.kodi.settle()
        self.assertEqual(self.kodi.registry[DEP]["version"], SAVED)
        AddonSwapper(self.home, rollback).restore(entry)                              # files back, Kodi not told
        self.assertEqual(self.kodi.registry[DEP]["version"], SAVED)
        self.kodi.refresh_delay = 4
        restored = self.backend.restore_previous(entry, rollback)
        self.assertEqual(restored.version, "0.5.0")

    def test_a_registry_that_never_catches_up_still_fails_inside_the_one_deadline(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        self.kodi.drop_refresh = True
        started = __import__("time").monotonic()
        result = self.install()
        self.assertLess(__import__("time").monotonic() - started, 5 * KodiRuntimeFrozenArtifactBackend._WAIT_TIMEOUT + 5)
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"))

    def test_a_row_that_is_broken_is_not_a_healthy_registration(self):
        """Kodi 21.3 reports ``broken`` as ``false`` or as a description *string*."""
        self.lay_down(DEP, "0.5.0")
        self.start_kodi()
        self.assertFalse(self.backend.get_addon_details(DEP).broken)
        self.kodi.broken[DEP] = "Deprecated by its author"
        self.assertTrue(self.backend.get_addon_details(DEP).broken)
        self.kodi.broken[DEP] = ""                         # a broken add-on with an empty description is still broken
        self.assertTrue(self.backend.get_addon_details(DEP).broken)

    def test_a_replacement_that_registers_broken_is_rolled_back(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        before = {a: snapshot(self.home / a) for a in (DEP, APP)}
        self.start_kodi()
        refreshes = []

        def broken_on_the_first_rescan_only(kodi):
            refreshes.append(1)
            kodi.broken.clear()
            if len(refreshes) == 1:
                kodi.broken[DEP] = "marked broken by the repository"

        self.kodi.on_refresh = broken_on_the_first_rescan_only
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"),
                         (result.code, result.message))
        self.kodi.settle()
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), before[addon_id], addon_id)


class NativeSafetyTests(KodiBase):
    """Review findings on what a scan can see: a stage, a vanished name, a bundled duplicate, a capitalised version."""

    def watch_scans(self):
        listings = []
        real = self.kodi.find_addons

        def find(initial=False):
            listings.append(sorted(p.name for p in self.home.iterdir()))
            return real(initial)

        self.kodi.find_addons = find
        return listings

    def test_no_scan_ever_sees_a_stage_or_a_missing_add_on_during_replacement_or_rollback(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        listings = self.watch_scans()
        self.kodi.refresh_delay = 3
        real_swap = frozen_install.AddonSwapper.swap

        def swap(swapper, entry, data):
            if entry.addon_id == APP:
                raise frozen_install.ReplacementStateUncertain("the second swap fails")
            return real_swap(swapper, entry, data)

        with patch.object(frozen_install.AddonSwapper, "swap", swap):
            result = self.install()
        self.assertEqual(result.code, "REPLACEMENT_FAILED_ROLLED_BACK", (result.code, result.message))
        self.kodi.settle()
        self.assertTrue(listings)
        for names in listings:
            self.assertEqual(names, sorted([DEP, APP]), names)      # nothing hidden, nothing missing
        self.assertEqual(self.kodi.vanished, [])                    # SyncInstalled never saw an id disappear

    def test_a_completed_replacement_never_makes_kodi_forget_an_add_on(self):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        self.watch_scans()
        self.assertEqual(self.install().outcome, "complete")
        self.kodi.settle()
        self.assertEqual(self.kodi.vanished, [])

    def test_a_downgrade_below_a_copy_that_ships_inside_kodi_is_refused_not_timed_out(self):
        """Kodi keeps the HIGHER version of a duplicated id, so the saved (lower) version would never register."""
        extract(self.application, DEP, "2.0.0")
        self.lay_down(DEP, "3.0.0")
        before = snapshot(self.home / DEP)
        self.start_kodi()
        self.assertEqual(self.kodi.registry[DEP]["version"], "3.0.0")
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("failed", "REPLACEMENT_NOT_PERMITTED"),
                         (result.code, result.message))
        self.assertEqual(snapshot(self.home / DEP), before)
        self.assertIsNone(self.store.inspect())

    def test_the_model_keeps_the_higher_version_of_a_duplicated_id(self):
        extract(self.application, DEP, "2.0.0")
        self.lay_down(DEP, "1.0.0")
        self.start_kodi()
        self.assertEqual(self.kodi.registry[DEP]["version"], "2.0.0")

    def test_an_add_on_whose_version_has_capitals_is_replaced_though_kodi_reports_it_in_lower_case(self):
        self.lay_down(DEP, "0.5.0-Beta")
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        self.assertEqual(self.backend.get_addon_details(DEP).version, "0.5.0-beta")       # normalised by Kodi
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        self.assertEqual(self.kodi.registry[DEP]["version"], SAVED)


class NativeActivationTests(KodiBase):
    """Finding 2: Kodi's ``EnableAddon`` enables the whole dependency closure; holds must not be crossed."""

    def lay_hold_fixture(self):
        extract(self.home, HELD, "1.0.0")
        extract(self.home, OTHER, "1.0.0", requires=((HELD, "1.0.0"),))      # unmanaged U imports the held add-on
        # The OLD application imports U, so enabling it enables U and HELD.
        extract(self.home, APP, "2.0.0", requires=((DEP, "1.0.0"), (OTHER, "1.0.0")))
        self.lay_down(DEP, SAVED)

    def plan_and_records(self):
        from resources.lib.frozen_install import validate_frozen_install_plan
        from resources.lib.frozen_resolution import default_exact_record
        plan = validate_frozen_install_plan(self.manifest, self.artifacts, ())
        return plan, {n.addon_id: default_exact_record(n) for n in plan.executable_install_order}

    def transaction(self):
        return SimpleNamespace(transaction_id="22222222-2222-4222-8222-222222222222")

    def test_the_model_reproduces_kodis_recursive_enabling(self):
        self.lay_hold_fixture()
        self.start_kodi()
        self.kodi.disabled |= {HELD, OTHER, APP}
        self.backend.set_addon_enabled(APP, True)                    # the unguarded call D-054 used to make
        self.assertEqual(set(self.kodi.enabled_as_side_effect), {OTHER, HELD})

    def test_the_closure_is_read_from_kodis_own_account_of_the_installed_imports(self):
        self.lay_hold_fixture()
        self.start_kodi()
        self.assertEqual(self.backend.enable_closure(APP), {APP, DEP, OTHER, HELD})
        self.assertEqual(self.backend.enable_closure(HELD), {HELD})

    def test_a_start_that_would_enable_a_held_add_on_is_deferred_not_made(self):
        # The saved application imports the managed dependency, which is held; the application itself is not in the
        # hold list (a link through an unmanaged add-on would hide it from the plan-derived list).
        self.lay_down(DEP, SAVED)
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        self.kodi.disabled.add(DEP)                                  # held: disabled until the lifecycle releases it
        plan, records = self.plan_and_records()
        coordinator = self.coordinator()
        coordinator._replace_installed_versions(self.transaction(), plan, records, (DEP,))
        self.kodi.settle()
        self.assertEqual(self.kodi.registry[APP]["version"], SAVED)
        self.assertNotIn(DEP, self.kodi.enabled)                     # the hold was not crossed
        self.assertNotIn(APP, self.kodi.enabled)                     # so the application waits for final activation
        self.assertEqual(self.kodi.enabled_as_side_effect, [])

    def test_the_same_start_without_a_hold_enables_it(self):
        self.lay_down(DEP, SAVED)
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        plan, records = self.plan_and_records()
        self.coordinator()._replace_installed_versions(self.transaction(), plan, records, ())
        self.kodi.settle()
        self.assertIn(APP, self.kodi.enabled)

    def test_a_rollback_that_would_enable_a_held_add_on_restores_the_files_and_defers_the_enable(self):
        self.lay_hold_fixture()
        before = snapshot(self.home / APP)
        self.start_kodi()
        self.kodi.disabled |= {HELD, OTHER}                          # held, and the unmanaged add-on it hangs off
        plan, records = self.plan_and_records()
        coordinator = self.coordinator()
        real_swap = frozen_install.AddonSwapper.swap

        def swap(swapper, entry, data):
            if entry.addon_id == APP:
                raise frozen_install.ReplacementStateUncertain("fails after the stop")
            return real_swap(swapper, entry, data)

        with patch.object(frozen_install.AddonSwapper, "swap", swap):
            with self.assertRaises(frozen_install.FrozenInstallError) as caught:
                coordinator._replace_installed_versions(self.transaction(), plan, records, (HELD,))
        self.assertEqual(caught.exception.code, "REPLACEMENT_ACTIVATION_DEFERRED")
        self.kodi.settle()
        self.assertEqual(snapshot(self.home / APP), before)           # the old application is back, byte for byte
        self.assertNotIn(HELD, self.kodi.enabled)                    # the hold was not crossed
        self.assertNotIn(OTHER, self.kodi.enabled)
        self.assertNotIn(APP, self.kodi.enabled)                     # ... so it waits
        self.assertEqual(self.kodi.enabled_as_side_effect, [])
        journal = ReplacementJournal(self.profile).load()
        self.assertIsNotNone(journal)                                # the obligation is kept, not forgotten
        self.assertTrue(journal.entry(APP).was_enabled)
        # The hold ends: the same recovery now finishes the job and releases the evidence.
        outcome = coordinator._rollback_replacements(self.transaction().transaction_id, ())
        self.assertEqual(outcome, frozen_install._Rollback.PROVEN)
        self.kodi.settle()
        self.assertIn(APP, self.kodi.enabled)
        self.assertIsNone(ReplacementJournal(self.profile).load())
        self.assertFalse(any((self.profile / "replaced").iterdir()) if (self.profile / "replaced").exists() else False)

    def test_a_closure_that_cannot_be_established_means_no_enable_at_all(self):
        self.lay_down(DEP, SAVED)
        self.lay_down(APP, "2.0.0")
        self.start_kodi()
        plan, records = self.plan_and_records()
        with patch.object(self.backend, "enable_closure",
                          side_effect=frozen_install.FrozenInstallError("the inventory is incomplete")):
            with self.assertRaises(frozen_install.FrozenInstallError) as caught:
                self.coordinator()._replace_installed_versions(self.transaction(), plan, records, ())
        self.assertEqual(caught.exception.code, "REPLACEMENT_ROLLBACK_INCOMPLETE")   # the enable could not be proven safe
        enables = [p for m, p in self.kodi.rpc_log if m == "Addons.SetAddonEnabled" and p["enabled"]]
        self.assertEqual(enables, [])                                # not one enable was sent to Kodi
        self.assertEqual(self.kodi.enabled_as_side_effect, [])
        self.assertIsNotNone(ReplacementJournal(self.profile).load())   # the evidence stays


class NativeDependencyTests(KodiBase):
    """Finding 3: both ends of Kodi's interval, the saved package's ABI floor, and no silent gaps."""

    def test_the_lower_end_an_importers_minversion_blocks_a_downgrade(self):
        self.lay_down(DEP, "3.0.0")
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "9.0.0", False, "3.0.0"),))
        before = snapshot(self.home / DEP)
        self.start_kodi()
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("failed", "REPLACEMENT_BREAKS_DEPENDENT"))
        self.assertEqual(snapshot(self.home / DEP), before)
        self.assertIsNone(self.store.inspect())

    def test_the_upper_end_the_saved_abi_floor_blocks_an_importer_written_for_an_older_abi(self):
        self.saved_abi[DEP] = "1.0.0"                       # the saved package declares abi 1.0.0
        self.build_manifest()
        self.lay_down(DEP, "0.5.0")
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "0.9.0"),))       # written against 0.9.0 < floor 1.0.0
        before = snapshot(self.home / DEP)
        self.start_kodi()
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("failed", "REPLACEMENT_BREAKS_DEPENDENT"),
                         (result.code, result.message))
        self.assertEqual(snapshot(self.home / DEP), before)
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.policy.calls, [])

    def test_an_importer_written_for_the_floor_or_newer_is_compatible(self):
        self.saved_abi[DEP] = "1.0.0"
        self.build_manifest()
        self.lay_down(DEP, "0.5.0")
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "1.0.0"),))
        self.start_kodi()
        self.kodi.disabled.discard(OTHER)
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))

    def test_the_review_and_the_installer_use_the_same_rule(self):
        """The planner judges with the same function and the same Kodi facts, so what the review calls blocked the
        installer refuses, and what it calls fine the installer accepts."""
        from resources.lib.addon_replacement import assess_replacement, package_abi_floor
        self.saved_abi[DEP] = "1.0.0"
        self.build_manifest()
        self.lay_down(DEP, "0.5.0")
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "0.9.0"),))
        self.start_kodi()
        facts = self.backend.replacement_facts(DEP)
        self.assertEqual([(d.addon_id, d.min_version, d.version, d.optional) for d in facts.dependents],
                         [(OTHER, "0.0.0", "0.9.0", False)])           # Kodi's exact shape, with its 0.0.0 default
        floor = package_abi_floor(self.saved[DEP], DEP, SAVED)
        self.assertEqual(floor, "1.0.0")
        self.assertEqual(assess_replacement(DEP, SAVED, facts, (), abi_floor=floor), "replacement_breaks_dependent")

    def refuse_with_inventory(self, mutate):
        self.lay_down(DEP, "0.5.0")
        self.lay_down(APP, "2.0.0")
        before = {a: snapshot(self.home / a) for a in (DEP, APP)}
        self.start_kodi()
        real = self.kodi.executeJSONRPC

        def tampered(request):
            body = json.loads(request)
            answer = json.loads(real(request))
            if body["method"] == "Addons.GetAddons":
                mutate(answer["result"]["addons"])
            return json.dumps(answer)

        with patch.dict(sys.modules["xbmc"].__dict__, {"executeJSONRPC": tampered}):
            result = self.install()
        self.assertEqual((result.outcome, result.code), ("failed", "REPLACEMENT_NOT_PERMITTED"),
                         (result.code, result.message))
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), before[addon_id])
        self.assertIsNone(self.store.inspect())                   # refused before any transaction existed
        self.assertEqual(self.policy.calls, [])
        self.assertIsNone(ReplacementJournal(self.profile).load())

    def damage_bystander(self, mutate):
        """Tamper with the entry of the unmanaged bystander only: the replaced add-ons themselves stay well formed, so
        the refusal can only come from reading *other* add-ons' dependency information strictly."""
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "1.0.0"),))
        self.refuse_with_inventory(lambda addons: mutate(next(a for a in addons if a["addonid"] == OTHER)))

    def test_an_installed_add_on_whose_dependencies_are_not_reported_refuses_the_replacement(self):
        self.damage_bystander(lambda addon: addon.pop("dependencies"))

    def test_a_dependency_entry_missing_its_interval_refuses_the_replacement(self):
        def damage(addons):
            for addon in addons:
                for dep in addon.get("dependencies", ()):
                    dep.pop("minversion", None)                    # the pre-21 shape: no minversion at all
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "1.0.0"),))
        self.refuse_with_inventory(damage)

    def test_a_malformed_dependency_entry_refuses_the_replacement(self):
        self.damage_bystander(lambda addon: addon.__setitem__("dependencies", ["not an object"]))

    def test_a_non_list_dependency_field_refuses_the_replacement(self):
        self.damage_bystander(lambda addon: addon.__setitem__("dependencies", {"addonid": "x"}))

    def test_the_facts_are_re_read_from_kodi_right_before_the_first_change(self):
        """A dependent installed between the review and Apply is caught: the installer asks Kodi again."""
        self.lay_down(DEP, "3.0.0")
        self.start_kodi()
        real = self.backend.replacement_facts
        calls = []

        def appears_late(addon_id):
            calls.append(addon_id)
            if len(calls) == 3:                                    # after selection and preflight, before the first exchange
                extract(self.home, OTHER, "1.0.0", requires=((DEP, "9.0.0", False, "3.0.0"),))
                self.kodi.find_addons()
            return real(addon_id)

        with patch.object(self.backend, "replacement_facts", appears_late):
            result = self.install()
        self.assertEqual(result.outcome, "needs_attention", (result.code, result.message))
        self.assertEqual(result.code, "REPLACEMENT_BREAKS_DEPENDENT")
        self.assertEqual(frozen_install.AddonSwapper(self.home, self.profile / "replaced").installed_version(DEP),
                         "3.0.0")                                  # nothing was exchanged


if __name__ == "__main__":
    unittest.main()
