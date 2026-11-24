"""End-to-end structured private-resource portability with synthetic data only.

Capture from a disposable source profile, protect in the overlay store, apply to a
different disposable destination profile, verify, reconcile as a no-op, and prove
truthful, non-mutating failure.  Every value is a fake sentinel.
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from resources.lib.config import ConfigurationManager
from resources.lib.private_overlay import PrivateOverlay, PrivateOverlayManager, PrivateOverlayStore
from resources.lib.private_resource import (
    PrivateResourceError, ResourceLifecycle, StructuredPrivateResourceManager,
)
from resources.lib.redlight_resource import RedLightSettingsAdapter, redlight_declaration

from tests.test_private_resource import (
    NullBackend, _held_adapter, _profile, _settings_rows, _store_files, _declaration,
)

FAKE_TRAKT = "PORTABILITY_FAKE_TRAKT_TOKEN"
FAKE_PM = "PORTABILITY_FAKE_PM_TOKEN"


def _set_rows(database: Path, **rows):
    c = sqlite3.connect(database)
    for key, value in rows.items():
        c.execute("UPDATE settings SET setting_value=? WHERE setting_id=?", (value, key.replace("_", ".", 1)))
    c.commit()
    c.close()
    for suffix in ("-wal", "-shm"):
        Path(str(database) + suffix).unlink(missing_ok=True)


class PrivateResourcePortabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.src_db = _profile(root / "source")
        self.dst_db = _profile(root / "dest")
        _set_rows(self.src_db, trakt_token=FAKE_TRAKT, pm_token=FAKE_PM)
        self.src_root = root / "source"
        self.dst_root = root / "dest"
        self.declaration = _declaration()
        self.store = PrivateOverlayStore(root / "protected-profile")

    def _manager(self, adapter):
        return PrivateOverlayManager(
            ConfigurationManager(NullBackend()), store=self.store,
            structured_resource_manager=StructuredPrivateResourceManager({adapter.adapter_id: adapter}))

    def _capture_and_store(self):
        resource_overlay, result = _held_adapter(self.src_root).capture(self.declaration)
        self.assertEqual(result.outcome, "captured")
        overlay = PrivateOverlay("portable-overlay", "bm-portability", (), resources=(resource_overlay,))
        self.store.save(overlay)
        return overlay

    def _prepare(self, manager):
        ref = type("Ref", (), {"type": "local_file", "overlay_id": "portable-overlay", "required": True})()
        return manager.prepare(ref, (), build_id="bm-portability", resource_declarations=(self.declaration,))

    def test_capture_store_apply_verify_reconcile(self):
        overlay = self._capture_and_store()
        before_unrelated = {k: v for k, v in _settings_rows(self.dst_db).items()
                            if k not in ("trakt.token", "pm.token")}
        manager = self._manager(_held_adapter(self.dst_root))
        result = manager.apply(self._prepare(manager))
        self.assertTrue(result.succeeded)
        self.assertTrue(result.changed)
        rows = _settings_rows(self.dst_db)
        self.assertEqual((rows["trakt.token"], rows["pm.token"]), (FAKE_TRAKT, FAKE_PM))
        self.assertEqual({k: v for k, v in rows.items() if k in before_unrelated}, before_unrelated)
        # Reconciliation: second run verifies and writes nothing.
        stat = _store_files(self.dst_db)
        again = manager.apply(self._prepare(manager))
        self.assertTrue(again.succeeded)
        self.assertFalse(again.changed)
        self.assertEqual(_store_files(self.dst_db), stat)
        # Nothing outward-facing carries a value.
        for text in (json.dumps(result.to_dict()), json.dumps(again.to_dict()),
                     json.dumps(overlay.safe_dict()), result.message):
            self.assertNotIn(FAKE_TRAKT, text)
            self.assertNotIn(FAKE_PM, text)

    def test_active_destination_refuses_without_mutation(self):
        self._capture_and_store()
        active = RedLightSettingsAdapter(self.dst_root, lifecycle=ResourceLifecycle.ACTIVE, initialized=True)
        manager = self._manager(active)
        before = _store_files(self.dst_db)
        rows = _settings_rows(self.dst_db)
        try:
            result = manager.apply(self._prepare(manager))
            self.assertFalse(result.succeeded)
            self.assertNotIn(FAKE_TRAKT, json.dumps(result.to_dict()))
        except PrivateResourceError:
            pass
        self.assertEqual(_store_files(self.dst_db), before)
        self.assertEqual(_settings_rows(self.dst_db), rows)

    def test_uninitialized_destination_is_not_synthesized(self):
        self._capture_and_store()
        empty_root = Path(self.tmp.name) / "empty"
        empty_root.mkdir()
        manager = self._manager(_held_adapter(empty_root))
        with self.assertRaises(PrivateResourceError):
            manager.apply(self._prepare(manager))
        self.assertEqual(list(empty_root.rglob("settings.db")), [])

    def test_missing_overlay_fails_before_any_write(self):
        manager = self._manager(_held_adapter(self.dst_root))
        before = _store_files(self.dst_db)
        with self.assertRaises(Exception):
            self._prepare(manager)
        self.assertEqual(_store_files(self.dst_db), before)

    def test_required_row_absent_on_destination_rolls_back_whole_resource(self):
        self._capture_and_store()
        c = sqlite3.connect(self.dst_db)
        c.execute("DELETE FROM settings WHERE setting_id='pm.token'")
        c.commit()
        c.close()
        for s in ("-wal", "-shm"):
            Path(str(self.dst_db) + s).unlink(missing_ok=True)
        rows = _settings_rows(self.dst_db)
        manager = self._manager(_held_adapter(self.dst_root))
        try:
            result = manager.apply(self._prepare(manager))
            self.assertFalse(result.succeeded)
        except PrivateResourceError:
            pass
        self.assertEqual(_settings_rows(self.dst_db), rows)


if __name__ == "__main__":
    unittest.main()
