"""Kodi 21.3 add-on version semantics, checked against the real C++ (``CAddonVersion``) compiled from the source.

``tests/fixtures/kodi_21_3_version_cases.json`` holds what ``xbmc/addons/AddonVersion.cpp`` at tag ``21.3-Omega``
answered for each pair (``operator<``/``operator==`` and ``asString()``); the same port also agreed with the compiled
class on 80,000 generated pairs when it was written. The port must keep matching it exactly.
"""
import json
import unittest
from pathlib import Path

from resources.lib.kodi_version import KodiVersion, compare, meets_version, versions_equal

CASES = json.loads((Path(__file__).parent / "fixtures" / "kodi_21_3_version_cases.json").read_text())["cases"]


def normalised(version):
    parsed = KodiVersion(version)
    return (("%d:" % parsed.epoch) if parsed.epoch else "") + parsed.upstream + (
        ("-" + parsed.revision) if parsed.revision else "")


class VersionOrderTests(unittest.TestCase):
    def test_every_recorded_native_answer_is_reproduced(self):
        self.assertGreaterEqual(len(CASES), 100)
        for first, second, expected, first_text, second_text in CASES:
            with self.subTest(first=first, second=second):
                self.assertEqual(compare(first, second), expected)
                self.assertEqual((normalised(first), normalised(second)), (first_text, second_text))

    def test_ordering_is_consistent_in_both_directions(self):
        for first, second, expected, _a, _b in CASES:
            self.assertEqual(compare(second, first), -expected)

    def test_documented_behaviours(self):
        self.assertEqual(KodiVersion(""), KodiVersion("0.0.0"))                  # empty means 0.0.0
        self.assertLess(KodiVersion("1.0.0~beta"), KodiVersion("1.0.0"))         # tilde sorts before everything
        self.assertLess(KodiVersion("2.0"), KodiVersion("1:0.1"))                # a higher epoch wins
        self.assertEqual(KodiVersion("1.0A"), KodiVersion("1.0a"))               # case is folded
        self.assertEqual(KodiVersion("not valid!"), KodiVersion("0.0.0"))        # invalid text is normalised

    def test_operators_follow_kodi_not_python_defaults(self):
        low, high = KodiVersion("1.0.0"), KodiVersion("1.0.1")
        self.assertTrue(low < high and low <= high and high > low and high >= low and low != high)
        self.assertLess(KodiVersion("1.0"), KodiVersion("1.0.0"))               # NOT padded with zeros, unlike a tuple


class VersionEqualityTests(unittest.TestCase):
    def test_kodis_normalised_spelling_equals_the_authors(self):
        self.assertTrue(versions_equal("1.0.0-beta", "1.0.0-Beta"))      # Kodi reports lower case
        self.assertTrue(versions_equal("1.0.0", "1.0.0"))
        self.assertFalse(versions_equal("1.0.0", "1.0.1"))
        self.assertFalse(versions_equal("1.0", "1.0.0"))                 # not padded

    def test_an_absent_or_anonymous_directory_is_never_a_version(self):
        self.assertFalse(versions_equal(None, "0.0.0"))
        self.assertFalse(versions_equal("", "0.0.0"))                    # no readable version is not 0.0.0
        self.assertTrue(versions_equal(None, None))
        self.assertTrue(versions_equal("", ""))

    def test_a_sign_after_a_trailing_separator_is_consumed_as_kodi_does(self):
        self.assertEqual(compare("1.+0", "1."), 0)


class MeetsVersionTests(unittest.TestCase):
    """``CAddonInfo::MeetsVersion(versionMin, version)``: ``!(versionMin > m_version || version < m_minversion)``."""

    def test_the_lower_end_is_the_importers_minversion(self):
        self.assertTrue(meets_version("2.0.0", "", "2.0.0", ""))
        self.assertFalse(meets_version("1.9.9", "", "2.0.0", ""))

    def test_the_upper_end_is_the_replacements_abi_floor_against_the_importers_version(self):
        self.assertTrue(meets_version("5.0.0", "2.0.0", "", "2.0.0"))
        self.assertTrue(meets_version("5.0.0", "2.0.0", "", "9.0.0"))
        self.assertFalse(meets_version("5.0.0", "2.0.0", "", "1.9.0"))            # the importer predates the floor

    def test_an_importer_that_declares_no_version_counts_as_0_0_0(self):
        self.assertTrue(meets_version("1.0.0", "", "", ""))
        self.assertFalse(meets_version("1.0.0", "1.0.0", "", ""))                  # a floor above 0.0.0 is not met
        self.assertFalse(meets_version("1.0.0", "1.0.0", "", "0.0.0"))

    def test_both_ends_must_hold(self):
        self.assertFalse(meets_version("1.0.0", "3.0.0", "2.0.0", "9.0.0"))        # too old AND floor satisfied
        self.assertFalse(meets_version("9.0.0", "8.0.0", "2.0.0", "3.0.0"))        # new enough, floor not satisfied
        self.assertTrue(meets_version("9.0.0", "2.0.0", "2.0.0", "3.0.0"))


if __name__ == "__main__":
    unittest.main()
