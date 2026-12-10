"""Create failure diagnostics: per-add-on reasons survive capture, workflow, dialog text and the Kodi log.

Offline; reuses the D-039 acquisition fixture. Reasons come from a fixed vocabulary and never carry URLs, paths,
credentials or raw exception text."""
import dataclasses
import re
import unittest
from types import SimpleNamespace

from resources.lib.artifacts import ArtifactStore
from resources.lib.create_workflow import CreateTerminal, _failure_report, _failure_total
from resources.lib.failure_diagnostics import emit_addon_failure
from resources.lib.failure_catalog import (
    D_MISMATCH, DETAILS, FAILURE_REASONS, UNREADABLE_ID, UNREADABLE_VERSION, safe_addon_id, safe_detail, safe_version)
from resources.lib.frozen import CaptureStatus, capture_frozen_build, classify_refusal
from resources.lib.local_capture import LocalCaptureRefusal
from resources.lib.official_repository import RepositoryArtifactRefusal, RepositoryArtifactUnavailable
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
            reason, detail = classify_refusal(RepositoryArtifactRefusal(message))
            self.assertEqual(expected, reason, message)
            self.assertIn(detail, DETAILS)

    def test_free_form_refusal_wording_is_never_returned(self):
        """Review blocker 1: plain-word text (no URL, no path) used to pass a regex filter and reach the dialog."""
        for text in (f"bad key {SECRET} rejected", f"https://user:{SECRET}@evil.example/x.zip", "/Users/eric/key",
                     "a" * 500, f"token={SECRET}\nnext", "name@host"):
            for exc in (RepositoryArtifactRefusal(text), LocalCaptureRefusal(text), ValueError(text),
                        RepositoryArtifactUnavailable(text)):
                reason, detail = classify_refusal(exc)
                self.assertIn(reason, FAILURE_REASONS)
                self.assertIn(detail, DETAILS)
                self.assertNotIn(SECRET, repr((reason, detail)))

    def test_safe_detail_is_exact_membership(self):
        self.assertEqual("", safe_detail(f"{SECRET} but plain words"))
        self.assertEqual("", safe_detail(None))
        for fixed in DETAILS:
            self.assertEqual(fixed, safe_detail(fixed))

    def test_identifier_and_version_normalization(self):
        for bad in (f"plugin x {SECRET}", "https://h/x", "a/b", "x" * 200, "", None, 7, "line\nbreak", "id\n"):
            self.assertEqual(UNREADABLE_ID, safe_addon_id(bad), bad)
        for bad in (f"1.0 token={SECRET}", "v" * 99, None, 3, "1.0\n", "../1"):
            self.assertEqual(UNREADABLE_VERSION, safe_version(bad), bad)
        self.assertEqual("", safe_version(""))
        self.assertEqual("21.0.1+matrix.1", safe_version("21.0.1+matrix.1"))
        self.assertEqual("plugin.video.demo-2", safe_addon_id("plugin.video.demo-2"))


class MalformedMetadataTests(OfficialFixture):
    def test_malformed_installed_version_never_reaches_the_capture_result(self):
        self.install("plugin.ok", "1.0.0")
        self.listing[-1]["version"] = f"1.0 token={SECRET}"
        captured = self.capture(("plugin.ok",))
        self.assertTrue(captured.failures)
        for failure in captured.failures:
            self.assertNotIn(SECRET, repr(failure))
            self.assertIn(failure.version, ("", UNREADABLE_VERSION) + tuple())

    def test_malformed_ids_reach_logs_and_dialog_only_as_placeholders(self):
        out = []
        emit_addon_failure(f"plugin {SECRET}", f"1 {SECRET}", "NETWORK", f"leak {SECRET}", log=out.append)
        self.assertEqual(1, len(out))
        self.assertNotIn(SECRET, out[0])
        self.assertIn(f"addon={UNREADABLE_ID} version={UNREADABLE_VERSION} reason=NETWORK", out[0])
        self.assertNotIn("detail=", out[0])


