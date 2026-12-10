"""D-045: the approved 0.1.4 compatibility policy. Offline; every archive, installed tree and mirror is synthetic or an
authentic public shape examined in scratch (alternate umbrella root, case-only language folders, joystick descriptor).

Covered: alternate single archive roots, case-only collisions, content differences (customized add-ons), automatic
capture of repository-only add-ons, platform binary add-ons (exclusion only), stale stored/cached packages, hard
refusals that stay hard, the complete Create workflow (mixed captures, consent, exclusions, cancellation, second pass)
and downstream Install/Update/Repair acceptance of the newly eligible artifacts."""
import io
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from resources.lib import failure_catalog as fc
from resources.lib.addon_zip import case_collision_only, extract_package, publish_package, validated_root
from resources.lib.artifacts import ArtifactStore
from resources.lib.create_capture import CreateBuildCaptureEngine
from resources.lib.create_workflow import CreateBuildWorkflow, CreateCancelled, LocalCaptureDecision
from resources.lib.frozen import (
    ArtifactAcquirer, CaptureStatus, InMemoryInventoryBackend, RepositoryArtifactCollision,
    RepositoryArtifactMismatch, capture_frozen_build,
)
from resources.lib.local_capture import LOCAL_CAPTURE_SOURCE, LOCAL_REPOSITORY_CAPTURE_SOURCE, build_local_capture_zip
from resources.lib.official_repository import RepositoryArtifactRefusal
from tests.test_create_workflow import DEP, ROOT, SKIN, WorkflowTests
from tests.test_frozen import _xml as frozen_xml, _zip as frozen_zip
from tests.test_local_capture_fallback import ADDON, VERSION, FILENAME, LocalCaptureFixture
from tests.test_official_repository_artifacts import FakeMirror, _standard_index
from tests.test_real_world_compat import OriginFixture, zip_of
from tests.test_source_aware_acquisition import ALPHA, BETA, plain_xml, repo_xml

JOYSTICK = "peripheral.joystick"
JOYSTICK_XML = (Path(__file__).parent / "fixtures/kodi_builds/peripheral.joystick-21.1.23.addon.xml").read_bytes()


def duplicate_zip(root, files, repeated):
    out = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(out, "w") as z:
            for name, data in files.items():
                z.writestr(f"{root}/{name}", data)
            z.writestr(f"{root}/{repeated}", b"again")
            z.writestr(f"{root}/{repeated}", b"and again")
    return out.getvalue()


class AlternateRootTests(OriginFixture):
    UMBRELLA = "repository.umbrella"

    def archive(self, **extra):
        files = {"addon.xml": plain_xml(self.UMBRELLA, "2.2.6"), "lib.py": b"VALUE = 1\n", **extra}
        return zip_of("repository.umbrellaplug.github.io", files)

    def serve(self, archive):
        self.install_repository("repository.alpha", ALPHA)
        self.install(self.UMBRELLA, "2.2.6", origin="repository.alpha", xml=plain_xml(self.UMBRELLA, "2.2.6"))
        self.publish(ALPHA, [(self.UMBRELLA, "2.2.6", archive)], sidecar=False)
        return self.acquire(self.UMBRELLA, "2.2.6")

    def test_exact_alternate_root_is_accepted_and_stored_untouched(self):
        archive = self.archive()
        result = self.serve(archive)
        self.assertEqual((CaptureStatus.COMPLETE, "origin_repository"), (result.status, result.source))
        self.assertEqual(archive, self.store.read_bytes(result.metadata.sha256))      # original bytes never rewritten

    def test_alternate_root_with_different_content_is_a_content_difference_not_acceptance(self):
        result = self.serve(self.archive(**{"extra.py": b"x"}))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertEqual(("CONTENT_MISMATCH", fc.D_DIFF_MISSING), (result.reason, result.detail))

    def test_alternate_root_with_the_wrong_identity_is_a_hard_refusal(self):
        wrong = zip_of("repository.umbrellaplug.github.io", {"addon.xml": plain_xml("repository.other", "2.2.6"),
                                                            "lib.py": b"VALUE = 1\n"})
        result = self.serve(wrong)
        self.assertEqual(("INVALID_ARCHIVE", False), (result.reason, result.local_capture_eligible))

    def test_two_top_folders_stay_refused(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("a/addon.xml", plain_xml(self.UMBRELLA, "2.2.6"))
            z.writestr("b/lib.py", b"VALUE = 1\n")
        result = self.serve(out.getvalue())
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))

    def test_the_stored_alternate_root_package_installs_under_the_verified_id(self):
        result = self.serve(self.archive())
        data = self.store.read_bytes(result.metadata.sha256)
        self.assertEqual("repository.umbrellaplug.github.io", validated_root(data, self.UMBRELLA, "2.2.6").root)
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw).resolve()
            target = Path(tmp) / self.UMBRELLA
            publish_package(data, self.UMBRELLA, target, "2.2.6")
            self.assertEqual(b"VALUE = 1\n", (target / "lib.py").read_bytes())
            self.assertFalse((Path(tmp) / "repository.umbrellaplug.github.io").exists())
            extract_package(data, self.UMBRELLA, Path(tmp) / "unpacked", "2.2.6")
            self.assertTrue((Path(tmp) / "unpacked" / "addon.xml").is_file())


