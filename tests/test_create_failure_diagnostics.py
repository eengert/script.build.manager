"""Create failure diagnostics: per-add-on reasons survive capture, workflow, dialog text and the Kodi log.

Offline; reuses the D-039 acquisition fixture. Reasons come from a fixed vocabulary and never carry URLs, paths,
credentials or raw exception text."""
import dataclasses
import re
import unittest
from types import SimpleNamespace

from resources.lib.artifacts import ArtifactStore
from resources.lib.create_workflow import CreateTerminal, _failure_report
from resources.lib.failure_diagnostics import emit_addon_failure
from resources.lib.frozen import (
    FAILURE_REASONS, CaptureStatus, capture_frozen_build, classify_refusal, safe_detail)
from resources.lib.official_repository import RepositoryArtifactRefusal
from resources.lib.ui.native_dialogs import NativeDialogs
from tests.test_official_repository_artifacts import (
    CHECKSUM_PATH, HOST, INDEX_PATH, _addon_zip, _index, _md5)
from tests.test_source_aware_acquisition import ALPHA, BETA, Fixture, plain_xml

SECRET = "hunter2-secret-token"


class OfficialFixture(Fixture):
    def publish_official(self, entries):
        """entries: (id, version, archive). Replaces the single-add-on official publication."""
        index = _index([(i, v, f"{i}/{i}-{v}.zip", len(a)) for i, v, a in entries])
        self.mirror.route(HOST, INDEX_PATH, body=index)
        self.mirror.route(HOST, CHECKSUM_PATH, body=f"{_md5(index)}  addons.xml\n".encode())
        for i, v, a in entries:
            path = f"/addons/omega/{i}/{i}-{v}.zip"
            self.mirror.route(HOST, path, body=a)
            self.mirror.route(HOST, path + ".md5", body=f"{_md5(a)}  {i}-{v}.zip\n".encode())

    def capture(self, roots, approvals=()):
        return capture_frozen_build(backend=self.backend(), store=ArtifactStore(self.base / "cap-store"),
                                    build_id="b1", name="b", created_at="2026-12-10T00:00:00Z",
                                    root_addon_ids=tuple(roots), local_capture_approvals=tuple(approvals))


