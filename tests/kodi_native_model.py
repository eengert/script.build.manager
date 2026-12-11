"""A disk-backed stand-in for the parts of Kodi 21.3 that D-054 depends on, written from the real sources.

Contracts reproduced here (xbmc tag ``21.3-Omega``), because simplified mocks hid them from the first D-054 review:

* ``UpdateLocalAddons`` is a builtin; Python's ``xbmc.executebuiltin(cmd)`` only *posts* it (``wait`` defaults to
  false), and ``CAddonMgr::FindAddons()`` runs later on the application thread. Until then
  ``Addons.GetAddonDetails`` keeps answering from the previous registry (a stale row is normal, not a failure).
  ``refresh_delay`` is the number of JSON-RPC calls that pass before a posted refresh is processed.
* ``FindAddons`` replaces the registry from the directories (``special://xbmc/addons`` then ``special://home/addons``;
  for a duplicated id the HIGHER version wins, an equal one goes to the later directory) and keeps the disabled-set
  (the add-on database), keyed by add-on id. (``SyncInstalled`` forgets an id it does not find during a scan: modelled
  by ``vanished``.)
* ``Addons.SetAddonEnabled(enabled=true)`` is ``CAddonMgr::EnableAddon``: ``ResolveDependencies`` walks every
  non-optional ``<import>`` of every installed add-on, then ``EnableSingle`` runs on each in reverse order, so a
  dependency is enabled as a side effect. ``EnableSingle`` refuses (silently, ``EnableAddon`` still answers OK) an
  add-on whose ``xbmc.*``/``kodi.*`` imports are not ``MeetsVersion``. Disabling is ``DisableAddon``: only that
  add-on, never one Kodi requires.
* ``Addons.GetAddons`` ``dependencies`` carry ``addonid``, ``minversion``, ``version``, ``optional`` (strings are
  ``CAddonVersion::asString()``, so an absent attribute reads ``0.0.0``). ``broken`` is ``false`` or a string.
* ``CAddonInfo::MeetsVersion(versionMin, version)`` is ``!(versionMin > m_version || version < m_minversion)`` where
  ``m_minversion`` is the add-on's ``<backwards-compatibility abi>``.
"""
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from resources.lib.kodi_version import KodiVersion, meets_version

REQUIRED_SYSTEM = frozenset({"xbmc.python", "xbmc.core"})


def _text(version):
    version = KodiVersion(version or "")
    return (("%d:" % version.epoch) if version.epoch else "") + version.upstream + (
        ("-" + version.revision) if version.revision else "")