class CaseCollisionTests(OriginFixture):
    FILES = {"addon.xml": plain_xml("script.kodi.loguploader", "1.0.5"), "lib.py": b"VALUE = 1\n"}

    def colliding(self):
        files = dict(self.FILES)
        files["resources/language/resource.language.he_il/strings.po"] = b"a"
        files["resources/language/resource.language.he_IL/strings.po"] = b"b"
        return zip_of("script.kodi.loguploader", files)

    def test_the_classifier_separates_representation_from_hostile_structure(self):
        ident = ("script.kodi.loguploader", "1.0.5")
        self.assertTrue(case_collision_only(self.colliding(), *ident))
        self.assertFalse(case_collision_only(zip_of("script.kodi.loguploader", self.FILES), *ident))      # no collision
        self.assertFalse(case_collision_only(duplicate_zip("script.kodi.loguploader", self.FILES, "lib.py"), *ident))
        self.assertFalse(case_collision_only(zip_of("script.kodi.loguploader", {**self.FILES, "../x": b"1"}), *ident))
        self.assertFalse(case_collision_only(b"not a zip", *ident))
        wrong = zip_of("script.kodi.loguploader", {"addon.xml": plain_xml("other.addon", "1.0.5"), "A": b"1", "a": b"2"})
        self.assertFalse(case_collision_only(wrong, *ident))                                             # identity first

    def test_the_colliding_original_is_rejected_but_a_consented_copy_is_offered_and_taken(self):
        archive = self.colliding()
        offered = self.served("script.kodi.loguploader", "1.0.5", archive)
        self.assertEqual(("INVALID_ARCHIVE", fc.D_COLLISION, True),
                         (offered.reason, offered.detail, offered.local_capture_eligible))
        self.assertEqual([], [p for p in (self.store_root / "artifacts").glob("*.zip")] if (self.store_root / "artifacts").exists() else [])
        taken = self.acquire("script.kodi.loguploader", "1.0.5", approvals=(("script.kodi.loguploader", "1.0.5"),),
                             fresh=True)
        self.assertEqual((CaptureStatus.COMPLETE, "installed_local_capture"), (taken.status, taken.source))

    def test_exact_repeated_entries_are_never_a_fallback(self):
        archive = duplicate_zip("script.kodi.loguploader", self.FILES, "resources/x.txt")
        result = self.served("script.kodi.loguploader", "1.0.5", archive)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))
        self.assertEqual(("INVALID_ARCHIVE", fc.D_DOWNLOAD_INVALID), (result.reason, result.detail))