class SimultaneousFailureTests(OfficialFixture):
    def test_five_different_failures_are_all_reported_with_exact_version_and_reason(self):
        self.install("plugin.mismatch", "1.0.0", lib=b"VALUE = 1\n")
        official_mismatch = _addon_zip("plugin.mismatch", "1.0.0",
                                       files={"addon.xml": plain_xml("plugin.mismatch", "1.0.0"), "lib.py": b"VALUE = 2\n"})
        self.install("plugin.unlisted", "2.3.4")
        self.install("plugin.invalid", "1.0.0")
        wrong_version = _addon_zip("plugin.invalid", "9.9.9")
        self.install("plugin.refused", "0.5.0")
        (self.home / "plugin.refused" / "x.pyc").write_bytes(b"\0\0")
        self.publish_official([("plugin.mismatch", "1.0.0", official_mismatch),
                               ("plugin.invalid", "1.0.0", wrong_version)])
        captured = self.capture(("plugin.mismatch", "plugin.unlisted", "plugin.invalid", "plugin.refused"),
                                approvals=(("plugin.refused", "0.5.0"),))
        self.assertFalse(captured.complete)
        found = {f.addon_id: (f.version, f.reason) for f in captured.failures}
        self.assertEqual(("1.0.0", "CONTENT_MISMATCH"), found["plugin.mismatch"])
        self.assertEqual(("1.0.0", "INVALID_ARCHIVE"), found["plugin.invalid"])
        self.assertEqual(("2.3.4", "NOT_IN_OFFICIAL_INDEX"), found["plugin.unlisted"])
        self.assertEqual("0.5.0", found["plugin.refused"][0])
        self.assertEqual("LOCAL_CAPTURE_REFUSED", found["plugin.refused"][1])
        for failure in captured.failures:
            self.assertIn(failure.reason, FAILURE_REASONS)
            self.assertEqual(failure.detail, safe_detail(failure.detail))
            self.assertNotIn("://", failure.detail)

    def test_every_unreachable_source_is_reported_as_a_network_problem_not_a_missing_original(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.a1", "1.0.0", origin="repository.alpha")
        self.install("plugin.a2", "2.0.0", origin="repository.alpha")
        self.mirror.connect_errors[ALPHA] = ConnectionRefusedError("down")
        self.mirror.connect_errors[HOST] = TimeoutError("slow")
        captured = self.capture(("plugin.a1", "plugin.a2"))
        self.assertEqual({("plugin.a1", "1.0.0", "NETWORK"), ("plugin.a2", "2.0.0", "NETWORK")},
                         {(f.addon_id, f.version, f.reason) for f in captured.failures})
        self.assertEqual((), captured.local_capture_candidates)     # nothing proven: no local copy may be offered

    def test_a_missing_required_add_on_and_an_optional_absent_one_are_told_apart(self):
        self.install("plugin.present", "1.0.0")
        captured = self.capture(("plugin.present", "plugin.ghost"))
        ghost = [f for f in captured.failures if f.addon_id == "plugin.ghost"]
        self.assertEqual(["NOT_INSTALLED"], [f.reason for f in ghost])


class ClassificationTests(unittest.TestCase):
    def test_refusal_classes(self):
        cases = {
            "installed add-on content differs from the official archive": "CONTENT_MISMATCH",
            "official repository checksum is invalid": "CONTENT_MISMATCH",
            "official archive failed exact validation": "INVALID_ARCHIVE",
            "official archive is malformed": "INVALID_ARCHIVE",
            "official repository TLS verification failed": "NETWORK",
            "official repository host could not be resolved": "NETWORK",
            "official repository response was truncated": "NETWORK",
            "official repository lists this version ambiguously": "SOURCE_REFUSED",
        }
        for message, expected in cases.items():
            self.assertEqual(expected, classify_refusal(RepositoryArtifactRefusal(message))[0], message)

    def test_hostile_text_never_becomes_detail(self):
        for text in (f"https://user:{SECRET}@evil.example/x.zip", "/Users/eric/secret/key.txt", "C:\\Users\\eric\\k", "a" * 500,
                     f"token={SECRET}\nnext", "name@host", 7, None):
            self.assertEqual("", safe_detail(text), text)
        reason, detail = classify_refusal(RepositoryArtifactRefusal(f"GET https://h/{SECRET}"))
        self.assertEqual(("SOURCE_REFUSED", ""), (reason, detail))
        self.assertNotIn(SECRET, repr(classify_refusal(ValueError(SECRET))))


class LogLineTests(unittest.TestCase):
    def line(self, *args):
        out = []
        emit_addon_failure(*args, log=out.append)
        return out

    def test_a_valid_failure_is_one_plain_line(self):
        (line,) = self.line("plugin.demo", "1.0.0", "CONTENT_MISMATCH", "the archive differs")
        self.assertEqual('[script.build.manager] diagnostic phase=create.capture.addon_failure '
                         'addon=plugin.demo version=1.0.0 reason=CONTENT_MISMATCH detail="the archive differs"', line)

    def test_hostile_fields_are_dropped(self):
        self.assertEqual([], self.line("https://evil/" + SECRET, "1", "NETWORK", ""))
        self.assertEqual([], self.line("plugin x\nforged", "1", "NETWORK", ""))
        (line,) = self.line("plugin.demo", f"1.0 {SECRET}\n", "made_up", f"see https://u:{SECRET}@h/")
        self.assertNotIn(SECRET, line)
        self.assertNotIn("\n", line)
        self.assertIn("reason=UNKNOWN", line)
        self.assertNotIn("detail=", line)
        self.assertRegex(line, r"version=invalid")


@dataclasses.dataclass(frozen=True)
class _Public:
    settings: tuple
    files: tuple


@dataclasses.dataclass(frozen=True)
class _Request:
    root_addon_ids: tuple
    expected_active_skin: str
    include_active_skin: bool
    public_capture: _Public
    private_settings: tuple
    private_resources: tuple
    private_overlay_id: str


class WorkflowReportTests(unittest.TestCase):
    def request(self, roots, skin=""):
        return _Request(tuple(roots), skin, bool(skin), _Public((), ()), (), (), "")

    def result(self, failures, parents):
        return SimpleNamespace(artifact_failures=tuple(failures), dependency_parents=tuple(parents))

    def test_exclusion_verdicts_for_simultaneous_failures(self):
        request = self.request(("plugin.free", "plugin.parent", "skin.demo"), skin="skin.demo")
        result = self.result(
            [("plugin.free", "1.0.0", "NETWORK", ""), ("plugin.base", "2.0.0", "CONTENT_MISMATCH", "x"),
             ("skin.demo", "3.0.0", "INVALID_ARCHIVE", "")],
            [("plugin.free", (), ()), ("plugin.parent", ("plugin.base",), ()), ("plugin.base", (), ()),
             ("skin.demo", (), ())])
        rows = {r[0]: r for r in _failure_report(request, result)}
        self.assertEqual("possible", rows["plugin.free"][4])
        self.assertEqual(("dependents", ("plugin.parent",)), rows["plugin.base"][4:])
        self.assertEqual("blocked", rows["skin.demo"][4])

    def test_a_broken_report_never_raises(self):
        self.assertEqual((), _failure_report(None, None))
        rows = _failure_report(None, SimpleNamespace(artifact_failures=(("plugin.a", "1", "NETWORK", ""),)))
        self.assertEqual("unknown", rows[0][4])


class DialogTextTests(unittest.TestCase):
    STRINGS = None

    def dialogs(self):
        po = (__import__("pathlib").Path(__file__).resolve().parents[1]
              / "resources/language/resource.language.en_gb/strings.po").read_text()
        table = {int(i): t for i, t in re.findall(r'msgctxt "#(\d+)"\nmsgid "((?:[^"\\]|\\.)*)"', po)}
        addon = SimpleNamespace(getLocalizedString=lambda i: table[i])
        return NativeDialogs.__new__(NativeDialogs), addon, table

    def test_lines_name_each_add_on_version_reason_and_exclusion(self):
        dialogs, addon, table = self.dialogs()
        dialogs.addon = addon
        rows = [("plugin.a", "1.0.0", "CONTENT_MISMATCH", "", "possible", ()),
                ("plugin.b", "2.0.0", "NETWORK", "", "dependents", ("plugin.c",)),
                ("skin.d", "3.0.0", "NOT_INSTALLED", "", "blocked", ())]
        text = dialogs.failure_lines(rows)
        for expected in ("plugin.a 1.0.0", table[32946], "plugin.b 2.0.0", table[32948], "plugin.c",
                         "skin.d 3.0.0", table[32953], table[32956], table[32958]):
            self.assertIn(expected, text)

    def test_long_lists_are_capped_and_point_to_the_log(self):
        dialogs, addon, table = self.dialogs()
        dialogs.addon = addon
        rows = [(f"plugin.n{i}", "1.0.0", "NETWORK", "", "possible", ()) for i in range(9)]
        text = dialogs.failure_lines(rows)
        self.assertIn("plugin.n5 ", text)
        self.assertNotIn("plugin.n6 ", text)
        self.assertIn(table[32959] % 3, text)

    def test_unknown_reason_gets_the_generic_phrase_and_garbage_yields_nothing(self):
        dialogs, addon, table = self.dialogs()
        dialogs.addon = addon
        self.assertIn(table[32955], dialogs.failure_lines([("plugin.x", "1", "WEIRD", "", "possible", ())]))
        self.assertEqual("", dialogs.failure_lines([("short",)]))
        self.assertEqual("", dialogs.failure_lines(()))

    def test_every_reason_has_a_string(self):
        _, _, table = self.dialogs()
        for reason in FAILURE_REASONS - {"UNKNOWN"}:
            self.assertIn(NativeDialogs._FAILURE_TEXT[reason], table)


class WorkflowEndToEndTests(unittest.TestCase):
    """The reasons survive capture -> workflow terminal -> log, with and without a consent answer."""

    def setUp(self):
        from tests.test_local_capture_fallback import CreateIntegrationTests
        CreateIntegrationTests.setUp(self)

    def run_create(self):
        from unittest.mock import patch
        logs = []
        with patch.dict("sys.modules", xbmc=SimpleNamespace(LOGINFO=1, log=lambda m, level: logs.append(m))):
            terminal = self.base.workflow.execute(self.base.workflow.preview(self.base.session))
        return terminal, logs

    def test_declined_consent_names_the_add_on_exact_version_and_reason(self):
        self.base.workflow.confirm_local_capture = lambda candidates: ()
        terminal, logs = self.run_create()
        self.assertEqual(32730, terminal.string_id)
        rows = {row[0]: row for row in terminal.failures}
        self.assertEqual("1.0.0", rows["plugin.demo"][1])
        self.assertEqual("NOT_IN_OFFICIAL_INDEX", rows["plugin.demo"][2])
        self.assertIn(rows["plugin.demo"][4], {"possible", "dependents", "blocked"})
        mine = [m for m in logs if "addon_failure" in m and "addon=plugin.demo " in m]
        self.assertEqual(1, len(mine))
        self.assertIn("version=1.0.0 reason=NOT_IN_OFFICIAL_INDEX", mine[0])

    def test_no_consent_handler_still_reports_details(self):
        terminal, _ = self.run_create()
        self.assertEqual(32730, terminal.string_id)
        self.assertTrue(any(row[0] == "plugin.demo" for row in terminal.failures))

    def test_a_successful_create_carries_no_failures(self):
        self.base.workflow.confirm_local_capture = lambda candidates: tuple(candidates)
        terminal, logs = self.run_create()
        self.assertEqual(32736, terminal.string_id)
        self.assertEqual((), terminal.failures)          # the first pass logged the pre-consent gap; the result has none


if __name__ == "__main__":
    unittest.main()
