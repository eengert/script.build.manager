"""Passive builtins on every reviewed Kodi macOS build, using the authentic public bundle descriptors.

Reproduces the 0.1.3 beta failure (BUILTIN_UNAVAILABLE for xbmc.core, xbmc.gui, kodi.resource and xbmc.metadata on
Kodi 21.1 build 20240817-183eb85f10) and proves that no other build, plist or mixed identity is accepted."""
import plistlib
import unittest
from pathlib import Path
from unittest.mock import patch

from resources.lib import frozen_install as fi
from tests.test_d028_passive import PINS, PLIST_PIN, PassiveFixture

BUILDS = Path(__file__).parent / "fixtures/kodi_builds"
B21_1, B21_3 = "20240817-183eb85f10", "20251031-a3a448d26b"


class ReviewedBuildTests(unittest.TestCase):
    def fixture(self, plist_name, build, minor):
        f = PassiveFixture(self)
        f.plist.write_bytes((BUILDS / plist_name).read_bytes())
        f.version.update(minor=minor, revision=build)
        patcher = patch.object(fi, "_PASSIVE_PLIST_SHA256", PLIST_PIN)      # production anchor, not the synthetic one
        patcher.start()
        self.addCleanup(patcher.stop)
        return f

    def test_every_reviewed_build_and_architecture_admits_all_four_passive_builtins(self):
        for name, build, minor in (("21.1-x86_64.Info.plist", B21_1, 1), ("21.1-arm64.Info.plist", B21_1, 1),
                                   ("21.3-x86_64.Info.plist", B21_3, 3), ("21.3-arm64.Info.plist", B21_3, 3)):
            with self.subTest(plist=name):
                f = self.fixture(name, build, minor)
                for addon_id in PINS:
                    metadata = f.read(addon_id)
                    self.assertIsNotNone(metadata, addon_id)
                    self.assertEqual(build, metadata.build)
                self.assertEqual((), fi._builtin_metadata_edges(f.read("xbmc.core"), "xbmc.core"))

    def test_kodi_21_1_is_the_reported_failure_and_21_2_is_still_unreviewed(self):
        f = self.fixture("21.1-arm64.Info.plist", B21_1, 1)
        self.assertEqual(sorted(PINS), sorted(a for a in PINS if f.read(a) is not None))
        f.version.update(revision="20241021-000000abcd", minor=2)
        self.assertIsNone(f.read())

    def test_the_three_witnesses_must_name_the_same_build(self):
        f = self.fixture("21.1-arm64.Info.plist", B21_1, 1)
        for revision, minor in ((B21_3, 3), (B21_3, 1), (B21_1, 3), ("20240817-other", 1)):
            with self.subTest(revision=revision, minor=minor):
                f.version.update(revision=revision, minor=minor)
                self.assertIsNone(f.read())
        f.version.update(revision=B21_1, minor=1)
        self.assertIsNotNone(f.read())

    def test_a_plist_digest_from_another_build_is_not_accepted(self):
        f = self.fixture("21.3-arm64.Info.plist", B21_3, 3)          # real 21.3 plist ...
        self.assertIsNotNone(f.read())
        f.version.update(revision=B21_1, minor=1)                    # ... cannot vouch for 21.1
        self.assertIsNone(f.read())
        info = plistlib.loads((BUILDS / "21.1-arm64.Info.plist").read_bytes())
        info["CFBundleVersion"] = B21_3                              # a tampered 21.1 plist claiming 21.3
        f.plist.write_bytes(plistlib.dumps(info))
        f.version.update(revision=B21_3, minor=3)
        self.assertIsNone(f.read())

    def test_tampered_21_1_plist_or_wrong_short_version_is_refused(self):
        f = self.fixture("21.1-x86_64.Info.plist", B21_1, 1)
        original = f.plist.read_bytes()
        f.plist.write_bytes(original + b" ")
        self.assertIsNone(f.read())
        f.plist.write_bytes(original)
        self.assertIsNotNone(f.read())

    def test_synthetic_plists_remain_refused_by_the_production_anchor(self):
        f = PassiveFixture(self)
        with patch.object(fi, "_PASSIVE_PLIST_SHA256", PLIST_PIN):
            self.assertIsNone(f.read())

    def test_reviewed_table_matches_the_shipped_fixture_digests(self):
        import hashlib
        table = fi._reviewed_builds()
        for name, build in (("21.1-x86_64", B21_1), ("21.1-arm64", B21_1), ("21.3-x86_64", B21_3), ("21.3-arm64", B21_3)):
            digest = hashlib.sha256((BUILDS / (name + ".Info.plist")).read_bytes()).hexdigest()
            self.assertIn(digest, table[build][2], name)
        self.assertEqual({B21_1, B21_3}, set(table))


if __name__ == "__main__":
    unittest.main()