class CustomizedAddOnTests(OriginFixture):
    def test_repository_add_on_that_differs_is_captured_automatically(self):
        self.install_repository("repository.beta", BETA)
        self.install("repository.gamma", "1.0.0", xml=repo_xml("repository.gamma", ALPHA), origin="repository.beta")
        other = zip_of("repository.gamma", {"addon.xml": repo_xml("repository.gamma", ALPHA), "lib.py": b"OTHER = 2\n"})
        self.publish(BETA, [("repository.gamma", "1.0.0", other)], sidecar=False)
        result = self.acquire("repository.gamma", "1.0.0")
        self.assertEqual((CaptureStatus.COMPLETE, LOCAL_REPOSITORY_CAPTURE_SOURCE), (result.status, result.source))

    def test_ordinary_add_on_is_offered_and_never_captured_without_its_exact_pair(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.mod", "1.0.0", origin="repository.alpha", lib=b"VALUE = 2  # edited code\n")
        original = zip_of("plugin.mod", {"addon.xml": plain_xml("plugin.mod", "1.0.0"), "lib.py": b"VALUE = 1\n"})
        self.publish(ALPHA, [("plugin.mod", "1.0.0", original)], sidecar=False)
        for approvals in ((), (("plugin.mod", "2.0.0"),), (("plugin.other", "1.0.0"),)):
            result = self.acquire("plugin.mod", "1.0.0", approvals=approvals, fresh=True)
            self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, True, "CONTENT_MISMATCH"),
                             (result.status, result.local_capture_eligible, result.reason))
            self.assertNotIn("customiz", result.detail.lower())              # never claims to know why files differ
            self.assertNotIn("corrupt", result.detail.lower())
        taken = self.acquire("plugin.mod", "1.0.0", approvals=(("plugin.mod", "1.0.0"),), fresh=True)
        self.assertEqual(LOCAL_CAPTURE_SOURCE, taken.metadata.source)
        data = self.store.read_bytes(taken.metadata.sha256) if taken.source == "artifact_store" else None
        self.assertIsNone(data)                                              # fresh store: nothing silently reused
        with tempfile.TemporaryDirectory() as raw:                           # downstream: the copy installs as is
            tmp = Path(raw).resolve()
            store = ArtifactStore(Path(tmp) / "s")
            again = ArtifactAcquirer(store, self.backend(), (("plugin.mod", "1.0.0"),)).acquire("plugin.mod", "1.0.0")
            blob = store.read_bytes(again.metadata.sha256)
            publish_package(blob, "plugin.mod", Path(tmp) / "plugin.mod", "1.0.0")
            self.assertIn(b"edited code", (Path(tmp) / "plugin.mod" / "lib.py").read_bytes())

    def test_a_genuine_integrity_failure_outranks_a_content_difference(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.mod", "1.0.0", origin="repository.alpha", lib=b"VALUE = 2\n")
        original = zip_of("plugin.mod", {"addon.xml": plain_xml("plugin.mod", "1.0.0"), "lib.py": b"VALUE = 1\n"})
        self.publish(ALPHA, [("plugin.mod", "1.0.0", original)], sidecar=True)
        self.mirror.route(ALPHA, "/zips/plugin.mod/plugin.mod-1.0.0.zip.md5", body=b"0" * 32 + b"  plugin.mod-1.0.0.zip\n")
        result = self.acquire("plugin.mod", "1.0.0", approvals=(("plugin.mod", "1.0.0"),), fresh=True)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))


class StalePackageTests(LocalCaptureFixture):
    """A stored or cached package never silently replaces the installed content."""

    def test_a_stored_local_copy_is_not_reused_after_the_installed_files_change(self):
        first = self.acquire_local()
        self.assertEqual(LOCAL_CAPTURE_SOURCE, first.source)
        self.assertEqual("artifact_store", self.acquire_local().source)          # unchanged: the store still serves it
        (self.home / ADDON / "lib.py").write_bytes(b"VALUE = 3  # edited again\n")
        offered = ArtifactAcquirer(self.store, self.backend(), ()).acquire(ADDON, VERSION)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, True), (offered.status, offered.local_capture_eligible))
        second = self.acquire_local()
        self.assertEqual((CaptureStatus.COMPLETE, LOCAL_CAPTURE_SOURCE), (second.status, second.source))
        self.assertNotEqual(first.metadata.sha256, second.metadata.sha256)
        self.assertEqual(2, len(self.store.find_all(ADDON, VERSION)))
        self.assertEqual(second.metadata.sha256, ArtifactAcquirer(self.store, self.backend(), ()).acquire(
            ADDON, VERSION).metadata.sha256)                                      # the matching copy is found again

    def test_a_cached_package_that_differs_from_the_installed_files_is_skipped(self):
        (self.packages / FILENAME).write_bytes(self.archive)
        (self.home / ADDON / "lib.py").write_bytes(b"VALUE = 9\n")
        result = ArtifactAcquirer(ArtifactStore(self.base / "other"), self.backend(), ()).acquire(ADDON, VERSION)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, True), (result.status, result.local_capture_eligible))

    def test_an_unreadable_comparison_keeps_the_previous_behavior(self):
        backend = self.backend()
        with mock.patch.object(backend, "installed_content_matches", return_value=None):
            self.acquire_local(backend)
            self.assertEqual("artifact_store", self.acquire_local(backend).source)


