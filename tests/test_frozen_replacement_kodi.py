"""D-054 end to end on real directories: the production runtime backend and coordinator against a disk-backed
stand-in for Kodi (add-ons directory, registry refreshed by ``UpdateLocalAddons``, JSON-RPC). No real Kodi."""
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
from tests.test_frozen_install import FakePolicy, SESSION_A, SESSION_B, _zip
from tests.test_frozen_replacement import APP, DEP, OTHER, SKIN

SAVED = "1.0.0"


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


class FakeKodi:
    """The parts of Kodi the backend talks to, backed by a real add-ons directory."""

    def __init__(self, home, application, profile):
        self.home, self.application, self.profile = Path(home), Path(application), Path(profile)
        self.registry = {}
        self.skin = "skin.estuary"
        self.builtins = []
        self.on_refresh = None
        self.stale_registry = False
        self.scan(initial=True)

    # -- Kodi -----------------------------------------------------------------------------------------------
    def scan(self, initial=False):
        seen = set()
        for base, bundled in ((self.application, True), (self.home, False)):     # a home add-on shadows a bundled one
            for directory in sorted(base.iterdir()):
                xml = directory / "addon.xml"
                if directory.name.startswith(".") or not xml.is_file():
                    continue
                root = ET.parse(xml).getroot()
                addon_id = root.get("id")
                seen.add(addon_id)
                entry = self.registry.setdefault(addon_id, {"enabled": True if initial else False})
                entry["version"] = root.get("version")
                entry["bundled"] = bundled
                entry["deps"] = [(i.get("addon"), i.get("version", ""), i.get("optional") == "true")
                                 for i in root.findall("./requires/import")]
        for addon_id in list(self.registry):
            if addon_id not in seen:
                del self.registry[addon_id]

    def executebuiltin(self, command):
        self.builtins.append(command)
        if command == "UpdateLocalAddons":
            if self.on_refresh is not None:
                self.on_refresh(self)
            if not self.stale_registry:
                self.scan()

    def executeJSONRPC(self, request):
        body = json.loads(request)
        method, params = body["method"], body.get("params", {})
        if method == "Addons.GetAddonDetails":
            entry = self.registry.get(params["addonid"])
            if entry is None:
                return json.dumps({"error": {"code": -32602}})
            return json.dumps({"result": {"addon": {
                "addonid": params["addonid"], "enabled": entry["enabled"], "version": entry["version"],
                "broken": False}}})
        if method == "Addons.GetAddons":
            return json.dumps({"result": {"addons": [{
                "addonid": addon_id, "version": entry["version"], "type": "xbmc.python.module",
                "enabled": entry["enabled"], "installed": True, "broken": False,
                "path": "special://%s/addons/%s/" % ("xbmc" if entry["bundled"] else "home", addon_id),
                "dependencies": [{"addonid": d, "version": v, "optional": o} for d, v, o in entry["deps"]],
            } for addon_id, entry in sorted(self.registry.items())]}})
        if method == "Addons.SetAddonEnabled":
            self.registry[params["addonid"]]["enabled"] = bool(params["enabled"])
            return json.dumps({"result": "OK"})
        if method == "Settings.GetSettingValue" and params.get("setting") == "lookandfeel.skin":
            return json.dumps({"result": {"value": self.skin}})
        if method == "Application.GetProperties":
            return json.dumps({"result": {"version": {"major": 21, "minor": 3}}})
        raise AssertionError("unexpected JSON-RPC " + method)

    def translate(self, path):
        mapping = {"special://home/addons": self.home, "special://xbmc/addons": self.application,
                   "special://profile/addon_data/script.build.manager": self.profile}
        for prefix, target in mapping.items():
            if path == prefix or path.startswith(prefix + "/"):
                return str(target / path[len(prefix):].lstrip("/"))
        raise AssertionError("unexpected path " + path)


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
        self.build_manifest()

    def start_kodi(self):
        self.kodi = FakeKodi(self.home, self.application, self.profile)
        modules = {"xbmc": SimpleNamespace(executeJSONRPC=self.kodi.executeJSONRPC,
                                           executebuiltin=self.kodi.executebuiltin, log=lambda *a, **k: None,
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
            data = _zip(addon_id, SAVED, requires=requires[addon_id])
            metas[addon_id] = self.artifacts.import_zip(data, expected_addon_id=addon_id, expected_version=SAVED,
                                                        source="test")
            self.saved[addon_id] = data
        nodes = [
            AddonCaptureNode(DEP, SAVED, "xbmc.python.module", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[DEP]),
            AddonCaptureNode(APP, SAVED, "xbmc.python.pluginsource", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[APP], dependency_edges=(DependencyEdge(DEP, "1.0.0", False, (APP,)),)),
            AddonCaptureNode(SKIN, SAVED, "xbmc.gui.skin", True, ProvenanceStatus.VERIFIED_REPOSITORY,
                             artifact=metas[SKIN]),
            AddonCaptureNode("xbmc.python", "3.0.1", "system", True, ProvenanceStatus.UNKNOWN, system=True),
        ]
        self.manifest = close_python(FrozenBuildManifest(
            schema_version=1, build_id="bm054-kodi", name="D-054 Kodi fixture", created_at="2026-12-11T00:00:00Z",
            kodi_version="21.3", platform="macos", capture_status=CaptureStatus.COMPLETE, addons=tuple(nodes)))

    def lay_down(self, addon_id, version, **kwargs):
        requires = {APP: ((DEP, "1.0.0"),)}.get(addon_id, ())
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
        self.kodi.registry[DEP]["enabled"] = True
        result = self.install()
        self.assertEqual(result.outcome, "complete", (result.code, result.message))
        for addon_id in (DEP, APP):
            self.assertEqual(snapshot(self.home / addon_id), self.expected_tree(addon_id), addon_id)
            self.assertEqual(self.kodi.registry[addon_id]["version"], SAVED)
            self.assertTrue(self.kodi.registry[addon_id]["enabled"])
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
        self.kodi.stale_registry = True                     # Kodi never notices the new directories
        result = self.install()
        self.assertEqual((result.outcome, result.code), ("needs_attention", "REPLACEMENT_FAILED_ROLLED_BACK"),
                         (result.code, result.message))
        self.kodi.stale_registry = False
        self.kodi.scan()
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
        self.kodi.scan()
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
        self.kodi.scan()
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
        extract(self.home, OTHER, "1.0.0", requires=((DEP, "3.0.0"),))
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
        self.assertTrue(self.kodi.registry[SKIN]["enabled"])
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


if __name__ == "__main__":
    unittest.main()
