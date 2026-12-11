"""Native Export Build / Import Build actions and the post-Create export offer, against the real service and a
simulated remote folder. The presentation layer only ever sees fixed strings, ids and exact names."""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from resources.lib.build_transfer import TransferService, package_filename
from resources.lib.ui.native_dialogs import NativeDialogs
from tests.test_build_transfer import FakeFs, SmbFixture

PO = (Path(__file__).resolve().parents[1] / "resources/language/resource.language.en_gb/strings.po").read_text()
STRINGS = {int(i): t.replace("\\n", "\n") for i, t in re.findall(r'msgctxt "#(\d+)"\nmsgid "((?:[^"\\]|\\.)*)"', PO)}


class Addon:
    def getLocalizedString(self, identifier): return STRINGS.get(identifier, str(identifier))
    def openSettings(self): pass


class Dialog:
    def __init__(self, choices=()):
        self.choices, self.oks, self.selects = list(choices), [], []
    def select(self, heading, labels, preselect=0):
        self.selects.append((heading, list(labels)))
        return self.choices.pop(0)
    def ok(self, heading, message): self.oks.append((heading, message)); return True
    def textviewer(self, heading, text): pass


class UiFixture(SmbFixture):
    def setUp(self):
        super().setUp()
        self.folder_value = self.folder
        self.service = TransferService(self.source.library, self.source.artifacts, self.fs,
                                       lambda: self.folder_value, self.tmp / "work")
        self.target = TransferService(self.library_b, self.store_b, self.fs, lambda: self.folder_value, self.tmp / "work")

    def ui(self, service, choices, **kw):
        dialog = Dialog(choices)
        return NativeDialogs(Addon(), dialog, lambda ms: None, transfer_provider=lambda: service,
                             main_select=lambda heading, labels, preselect=0: dialog.select(heading, labels, preselect),
                             **kw), dialog