class PlatformBinaryCaptureTests(unittest.TestCase):
    def capture(self, application, excluded=()):
        rows = [{"addonid": JOYSTICK, "version": "21.1.23", "enabled": True, "installed": True, "type": "kodi.peripheral",
                 "path": f"special://{'xbmc' if application else 'home'}/addons/{JOYSTICK}/"}]
        backend = InMemoryInventoryBackend(rows, {JOYSTICK: JOYSTICK_XML},
                                           application_addon_ids=(JOYSTICK,) if application else ())
        with tempfile.TemporaryDirectory() as tmp:
            return capture_frozen_build(backend=backend, store=ArtifactStore(Path(tmp) / "s"), build_id="b", name="b",
                                        created_at="2026-12-10T00:00:00Z", root_addon_ids=(JOYSTICK,),
                                        excluded_addon_ids=excluded)

    def test_both_origins_offer_exclusion_only(self):
        for application in (False, True):
            with self.subTest(application=application):
                captured = self.capture(application)
                self.assertEqual(((JOYSTICK, "21.1.23"),), captured.exclusion_only_candidates)
                self.assertEqual((), captured.local_capture_candidates)          # never offered for packaging
                self.assertEqual([(JOYSTICK, "METADATA_INVALID", fc.D_PLATFORM_BINARY)],
                                 [(f.addon_id, f.reason, f.detail) for f in captured.failures])

    def test_a_builtin_minversion_that_is_not_a_binary_interface_is_not_offered(self):
        xml = b'<addon id="plugin.x" version="1.0.0" name="x"><requires><import addon="xbmc.python" ' \
              b'minversion="3.0.0" version="3.0.0"/></requires></addon>'
        rows = [{"addonid": "plugin.x", "version": "1.0.0", "enabled": True, "installed": True, "type": "xbmc.python.script"}]
        with tempfile.TemporaryDirectory() as tmp:
            captured = capture_frozen_build(
                backend=InMemoryInventoryBackend(rows, {"plugin.x": xml}), store=ArtifactStore(Path(tmp) / "s"),
                build_id="b", name="b", created_at="2026-12-10T00:00:00Z", root_addon_ids=("plugin.x",))
        self.assertEqual((), captured.exclusion_only_candidates)
        self.assertEqual(fc.D_BUILTIN_MINVERSION, captured.failures[0].detail)


class PolicyBackend(InMemoryInventoryBackend):
    """Scripted per-add-on acquisition outcomes for whole-workflow tests."""

    def __init__(self, *args, behaviors, **kwargs):
        super().__init__(*args, **kwargs)
        self.behaviors = behaviors
        self.captured = []

    def get_repository_artifact(self, addon_id, version):
        behavior = self.behaviors.get(addon_id)
        if behavior == "mismatch":
            raise RepositoryArtifactMismatch("installed add-on content differs from the official archive [changed]")
        if behavior == "collision":
            raise RepositoryArtifactCollision("official archive has case-colliding entries")
        if behavior == "checksum":
            raise RepositoryArtifactRefusal("archive checksum did not match")
        return None

    def capture_installed_artifact(self, addon_id, version):
        self.captured.append(addon_id)
        data, _ = build_local_capture_zip(addon_id, {("addon.xml",): frozen_xml(addon_id, version),
                                                     ("main.py",): b"edited = 1\n"})
        return f"{addon_id}-{version}.zip", data