class StaticAuditTests(unittest.TestCase):
    def test_every_fail_call_uses_catalog_reasons_and_details(self):
        import ast
        from pathlib import Path
        from resources.lib import failure_catalog
        tree = ast.parse((Path(__file__).resolve().parents[1] / "resources/lib/frozen.py").read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "fail"]
        self.assertGreaterEqual(len(calls), 11)
        for call in calls:
            if len(call.args) > 2 and isinstance(call.args[2], ast.Constant):
                self.assertIn(call.args[2].value, FAILURE_REASONS)
            if (len(call.args) > 3 and isinstance(call.args[3], ast.Attribute)
                    and isinstance(call.args[3].value, ast.Name) and call.args[3].value.id == "fc"):
                self.assertTrue(hasattr(failure_catalog, call.args[3].attr), call.args[3].attr)
        reasons = {c.args[2].value for c in calls if len(c.args) > 2 and isinstance(c.args[2], ast.Constant)}
        for expected in ("DEPENDENCY_CYCLE", "EXCLUDED_REQUIRED", "APPLICATION_ROOT_REFUSED", "BUILTIN_UNAVAILABLE",
                         "BUILTIN_INCOMPATIBLE", "NOT_INSTALLED", "PLATFORM_RESTRICTED", "METADATA_INVALID"):
            self.assertIn(expected, reasons)


class DependencyGraphRowTests(OfficialFixture):
    """Review blocker 2: a cycle produced no per-add-on row when every package was otherwise acquirable."""

    @staticmethod
    def dep(addon_id, needs):
        imports = "".join(f'<import addon="{n}" version="1.0.0"/>' for n in needs)
        return (f'<addon id="{addon_id}" name="s" version="1.0.0" provider-name="x"><requires>{imports}</requires>'
                '<extension point="xbmc.python.script" library="lib.py"/></addon>').encode()

    def install_cached(self, addon_id, needs):
        xml = self.dep(addon_id, needs)
        self.install(addon_id, "1.0.0", xml=xml)
        (self.packages / f"{addon_id}-1.0.0.zip").write_bytes(
            _addon_zip(addon_id, "1.0.0", files={"addon.xml": xml, "lib.py": b"VALUE = 1\n"}))

    def test_self_dependency_has_a_row(self):
        self.install_cached("plugin.self", ["plugin.self"])
        captured = self.capture(("plugin.self",))
        self.assertFalse(captured.complete)
        self.assertEqual([("plugin.self", "1.0.0", "DEPENDENCY_CYCLE")],
                         [(f.addon_id, f.version, f.reason) for f in captured.failures])

    def test_two_add_on_cycle_has_a_row(self):
        self.install_cached("plugin.a", ["plugin.b"])
        self.install_cached("plugin.b", ["plugin.a"])
        captured = self.capture(("plugin.a",))
        self.assertTrue(any(f.reason == "DEPENDENCY_CYCLE" for f in captured.failures))

    def test_excluded_required_dependency_has_rows(self):
        self.install_cached("plugin.root", ["plugin.base"])
        self.install_cached("plugin.base", [])
        captured = capture_frozen_build(backend=self.backend(), store=ArtifactStore(self.base / "x"), build_id="b1",
                                        name="b", created_at="2026-12-10T00:00:00Z", root_addon_ids=("plugin.root",),
                                        excluded_addon_ids=("plugin.base",))
        self.assertFalse(captured.complete)
        self.assertEqual({"plugin.base"}, {f.addon_id for f in captured.failures if f.reason == "EXCLUDED_REQUIRED"})

    def test_a_root_that_needs_an_excluded_package_is_reported(self):
        self.install_cached("plugin.root", ["plugin.base"])
        self.install_cached("plugin.base", [])
        captured = capture_frozen_build(backend=self.backend(), store=ArtifactStore(self.base / "y"), build_id="b1",
                                        name="b", created_at="2026-12-10T00:00:00Z", root_addon_ids=("plugin.root",),
                                        excluded_addon_ids=("plugin.base",))
        self.assertTrue(captured.failures)