class NativeKodi:
    def __init__(self, home, application, profile, *, refresh_delay=2):
        self.home, self.application, self.profile = Path(home), Path(application), Path(profile)
        self.refresh_delay = refresh_delay
        self.registry = {}                  # CAddonMgr::m_installedAddons
        self.disabled = set()               # CAddonMgr::m_disabled (persisted in the add-on database)
        self.skin = "skin.estuary"
        self.builtins = []
        self.posted = []                    # [remaining ticks] of posted, not yet processed, refresh messages
        self.refreshes = 0                  # FindAddons() runs
        self.on_refresh = None              # called as a refresh is about to be processed (crash injection)
        self.enabled_as_side_effect = []    # add-ons EnableAddon turned on without being asked for
        self.rpc_log = []
        self.broken = {}                    # addon id -> lifecycle description shown by ``broken``
        self.refuse_disable = set()         # add-ons Kodi will not disable (in use)
        self.drop_refresh = False           # the message never reaches the application thread
        self.stale_reads = 0                # answers given from a registry that disagreed with the directories
        self.vanished = []                  # ids a scan did not find (their database rows were deleted)
        self.find_addons(initial=True)

    # -- the add-on manager ------------------------------------------------------------------------------------
    def find_addons(self, initial=False):
        seen = {}
        for base, bundled in ((self.application, True), (self.home, False)):
            for directory in sorted(base.iterdir()):
                manifest = directory / "addon.xml"
                if not directory.is_dir() or not manifest.is_file():
                    continue
                root = ET.parse(manifest).getroot()
                info = {"version": root.get("version"), "bundled": bundled,
                        "abi": (root.find("backwards-compatibility").get("abi", "")
                                if root.find("backwards-compatibility") is not None else ""),
                        "type": ("xbmc.gui.skin" if any(e.get("point") == "xbmc.gui.skin"
                                                         for e in root.findall("extension")) else "xbmc.python.module"),
                        "deps": [(i.get("addon"), i.get("minversion", ""), i.get("version", ""),
                                  i.get("optional") == "true") for i in root.findall("./requires/import")]}
                known = seen.get(root.get("id"))
                if known is not None and KodiVersion(known["version"]) > KodiVersion(info["version"]):
                    continue                     # ``FindAddons``: the higher version of a duplicate id wins
                seen[root.get("id")] = info      # an equal version: the later directory (home) replaces the earlier
        for addon_id in list(self.registry):
            if addon_id not in seen:
                self.disabled.discard(addon_id)  # SyncInstalled: an id not found is "uninstalled"; its row is deleted
                self.vanished.append(addon_id)
        for addon_id in seen:
            if addon_id not in self.registry and not initial:
                self.disabled.add(addon_id)      # newly found: inserted with enabled=0 unless Kodi installed it
        self.registry = seen
        self.refreshes += 1

    def resolve_dependencies(self, addon_id, needed, missing):
        """``static ResolveDependencies``: ``needed`` lists the add-on, then (recursively) its non-optional imports."""
        if addon_id in needed:
            return
        info = self.registry.get(addon_id)
        if info is None:
            missing.append(addon_id)
            return
        needed.append(addon_id)
        for dep_id, _minversion, _version, optional in info["deps"]:
            if not optional:
                self.resolve_dependencies(dep_id, needed, missing)

    def is_compatible(self, addon_id):
        for dep_id, minversion, version, optional in self.registry[addon_id]["deps"]:
            if optional or not dep_id.startswith(("xbmc.", "kodi.")):
                continue
            dep = self.registry.get(dep_id)
            if dep is None or dep_id in self.disabled or not meets_version(dep["version"], dep["abi"], minversion,
                                                                          version):
                return False
        return True

    def enable_addon(self, addon_id):
        if addon_id not in self.registry:
            return False
        needed, missing = [], []
        self.resolve_dependencies(addon_id, needed, missing)
        for item in reversed(needed):
            if item in self.disabled and self.is_compatible(item):
                self.disabled.discard(item)
                if item != addon_id:
                    self.enabled_as_side_effect.append(item)
        return True

    def disable_addon(self, addon_id):
        if addon_id in REQUIRED_SYSTEM or addon_id not in self.registry or addon_id in self.refuse_disable:
            return False
        self.disabled.add(addon_id)
        return True

    # -- the application thread and its messages --------------------------------------------------------------
    def executebuiltin(self, command, wait=False):
        self.builtins.append(command)
        if command == "UpdateLocalAddons" and not self.drop_refresh:
            if wait:
                self._process_refresh()
            else:
                self.posted.append(self.refresh_delay)

    def _process_refresh(self):
        if self.on_refresh is not None:
            self.on_refresh(self)
        self.find_addons()

    def tick(self):
        """One turn of the application thread, taken whenever the JSON-RPC server is asked something."""
        due = []
        for index, remaining in enumerate(self.posted):
            self.posted[index] = remaining - 1
            if self.posted[index] <= 0:
                due.append(index)
        for index in reversed(due):
            del self.posted[index]
            self._process_refresh()

    # -- JSON-RPC --------------------------------------------------------------------------------------------
    def executeJSONRPC(self, request):
        body = json.loads(request)
        method, params = body["method"], body.get("params", {})
        self.rpc_log.append((method, dict(params)))
        self.tick()
        if method == "Addons.GetAddonDetails":
            info = self.registry.get(params["addonid"])
            if self._disk_version(params["addonid"]) != (info or {}).get("version"):
                self.stale_reads += 1
            if info is None:
                return json.dumps({"error": {"code": -32602}})
            return json.dumps({"result": {"addon": self._details(params["addonid"], info, params["properties"])}})
        if method == "Addons.GetAddons":
            return json.dumps({"result": {"addons": [
                self._details(addon_id, info, params["properties"]) for addon_id, info in sorted(self.registry.items())]}})
        if method == "Addons.SetAddonEnabled":
            enabled = params["enabled"]
            ok = self.enable_addon(params["addonid"]) if enabled else self.disable_addon(params["addonid"])
            return json.dumps({"result": "OK"} if ok else {"error": {"code": -32602}})
        if method == "Settings.GetSettingValue" and params.get("setting") == "lookandfeel.skin":
            return json.dumps({"result": {"value": self.skin}})
        if method == "Application.GetProperties":
            return json.dumps({"result": {"version": {"major": 21, "minor": 3}}})
        raise AssertionError("unexpected JSON-RPC " + method)

    def _disk_version(self, addon_id):
        for base in (self.home, self.application):
            manifest = base / addon_id / "addon.xml"
            if manifest.is_file():
                return ET.parse(manifest).getroot().get("version")
        return None

    def _details(self, addon_id, info, properties):
        out = {"addonid": addon_id, "type": info["type"]}
        for field in properties:
            if field == "enabled":
                out[field] = addon_id not in self.disabled
            elif field == "installed":
                out[field] = True
            elif field == "version":
                out[field] = _text(info["version"])
            elif field == "broken":
                out[field] = self.broken.get(addon_id, False)
            elif field == "path":
                out[field] = "special://%s/addons/%s/" % ("xbmc" if info["bundled"] else "home", addon_id)
            elif field == "dependencies":
                out[field] = [{"addonid": dep_id, "minversion": _text(minversion), "version": _text(version),
                               "optional": optional} for dep_id, minversion, version, optional in info["deps"]]
            elif field == "name":
                out[field] = addon_id
        return out

    def translate(self, path):
        mapping = {"special://home/addons": self.home, "special://xbmc/addons": self.application,
                   "special://profile/addon_data/script.build.manager": self.profile}
        for prefix, target in mapping.items():
            if path == prefix or path.startswith(prefix + "/"):
                return str(target / path[len(prefix):].lstrip("/"))
        raise AssertionError("unexpected path " + path)

    # -- test conveniences -----------------------------------------------------------------------------------
    @property
    def enabled(self):
        return {addon_id for addon_id in self.registry if addon_id not in self.disabled}

    def settle(self):
        """Let every posted refresh run, as the application thread eventually does."""
        while self.posted:
            self.tick()
