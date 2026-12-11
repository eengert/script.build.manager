"""The Build Transfer Folder setting must use Kodi's native path constraints (a `files` source list), so the picker
offers the user's File Manager sources (SMB, NFS and others) without any custom discovery or credential handling."""
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SETTINGS = Path(__file__).resolve().parents[1] / "resources" / "settings.xml"
# Kodi's settings schema (xbmc/settings/SettingPath, SettingDefinitions): <sources><source> takes a media type.
KODI_MEDIA_SOURCES = {"programs", "files", "music", "video", "pictures", "games", "local", "network"}


class TransferFolderSettingTests(unittest.TestCase):
    def setting(self):
        found = [s for s in ET.parse(SETTINGS).getroot().iter("setting") if s.get("id") == "build_transfer_folder"]
        self.assertEqual(1, len(found))
        return found[0]

    def test_uses_the_native_files_source_constraint(self):
        constraints = self.setting().find("constraints")
        sources = [s.text for s in constraints.findall("sources/source")]
        self.assertEqual(["files"], sources)
        self.assertTrue(set(sources) <= KODI_MEDIA_SOURCES)

    def test_remains_a_writable_optional_path_picker(self):
        setting = self.setting()
        self.assertEqual("path", setting.get("type"))
        self.assertEqual("true", setting.findtext("constraints/writable"))
        self.assertEqual("true", setting.findtext("constraints/allowempty"))
        control = setting.find("control")
        self.assertEqual(("button", "path"), (control.get("type"), control.get("format")))

    def test_saved_values_are_untouched(self):
        setting = self.setting()
        self.assertEqual("build_transfer_folder", setting.get("id"))            # same key: saved values still apply
        self.assertIsNone(setting.find("default").text)                         # still defaults to empty
        self.assertEqual(("32140", "32141"), (setting.get("label"), setting.get("help")))

    def test_no_custom_discovery_or_credentials(self):
        text = SETTINGS.read_text().lower()
        for word in ("password", "username", "smb://", "nfs://", "credential"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