class LogLineTests(unittest.TestCase):
    def line(self, *args):
        out = []
        emit_addon_failure(*args, log=out.append)
        return out

    def test_a_valid_failure_is_one_plain_line(self):
        (line,) = self.line("plugin.demo", "1.0.0", "CONTENT_MISMATCH", D_MISMATCH)
        self.assertEqual('[script.build.manager] diagnostic phase=create.capture.addon_failure '
                         'addon=plugin.demo version=1.0.0 reason=CONTENT_MISMATCH detail="' + D_MISMATCH + '"', line)

    def test_free_text_detail_and_unknown_reason_are_dropped(self):
        (line,) = self.line("plugin.demo", "1.0.0", "made_up", f"see https://u:{SECRET}@h/")
        self.assertNotIn(SECRET, line)
        self.assertIn("reason=UNKNOWN", line)
        self.assertNotIn("detail=", line)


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

    def result(self, failures, parents, candidates=()):
        return SimpleNamespace(artifact_failures=tuple(failures), dependency_parents=tuple(parents),
                               local_capture_candidates=tuple(candidates))

    def test_graph_verdicts_apply_only_to_offered_packages(self):
        """Review blocker 3: feasibility in the graph is not availability in the workflow."""
        request = self.request(("plugin.free", "plugin.parent", "skin.demo"), skin="skin.demo")
        failures = [("plugin.free", "1.0.0", "NOT_IN_OFFICIAL_INDEX", ""), ("plugin.base", "2.0.0", "NOT_IN_OFFICIAL_INDEX", ""),
                    ("skin.demo", "3.0.0", "NOT_IN_OFFICIAL_INDEX", ""), ("plugin.net", "4.0.0", "NETWORK", "")]
        parents = [("plugin.free", (), ()), ("plugin.parent", ("plugin.base",), ()), ("plugin.base", (), ()),
                   ("skin.demo", (), ()), ("plugin.net", (), ())]
        offered = [("plugin.free", "1.0.0"), ("plugin.base", "2.0.0"), ("skin.demo", "3.0.0")]
        rows = {r[0]: r for r in _failure_report(request, self.result(failures, parents, offered), offered)}
        self.assertEqual(("presented", "possible", ()), rows["plugin.free"][4:])
        self.assertEqual(("presented", "dependents", ("plugin.parent",)), rows["plugin.base"][4:])
        self.assertEqual(("presented", "blocked", ()), rows["skin.demo"][4:])
        self.assertEqual(("not_eligible", "n/a", ()), rows["plugin.net"][4:])      # graph-possible, but Create never offers it

    def test_eligibility_presentation_and_feasibility_are_separate(self):
        request = self.request(("plugin.a", "plugin.keep"))
        failures = [("plugin.a", "1.0.0", "NOT_IN_OFFICIAL_INDEX", ""), ("plugin.b", "1.0.0", "NOT_IN_OFFICIAL_INDEX", "")]
        parents = [("plugin.a", (), ()), ("plugin.b", (), ()), ("plugin.keep", (), ())]
        result = self.result(failures, parents, [("plugin.a", "1.0.0"), ("plugin.b", "1.0.0")])
        rows = {r[0]: r[4:] for r in _failure_report(request, result, [("plugin.a", "1.0.0")])}
        self.assertEqual(("presented", "possible", ()), rows["plugin.a"])
        self.assertEqual(("eligible", "n/a", ()), rows["plugin.b"])           # eligible, never presented: no graph claim
        rows = {r[0]: r[4] for r in _failure_report(request, result, ())}
        self.assertEqual({"plugin.a": "eligible", "plugin.b": "eligible"}, rows)

    def test_a_different_version_than_the_one_presented_is_not_presented(self):
        request = self.request(("plugin.a",))
        result = self.result([("plugin.a", "1.0.1", "NOT_IN_OFFICIAL_INDEX", "")], [("plugin.a", (), ())],
                             [("plugin.a", "1.0.1")])
        self.assertEqual("eligible", _failure_report(request, result, [("plugin.a", "1.0.0")])[0][4])

    def test_two_overlong_versions_never_share_a_placeholder_identity(self):
        """Supervisor finding: distinct versions beyond the display limit both normalize to the same placeholder."""
        request = self.request(("plugin.a", "plugin.keep"))
        long_a, long_b = "1." + "0" * 60, "2." + "0" * 60
        parents = [("plugin.a", (), ()), ("plugin.keep", (), ())]
        result = self.result([("plugin.a", long_b, "NOT_IN_OFFICIAL_INDEX", "")], parents, [("plugin.a", long_b)])
        rows = _failure_report(request, result, [("plugin.a", long_a)])         # a different, equally overlong pair
        self.assertEqual(("unknown", "n/a", ()), rows[0][4:])
        rows = _failure_report(request, result, [("plugin.a", long_b)])         # even the very same raw pair: unreliable
        self.assertEqual(("unknown", "n/a", ()), rows[0][4:])
        rows = _failure_report(request, result, [("plugin.a", UNREADABLE_VERSION)])
        self.assertEqual("unknown", rows[0][4])

    def test_a_placeholder_id_is_never_an_identity_key(self):
        request = self.request(("plugin.keep",))
        bad = "bad id " + SECRET
        result = self.result([(bad, "1.0.0", "NOT_IN_OFFICIAL_INDEX", "")], [("plugin.keep", (), ())], [(bad, "1.0.0")])
        rows = _failure_report(request, result, [(bad, "1.0.0"), (UNREADABLE_ID, "1.0.0")])
        self.assertEqual("unknown", rows[0][4])
        self.assertNotIn(SECRET, repr(rows))

    def test_a_versionless_row_is_simply_not_eligible(self):
        request = self.request(("plugin.keep",))
        result = self.result([("plugin.gone", "", "NOT_INSTALLED", "")], [("plugin.keep", (), ())])
        self.assertEqual("not_eligible", _failure_report(request, result, [("plugin.gone", "1.0.0")])[0][4])

    def test_a_presented_pair_that_later_fails_differently_stays_presented(self):
        request = self.request(("plugin.a",))
        result = self.result([("plugin.a", "1.0.0", "LOCAL_CAPTURE_REFUSED", "")], [("plugin.a", (), ())], [])
        self.assertEqual("presented", _failure_report(request, result, [("plugin.a", "1.0.0")])[0][4])

    def test_nothing_is_offered_without_candidates(self):
        rows = _failure_report(self.request(("plugin.free",)),
                               self.result([("plugin.free", "1.0.0", "NETWORK", "")], [("plugin.free", (), ())]))
        self.assertEqual("not_eligible", rows[0][4])

    def test_malformed_producer_values_are_normalized_in_rows_and_dependents(self):
        request = self.request(("plugin.parent", "plugin x"))
        result = self.result([(f"plugin {SECRET}", f"1 {SECRET}", "BOGUS", f"leak {SECRET}")],
                             [("plugin.parent", (f"plugin {SECRET}",), ())], [(f"plugin {SECRET}", f"1 {SECRET}")])
        rows = _failure_report(request, result)
        self.assertNotIn(SECRET, repr(rows))
        self.assertEqual((UNREADABLE_ID, UNREADABLE_VERSION, "UNKNOWN", ""), rows[0][:4])

    def test_rows_are_bounded_but_the_true_total_is_not(self):
        """Review blocker 4."""
        failures = [(f"plugin.n{i}", "1.0.0", "NETWORK", "") for i in range(55)]
        result = self.result(failures, [])
        self.assertEqual(50, len(_failure_report(self.request(()), result)))
        self.assertEqual(55, _failure_total(result))

    def test_a_broken_report_never_raises(self):
        self.assertEqual((), _failure_report(None, None))
        rows = _failure_report(None, SimpleNamespace(artifact_failures=(("plugin.a", "1", "NETWORK", ""),)))
        self.assertEqual("not_eligible", rows[0][4])
        self.assertEqual(0, _failure_total(None))