class MenuTests(UiFixture):
    def test_export_then_import_through_the_main_menu(self):
        ui, dialog = self.ui(self.service, [6, 0, -1])
        ui.run()
        self.assertEqual(1, len([p for p in self.fs.files if p.endswith(".buildmanager.zip")]))
        heading, message = dialog.oks[0]
        stem = package_filename(self.entry.display_name, self.entry.build_version)[:-len(".buildmanager.zip")]
        self.assertRegex(message, re.escape(stem) + r" \([0-9a-f]{32}\)\.buildmanager\.zip")
        self.assertIn("Private settings and credentials are never included", message)
        ui, dialog = self.ui(self.target, [7, 0, -1])
        ui.run()
        self.assertEqual(1, len(self.library_b.list_builds()))
        self.assertIn("It has not been installed or applied", dialog.oks[0][1])
        self.assertIsNone(self.library_b.current_selection())

    def test_import_twice_reports_nothing_changed(self):
        self.export()
        for expected in (32982, 32983):
            ui, dialog = self.ui(self.target, [7, 0, -1])
            ui.run()
            self.assertEqual(STRINGS[expected] % (self.entry.display_name, self.entry.build_version), dialog.oks[0][1])

    def test_missing_folder_setting_is_explained_and_nothing_is_attempted(self):
        self.folder_value = ""
        for choices in ([6, 0, -1], [7, -1]):
            ui, dialog = self.ui(self.service, choices)
            ui.run()
            self.assertEqual(STRINGS[32974], dialog.oks[0][1])
        self.assertEqual({}, self.fs.files)

    def test_unreachable_folder_is_explained(self):
        self.folder_value = "smb://nas/offline"
        ui, dialog = self.ui(self.service, [6, 0, -1])
        ui.run()
        self.assertEqual(STRINGS[32979], dialog.oks[0][1])

    def test_empty_library_and_empty_folder(self):
        ui, dialog = self.ui(self.target, [6, -1])
        ui.run()
        self.assertEqual(STRINGS[32972], dialog.oks[0][1])
        ui, dialog = self.ui(self.target, [7, -1])
        ui.run()
        self.assertEqual(STRINGS[32980], dialog.oks[0][1])

    def test_a_damaged_package_is_refused_with_nothing_imported(self):
        path = self.export().path
        self.fs.files[path] = self.fs.files[path][: len(self.fs.files[path]) // 2]
        ui, dialog = self.ui(self.target, [7, 0, -1])
        ui.run()
        self.assertEqual(STRINGS[32985], dialog.oks[0][1])
        self.assertEqual((), self.library_b.list_builds())

    def test_backing_out_of_a_chooser_changes_nothing(self):
        self.export()
        ui, dialog = self.ui(self.target, [7, -1, -1])
        ui.run()
        self.assertEqual([], dialog.oks)
        self.assertEqual((), self.library_b.list_builds())

    def test_only_names_the_folder_offered_can_be_imported(self):
        from resources.lib.build_transfer import TransferError
        self.export()
        with self.assertRaises(TransferError) as caught:
            self.target.import_named("../../elsewhere.buildmanager.zip")
        self.assertEqual("not_found", caught.exception.code)

    def test_a_failing_service_never_leaks_exception_text(self):
        class Boom:
            def builds(self): raise RuntimeError("secret-path /Users/eengert/secret")
        ui, dialog = self.ui(Boom(), [6, -1])
        ui.run()
        self.assertEqual(STRINGS[32990], dialog.oks[0][1])
        self.assertNotIn("secret", dialog.oks[0][1])

    def test_no_provider_means_a_plain_message(self):
        dialog = Dialog([6, -1])
        NativeDialogs(Addon(), dialog, lambda ms: None,
                      main_select=lambda h, l, preselect=0: dialog.select(h, l, preselect)).run()
        self.assertEqual(STRINGS[32990], dialog.oks[0][1])


class OfferTests(UiFixture):
    def offer(self, answer, service=None):
        dialog = Dialog()
        asked = []
        create_dialogs = SimpleNamespace(confirmation=lambda body, **kw: asked.append((body, kw)) or answer)
        ui = NativeDialogs(Addon(), dialog, lambda ms: None, create_dialogs=create_dialogs,
                           transfer_provider=(lambda: service) if service else None)
        ui.offer_export(self.entry.entry_id, self.entry.display_name, self.entry.build_version)
        return asked, dialog

    def test_accepting_exports_and_reports(self):
        asked, dialog = self.offer(True, self.service)
        self.assertEqual(1, len(asked))
        self.assertEqual((32970, 32970, 32988), (asked[0][1]["title_id"], asked[0][1]["affirmative_id"], asked[0][1]["negative_id"]))
        self.assertEqual(1, len([p for p in self.fs.files if p.endswith(".buildmanager.zip")]))
        self.assertIn("exported", dialog.oks[0][1])

    def test_declining_does_nothing(self):
        asked, dialog = self.offer(False, self.service)
        self.assertEqual({}, self.fs.files)
        self.assertEqual([], dialog.oks)

    def test_no_entry_or_no_provider_asks_nothing(self):
        asked, _ = self.offer(True, None)
        self.assertEqual([], asked)
        dialog = Dialog()
        ui = NativeDialogs(Addon(), dialog, lambda ms: None, create_dialogs=SimpleNamespace(
            confirmation=lambda *a, **k: self.fail("must not ask")), transfer_provider=lambda: self.service)
        ui.offer_export("", "x", "1")

    def test_a_failure_after_accepting_is_reported_without_touching_the_saved_build(self):
        self.folder_value = ""
        before = self.source.library.list_builds()
        asked, dialog = self.offer(True, self.service)
        self.assertEqual(STRINGS[32974], dialog.oks[0][1])
        self.assertEqual(before, self.source.library.list_builds())

    def test_a_broken_offer_dialog_is_swallowed(self):
        dialog = Dialog()
        ui = NativeDialogs(Addon(), dialog, lambda ms: None, create_dialogs=SimpleNamespace(
            confirmation=mock.Mock(side_effect=RuntimeError("x"))), transfer_provider=lambda: self.service)
        ui.offer_export(self.entry.entry_id, "n", "1")
        self.assertEqual([], dialog.oks)


if __name__ == "__main__":
    unittest.main()