class CreateWorkflowPolicyTests(unittest.TestCase):
    def build(self, behaviors, *, joystick="optional"):
        base = WorkflowTests("test_all_eligible_selected_and_private_on")
        base.setUp()
        self.addCleanup(base.doCleanups)
        imports = [(DEP, "1.0.0", False)]
        xml = frozen_xml(ROOT, imports=tuple(imports))
        if joystick:
            optional = ' optional="true"' if joystick == "optional" else ""
            xml = xml.replace(b"</requires>", f'<import addon="{JOYSTICK}" version="21.1.23"{optional}/></requires>'.encode())
        rows = [dict(r) for r in base.inventory.addons] + [
            {"addonid": JOYSTICK, "version": "21.1.23", "enabled": True, "type": "kodi.peripheral"}]
        docs = {ROOT: xml, DEP: frozen_xml(DEP), SKIN: frozen_xml(SKIN), JOYSTICK: JOYSTICK_XML}
        cached = (SKIN,) if DEP in behaviors else (SKIN, DEP)          # a scripted add-on has no usable cached package
        cache = {(a, "1.0.0"): ((a + ".zip", frozen_zip(a)),) for a in cached}
        backend = PolicyBackend(rows, docs, package_cache=cache, behaviors=behaviors)
        base.inventory = backend
        base.engine = CreateBuildCaptureEngine(inventory=backend, artifact_store=base.artifacts,
                                               configuration=base.config, inspect_state=lambda: base.state)
        base.factory.return_value = base.engine
        base.workflow = CreateBuildWorkflow(
            inventory=backend, inspect_state=lambda: base.state, library=base.library, engine_factory=base.factory,
            private_store_factory=base.private_factory, catalog=base.workflow.catalog, clock=base.clock)
        base.session = base.workflow.open("Current device")
        base.session.name = "My Build"
        base.session.include_private = False
        self.base, self.backend = base, backend
        return base

    def run_create(self):
        return self.base.workflow.execute(self.base.workflow.preview(self.base.session))

    def test_mixed_captures_consent_and_binary_exclusion_save_one_build(self):
        self.build({ROOT: "mismatch", DEP: "collision"})
        asked = {}
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: asked.setdefault("copy", tuple(c)) and tuple(c)
        wf.confirm_exclusion_only = lambda c: asked.setdefault("binary", tuple(c)) and tuple(c)
        terminal = self.run_create()
        self.assertEqual(32736, terminal.string_id)
        self.assertEqual(((ROOT, "1.0.0"), (DEP, "1.0.0")), asked["copy"])
        self.assertEqual(((JOYSTICK, "21.1.23"),), asked["binary"])          # never in the packaging question
        self.assertEqual(2, terminal.local_copy_count)
        self.assertEqual(sorted((DEP, ROOT)), sorted(self.backend.captured))   # joystick was never packaged
        self.assertIn(JOYSTICK, terminal.excluded_ids)
        self.assertEqual(1, len(self.base.entries()))

    def test_cancelling_the_binary_question_stops_everything(self):
        self.build({ROOT: "mismatch"})
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: tuple(c)

        def cancel(candidates):
            raise CreateCancelled()
        wf.confirm_exclusion_only = cancel
        terminal = self.run_create()
        self.assertEqual((32923, []), (terminal.string_id, list(self.base.entries())))
        self.assertEqual([], self.backend.captured)

    def test_without_an_exclusion_handler_the_binary_add_on_is_only_eligible(self):
        self.build({ROOT: "mismatch"})
        self.base.workflow.confirm_local_capture = lambda c: tuple(c)
        terminal = self.run_create()
        self.assertNotEqual(32736, terminal.string_id)
        rows = {r[0]: r for r in terminal.failures}
        self.assertEqual("eligible", rows[JOYSTICK][4])
        self.assertEqual(fc.D_PLATFORM_BINARY, rows[JOYSTICK][3])

    def test_an_exclusion_answer_for_an_unoffered_pair_excludes_nothing(self):
        self.build({})
        wf = self.base.workflow
        wf.confirm_exclusion_only = lambda c: ((JOYSTICK, "1.0.0"), (DEP, "1.0.0"))
        terminal = self.run_create()
        self.assertNotEqual(32736, terminal.string_id)
        self.assertEqual([], list(self.base.entries()))
        self.assertEqual("presented", {r[0]: r for r in terminal.failures}[JOYSTICK][4])

    def test_a_required_binary_dependency_drops_its_dependents_only_after_confirmation(self):
        self.build({}, joystick="required")
        wf = self.base.workflow
        wf.confirm_exclusion_only = lambda c: tuple(c)
        seen = []
        wf.confirm_exclusions = lambda excluded, dependents: seen.append((excluded, dependents)) or False
        terminal = self.run_create()
        self.assertEqual([((JOYSTICK,), (ROOT,))], seen)
        self.assertEqual((32923, []), (terminal.string_id, list(self.base.entries())))

    def test_declining_the_copies_while_excluding_the_binary_still_fails_honestly(self):
        self.build({ROOT: "mismatch"})
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: ()
        wf.confirm_exclusion_only = lambda c: tuple(c)
        terminal = self.run_create()
        self.assertEqual([], list(self.base.entries()))
        rows = {r[0]: r for r in terminal.failures}
        self.assertEqual(("CONTENT_MISMATCH", "presented"), (rows[ROOT][2], rows[ROOT][4]))
        self.assertEqual([], self.backend.captured)

    def test_a_hard_refusal_is_never_offered_even_beside_fallback_eligible_add_ons(self):
        self.build({ROOT: "mismatch", DEP: "checksum"}, joystick=None)
        asked = []
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: asked.append(tuple(c)) or tuple(c)
        terminal = self.run_create()
        self.assertEqual([((ROOT, "1.0.0"),)], asked)
        self.assertNotEqual(32736, terminal.string_id)
        rows = {r[0]: r for r in terminal.failures}
        self.assertEqual("not_eligible", rows[DEP][4])
        self.assertNotIn(DEP, self.backend.captured)

    def test_a_decision_object_with_an_approved_copy_works_with_the_binary_answer(self):
        self.build({ROOT: "mismatch"}, joystick="optional")
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: LocalCaptureDecision(((ROOT, "1.0.0"),), ())
        wf.confirm_exclusion_only = lambda c: tuple(c)
        terminal = self.run_create()
        self.assertEqual(32736, terminal.string_id)
        self.assertEqual([ROOT], self.backend.captured)

    def test_a_second_pass_never_reapplies_an_answer_to_a_changed_version(self):
        self.build({ROOT: "mismatch"})
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: ((ROOT, "9.9.9"),)               # not the offered pair: authorises nothing
        wf.confirm_exclusion_only = lambda c: tuple(c)
        terminal = self.run_create()
        self.assertNotEqual(32736, terminal.string_id)
        self.assertEqual([], self.backend.captured)