class DialogTextTests(unittest.TestCase):
    def dialogs(self):
        po = (__import__("pathlib").Path(__file__).resolve().parents[1]
              / "resources/language/resource.language.en_gb/strings.po").read_text()
        table = {int(i): t for i, t in re.findall(r'msgctxt "#(\d+)"\nmsgid "((?:[^"\\]|\\.)*)"', po)}
        dialogs = NativeDialogs.__new__(NativeDialogs)
        dialogs.addon = SimpleNamespace(getLocalizedString=lambda i: table[i])
        return dialogs, table

    def test_lines_name_each_add_on_version_reason_and_exclusion_state(self):
        dialogs, table = self.dialogs()
        rows = [("plugin.a", "1.0.0", "CONTENT_MISMATCH", "", "not_eligible", "n/a", ()),
                ("plugin.b", "2.0.0", "NOT_IN_OFFICIAL_INDEX", "", "presented", "dependents", ("plugin.c",)),
                ("skin.d", "3.0.0", "NOT_INSTALLED", "", "presented", "blocked", ()),
                ("plugin.e", "4.0.0", "NOT_IN_OFFICIAL_INDEX", "", "presented", "possible", ())]
        text = dialogs.failure_lines(rows)
        for expected in ("plugin.a 1.0.0", table[32946], "plugin.b 2.0.0", "plugin.c", "skin.d 3.0.0", table[32953],
                         table[32960], table[32958], table[32956]):
            self.assertIn(expected, text)
        self.assertEqual(1, text.count(table[32960]))          # only the not-offered one
        self.assertNotIn("can be left out of a build", text)   # no implied available action

    def test_an_eligible_but_unpresented_package_makes_no_offer_claim(self):
        dialogs, table = self.dialogs()
        text = dialogs.failure_lines([("plugin.a", "1.0.0", "NOT_IN_OFFICIAL_INDEX", "", "eligible", "n/a", ())])
        self.assertIn(table[32966], text)
        for forbidden in (32956, 32957, 32958, 32960):
            self.assertNotIn(table[forbidden].split("%")[0], text)

    def test_the_overflow_count_is_the_true_total_minus_the_rows_listed(self):
        dialogs, table = self.dialogs()
        limit = NativeDialogs._FAILURE_LIMIT
        rows = [(f"plugin.n{i}", "1.0.0", "NETWORK", "", "not_eligible", "n/a", ()) for i in range(limit)]
        text = dialogs.failure_lines(rows, limit + 5)
        self.assertIn(f"plugin.n{limit - 1} ", text)
        self.assertEqual(table[32959] % 5, text.splitlines()[-1])
        self.assertEqual(table[32959] % 3, dialogs.failure_lines(rows[:limit], limit + 3).splitlines()[-1])
        self.assertNotIn("more", dialogs.failure_lines(rows[:6], 6))
        # the bounded-rows case from the review: 55 true failures, rows capped by the workflow
        self.assertEqual(table[32959] % (55 - limit), dialogs.failure_lines(rows, 55).splitlines()[-1])

    def test_each_row_shows_its_fixed_detail_sentence_and_nothing_else(self):
        from resources.lib import failure_catalog as fc
        dialogs, _ = self.dialogs()
        text = dialogs.failure_lines([("plugin.a", "1.0.0", "INVALID_ARCHIVE", fc.D_COLLISION, "not_eligible", "n/a", ()),
                                      ("plugin.b", "1.0.0", "INVALID_ARCHIVE", f"leak {SECRET}", "not_eligible", "n/a", ())])
        self.assertIn(fc.D_COLLISION[:1].upper() + fc.D_COLLISION[1:] + ".", text)
        self.assertNotIn(SECRET, text)

    def test_malformed_rows_are_normalized_at_the_dialog(self):
        dialogs, table = self.dialogs()
        text = dialogs.failure_lines([(f"bad {SECRET}", f"1 {SECRET}", "WEIRD", f"leak {SECRET}", "presented",
                                       "dependents", (f"x {SECRET}",))])
        self.assertNotIn(SECRET, text)
        self.assertIn(table[32955], text)
        self.assertIn(UNREADABLE_ID, text)

    def test_an_unknown_offer_state_makes_no_claim(self):
        dialogs, table = self.dialogs()
        text = dialogs.failure_lines([("plugin.a", UNREADABLE_VERSION, "NOT_IN_OFFICIAL_INDEX", "", "unknown", "n/a", ())])
        self.assertIn(table[32967], text)
        for forbidden in (32956, 32958, 32960, 32966):
            self.assertNotIn(table[forbidden], text)

    def test_garbage_yields_nothing(self):
        dialogs, _ = self.dialogs()
        self.assertEqual("", dialogs.failure_lines([("short",)]))
        self.assertEqual("", dialogs.failure_lines(()))

    def test_every_reason_has_a_string(self):
        _, table = self.dialogs()
        for reason in FAILURE_REASONS - {"UNKNOWN"}:
            self.assertIn(NativeDialogs._FAILURE_TEXT[reason], table)


class PresentationTests(unittest.TestCase):
    """The failure summary goes to the scrollable page, with the OK dialog only as a fallback."""

    def build(self, information_raises=False):
        dialogs, table = DialogTextTests().dialogs()
        pages, oks = [], []
        def information(title, body, actions, focus=201):
            if information_raises:
                raise RuntimeError(SECRET)
            pages.append(body)
        dialogs.create_dialogs = SimpleNamespace(information=information)
        dialogs.dialog = SimpleNamespace(ok=lambda heading, body: oks.append(body))
        return dialogs, pages, oks

    def test_failures_use_the_scrollable_page(self):
        dialogs, pages, oks = self.build()
        dialogs.present_failure("headline\nrow")
        self.assertEqual((["headline\nrow"], []), (pages, oks))

    def test_a_page_that_cannot_open_falls_back_to_the_ok_dialog_without_leaking(self):
        dialogs, pages, oks = self.build(information_raises=True)
        dialogs.present_failure("headline\nrow")
        self.assertEqual(([], ["headline\nrow"]), (pages, oks))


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
        self.assertEqual("presented", rows["plugin.demo"][4])
        self.assertEqual(1, terminal.failure_total)
        mine = [m for m in logs if "addon_failure" in m and "addon=plugin.demo " in m]
        self.assertEqual(1, len(mine))
        self.assertIn("version=1.0.0 reason=NOT_IN_OFFICIAL_INDEX", mine[0])

    def test_no_consent_handler_means_eligible_not_presented(self):
        terminal, _ = self.run_create()
        self.assertEqual("eligible", {r[0]: r for r in terminal.failures}["plugin.demo"][4])

    def test_consent_presented_normally_marks_the_pair_presented_with_a_graph_verdict(self):
        seen = []
        self.base.workflow.confirm_local_capture = lambda candidates: seen.append(tuple(candidates)) or ()
        terminal, _ = self.run_create()
        row = {r[0]: r for r in terminal.failures}["plugin.demo"]
        self.assertEqual([(("plugin.demo", "1.0.0"),)], seen)
        self.assertEqual("presented", row[4])
        self.assertIn(row[5], {"possible", "dependents", "blocked"})

    def test_a_handler_that_raises_or_cancels_yields_no_failure_rows_and_no_offer_history(self):
        from resources.lib.create_workflow import CreateCancelled

        def boom(candidates):
            raise RuntimeError(SECRET)
        self.base.workflow.confirm_local_capture = boom
        terminal, _ = self.run_create()
        self.assertEqual((32732, ()), (terminal.string_id, terminal.failures))
        def cancel(candidates):
            raise CreateCancelled()
        self.base.workflow.confirm_local_capture = cancel
        terminal, _ = self.run_create()
        self.assertEqual((32923, ()), (terminal.string_id, terminal.failures))
        # nothing leaks into the next operation: with no handler the pair is only eligible
        self.base.workflow.confirm_local_capture = None
        terminal, _ = self.run_create()
        self.assertEqual("eligible", {r[0]: r for r in terminal.failures}["plugin.demo"][4])

    def test_second_pass_refusal_keeps_the_first_pass_presentation_and_nothing_carries_over(self):
        from resources.lib.local_capture import LocalCaptureRefusal
        backend = self.base.inventory

        def refuse(addon_id, version):
            raise LocalCaptureRefusal("installed add-on contains bytecode without shipped source")
        backend.capture_installed_artifact = refuse
        self.base.workflow.confirm_local_capture = lambda candidates: tuple(candidates)
        terminal, _ = self.run_create()
        row = {r[0]: r for r in terminal.failures}["plugin.demo"]
        self.assertEqual(("LOCAL_CAPTURE_REFUSED", "presented"), (row[2], row[4]))
        self.base.workflow.confirm_local_capture = None                          # the next operation starts clean
        terminal, _ = self.run_create()
        self.assertEqual("eligible", {r[0]: r for r in terminal.failures}["plugin.demo"][4])

    def test_the_dialog_path_lists_the_failure_and_the_overflow_count(self):
        self.base.workflow.confirm_local_capture = lambda candidates: ()
        terminal, _ = self.run_create()
        dialogs = DialogTextTests().dialogs()[0]
        text = dialogs.failure_lines(terminal.failures, terminal.failure_total)
        self.assertIn("plugin.demo 1.0.0", text)

    def test_a_capture_error_without_any_row_still_gets_one(self):
        """The completeness backstop: gaps with no producer row become UNKNOWN rows, never silence."""
        from unittest.mock import patch
        import dataclasses
        from resources.lib import create_capture
        real = create_capture.capture_frozen_build

        def stripped(*args, **kwargs):
            return dataclasses.replace(real(*args, **kwargs), failures=())
        with patch.object(create_capture, "capture_frozen_build", stripped):
            terminal, _ = self.run_create()
        self.assertEqual(32730, terminal.string_id)
        self.assertTrue(terminal.failures)
        self.assertEqual("UNKNOWN", terminal.failures[0][2])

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