class DialogWiringTests(unittest.TestCase):
    def test_exclusion_dialog_offers_no_packaging_choice_and_cancel_stops_create(self):
        from resources.lib.ui.native_dialogs import NativeDialogs
        from tests.test_create_workflow import CreateAddon
        class Strings(CreateAddon):
            def getLocalizedString(self, identifier):
                return "ask %s %s" if identifier == 32968 else super().getLocalizedString(identifier)

        answers = iter(["exclude", "cancel", "exclude"])
        dialogs = SimpleNamespace(exclusion_choice=mock.Mock(side_effect=lambda *a, **k: next(answers)),
                                  consent=mock.Mock(side_effect=AssertionError("never a packaging consent")))
        ui = NativeDialogs(Strings(), mock.Mock(), lambda ms: None, create_dialogs=dialogs)
        with self.assertRaises(CreateCancelled):
            ui.confirm_exclusion_only(((JOYSTICK, "21.1.23"), ("peripheral.other", "1.0.0"), ("peripheral.third", "1.0")))
        self.assertEqual(2, dialogs.exclusion_choice.call_count)
        dialogs.exclusion_choice.side_effect = lambda *a, **k: "exclude"
        self.assertEqual(((JOYSTICK, "21.1.23"),), ui.confirm_exclusion_only(((JOYSTICK, "21.1.23"),)))

    def test_the_page_has_exactly_exclude_and_cancel(self):
        from resources.lib.ui.create_dialogs import CreateDialogs
        from tests.test_create_workflow import CreateAddon
        pages = []

        def show(page):
            pages.append(page)
            return "exclude"
        dialogs = CreateDialogs(CreateAddon(), show=show)
        self.assertEqual("exclude", dialogs.exclusion_choice("body"))
        self.assertEqual(["exclude", "cancel"], [a[0] for a in pages[0].actions])
        self.assertEqual("cancel", CreateDialogs(CreateAddon(), show=lambda p: "package").exclusion_choice("b"))


if __name__ == "__main__":
    unittest.main()
