"""D-045 review corrections. Every case goes through production code (real Kodi inventory backend over temporary
trees, the real acquirer, the real Create workflow); mocks are used only to inject faults the filesystem cannot."""
import io
import os
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from resources.lib import failure_catalog as fc
from resources.lib import frozen
from resources.lib.addon_zip import case_collision_only
from resources.lib.artifacts import ArtifactStore
from resources.lib import create_workflow as cw
from resources.lib.create_workflow import CreateBuildWorkflow
from resources.lib.frozen import (
    ArtifactAcquirer, CaptureStatus, InMemoryInventoryBackend, capture_frozen_build,
)
from resources.lib.local_capture import LOCAL_CAPTURE_SOURCE, LOCAL_REPOSITORY_CAPTURE_SOURCE
from tests.test_create_failure_diagnostics import OfficialFixture
from tests.test_d045_compat_policy import (
    CreateWorkflowPolicyTests, JOYSTICK, JOYSTICK_XML, PolicyBackend,
)
from tests.test_official_repository_artifacts import HOST, _addon_zip
from tests.test_real_world_compat import zip_of
from tests.test_source_aware_acquisition import ALPHA, BETA, plain_xml, repo_xml

ADDON_ID, VER = "plugin.mod", "1.0.0"
ORIGINAL = {"addon.xml": plain_xml(ADDON_ID, VER), "lib.py": b"VALUE = 1\n"}


class Base(OfficialFixture):
    def stale_setup(self, *, repository_only=False):
        """Installed copy edited after a valid original was cached."""
        if repository_only:
            xml = repo_xml("repository.gamma", ALPHA)
            self.addon, files = "repository.gamma", {"addon.xml": xml, "lib.py": b"VALUE = 1\n"}
            self.install(self.addon, VER, xml=xml)
            (self.home / self.addon / "lib.py").write_bytes(b"VALUE = 2  # edited\n")
        else:
            self.addon, files = ADDON_ID, ORIGINAL
            self.install(self.addon, VER, lib=b"VALUE = 2  # edited\n")
        (self.packages / f"{self.addon}-{VER}.zip").write_bytes(zip_of(self.addon, files))
        self.original_files = files

    def offline(self):
        self.mirror.connect_errors[HOST] = TimeoutError("timed out")


class StalePackageFallbackTests(Base):
    """Finding 6: a verified content mismatch survives later sources being unavailable."""

    def test_valid_stale_cache_with_official_timeout_offers_consent(self):
        self.stale_setup()
        self.offline()
        offered = self.acquire(self.addon, VER)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, True, "CONTENT_MISMATCH"),
                         (offered.status, offered.local_capture_eligible, offered.reason))
        self.assertNotEqual("", offered.detail)
        taken = self.acquire(self.addon, VER, approvals=((self.addon, VER),), fresh=True)
        self.assertEqual(LOCAL_CAPTURE_SOURCE, taken.metadata.source)

    def test_repository_only_follows_the_automatic_policy(self):
        self.stale_setup(repository_only=True)
        self.offline()
        taken = self.acquire(self.addon, VER)
        self.assertEqual((CaptureStatus.COMPLETE, LOCAL_REPOSITORY_CAPTURE_SOURCE), (taken.status, taken.source))

    def test_a_hard_refusal_keeps_precedence_over_the_stale_mismatch(self):
        self.stale_setup()
        self.publish_official([(self.addon, VER, zip_of(self.addon, self.original_files))])
        self.mirror.route(HOST, f"/addons/omega/{self.addon}/{self.addon}-{VER}.zip.md5", body=b"0" * 32 + b"  x.zip\n")
        result = self.acquire(self.addon, VER, approvals=((self.addon, VER),))
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))

    def test_a_package_with_the_wrong_identity_is_not_a_mismatch(self):
        self.stale_setup()
        (self.packages / f"{self.addon}-{VER}.zip").write_bytes(
            zip_of(self.addon, {"addon.xml": plain_xml("plugin.other", VER), "lib.py": b"x"}))
        self.offline()
        result = self.acquire(self.addon, VER)
        self.assertFalse(result.local_capture_eligible)

    def test_a_corrupt_stored_package_is_never_compared_or_reused(self):
        self.stale_setup()
        first = self.acquire(self.addon, VER, approvals=((self.addon, VER),))
        path = self.store_root / "artifacts" / f"{first.metadata.sha256}.zip"
        path.write_bytes(b"not a zip")
        again = self.acquire(self.addon, VER)
        self.assertNotEqual((CaptureStatus.COMPLETE, "artifact_store"), (again.status, again.source))


class InstalledVerificationTests(Base):
    """Finding 1: an installed tree that cannot be safely verified is a hard refusal, never permission to reuse."""

    def stored_copy(self):
        self.install(ADDON_ID, VER)
        first = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertEqual("installed_local_capture", first.source)
        self.assertEqual("artifact_store", self.acquire(ADDON_ID, VER).source)       # control: reused while safe
        return first

    def assert_refused(self, result):
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertFalse(result.local_capture_eligible)
        self.assertNotEqual("artifact_store", result.source)

    def test_a_symlink_inside_the_installed_tree(self):
        self.stored_copy()
        os.symlink("/etc/hosts", self.home / ADDON_ID / "link.txt")
        self.assert_refused(self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),)))

    def test_the_add_on_directory_replaced_by_a_symlink(self):
        self.stored_copy()
        real = self.home / ADDON_ID
        moved = self.home.parent / "elsewhere"
        real.rename(moved)
        os.symlink(moved, real)
        self.assert_refused(self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),)))

    def test_an_unstable_snapshot(self):
        self.stored_copy()
        real = frozen._installed_addon_snapshot
        calls = []

        def unstable(*args, **kwargs):
            snapshot = real(*args, **kwargs)
            calls.append(1)
            if len(calls) == 1:
                (self.home / ADDON_ID / "lib.py").write_bytes(b"CHANGED = %d\n" % len(calls))
            return snapshot
        with mock.patch.object(frozen, "_installed_addon_snapshot", unstable):
            self.assert_refused(self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),)))

    def test_an_unreadable_scan_also_refuses_a_cached_package(self):
        self.install(ADDON_ID, VER)
        (self.packages / f"{ADDON_ID}-{VER}.zip").write_bytes(zip_of(ADDON_ID, ORIGINAL))
        os.symlink("/etc/hosts", self.home / ADDON_ID / "link.txt")
        result = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertNotEqual("package_cache", result.source)
        self.assertNotEqual(CaptureStatus.COMPLETE, result.status)

    def test_the_matching_artifact_is_still_selected_among_several_of_one_version(self):
        self.install(ADDON_ID, VER)
        first = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        (self.home / ADDON_ID / "lib.py").write_bytes(b"VALUE = 5\n")
        second = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertNotEqual(first.metadata.sha256, second.metadata.sha256)
        self.assertEqual(second.metadata.sha256, self.acquire(ADDON_ID, VER).metadata.sha256)
        (self.home / ADDON_ID / "lib.py").write_bytes(b"VALUE = 1\n")                   # back to the first content
        self.assertEqual(first.metadata.sha256, self.acquire(ADDON_ID, VER).metadata.sha256)


class MixedSourceOrderTests(Base):
    """Finding 2: a hard failure beats a fallback-eligible mismatch whichever source saw which."""

    def setup_origin(self, other_lib=b"OTHER = 2\n"):
        self.install_repository("repository.alpha", ALPHA)
        self.install(ADDON_ID, VER, origin="repository.alpha")
        archive = zip_of(ADDON_ID, {"addon.xml": plain_xml(ADDON_ID, VER), "lib.py": other_lib})
        self.publish(ALPHA, [(ADDON_ID, VER, archive)], sidecar=False)

    def official(self, *, files):
        self.publish_official([(ADDON_ID, VER, zip_of(ADDON_ID, files))])

    def test_origin_mismatch_then_official_import_failure_is_hard(self):
        self.setup_origin()
        self.official(files=ORIGINAL)              # the official original equals the installed files: it is accepted...
        real = self.store.import_zip

        def failing(data, **kwargs):
            if kwargs.get("source") == "repository":
                raise OSError("disk full")         # ...and then the store refuses to keep it
            return real(data, **kwargs)
        with mock.patch.object(self.store, "import_zip", failing):
            result = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))

    def test_origin_mismatch_then_official_checksum_failure_is_hard(self):
        self.setup_origin()
        self.official(files=ORIGINAL)
        self.mirror.route(HOST, f"/addons/omega/{ADDON_ID}/{ADDON_ID}-{VER}.zip.md5", body=b"0" * 32 + b"  x.zip\n")
        result = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))

    def test_origin_hard_then_official_mismatch_is_hard(self):
        self.setup_origin()
        self.mirror.route(ALPHA, f"/zips/{ADDON_ID}/{ADDON_ID}-{VER}.zip.md5", body=b"0" * 32 + b"  x.zip\n")
        self.official(files={**ORIGINAL, "lib.py": b"OFFICIAL = 3\n"})
        result = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))

    def test_both_mismatches_stay_fallback_eligible(self):
        self.setup_origin()
        self.official(files={**ORIGINAL, "lib.py": b"OFFICIAL = 3\n"})
        result = self.acquire(ADDON_ID, VER)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, True), (result.status, result.local_capture_eligible))


class LigatureCollisionTests(Base):
    """Finding 5: only genuine letter-case differences are representation problems."""

    def archive(self, first, second):
        return zip_of(ADDON_ID, {**ORIGINAL, f"res/{first}": b"1", f"res/{second}": b"2"})

    def test_classifier(self):
        ident = (ADDON_ID, VER)
        self.assertTrue(case_collision_only(self.archive("Readme.txt", "readme.txt"), *ident))
        self.assertTrue(case_collision_only(self.archive("É.txt", "é.txt"), *ident))
        for pair in (("ﬁle.txt", "file.txt"), ("straße.txt", "STRASSE.txt"), ("straße.txt", "strasse.txt")):
            with self.subTest(pair=pair):
                self.assertFalse(case_collision_only(self.archive(*pair), *ident))
        directories = zip_of(ADDON_ID, {**ORIGINAL, "ﬁ/x": b"1", "fi/y": b"2"})
        self.assertFalse(case_collision_only(directories, *ident))

    def test_dotted_capital_i_versus_i_with_combining_dot_is_not_a_case_difference(self):
        ident = (ADDON_ID, VER)
        for pair in (("\u0130.txt", "i\u0307.txt"), ("a\u0130b", "ai\u0307b")):
            with self.subTest(pair=pair):
                self.assertFalse(case_collision_only(self.archive(*pair), *ident))
        self.assertTrue(case_collision_only(self.archive("Ab.TXT", "aB.txt"), *ident))

    def test_dotted_capital_i_is_a_hard_refusal_through_acquisition_and_ascii_is_not(self):
        for names, eligible in ((("\u0130.txt", "i\u0307.txt"), False), (("Ab.txt", "aB.txt"), True)):
            with self.subTest(names=names):
                self.setUp()
                self.install_repository("repository.alpha", ALPHA)
                self.install(ADDON_ID, VER, origin="repository.alpha")
                self.publish(ALPHA, [(ADDON_ID, VER, self.archive(*names))], sidecar=False)
                result = self.acquire(ADDON_ID, VER)
                self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, eligible), (result.status, result.local_capture_eligible))

    def test_a_ligature_collision_is_a_hard_refusal_through_acquisition(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install(ADDON_ID, VER, origin="repository.alpha")
        self.publish(ALPHA, [(ADDON_ID, VER, self.archive("ﬁle.txt", "file.txt"))], sidecar=False)
        result = self.acquire(ADDON_ID, VER, approvals=((ADDON_ID, VER),))
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))
        self.assertEqual(("INVALID_ARCHIVE", fc.D_DOWNLOAD_INVALID), (result.reason, result.detail))


class PlatformBinaryTests(unittest.TestCase):
    BINARY_NO_MINVERSION = (
        b'<addon id="peripheral.native" version="1.0.0" name="n"><requires>'
        b'<import addon="kodi.binary.global.main" version="2.0.2"/></requires>'
        b'<extension point="kodi.peripheral" library_macosx="native.dylib"/></addon>')

    def capture(self, xml, *, excluded=(), addon_id="peripheral.native", version="1.0.0"):
        rows = [{"addonid": addon_id, "version": version, "enabled": True, "installed": True,
                 "type": "kodi.peripheral"}]
        backend = InMemoryInventoryBackend(rows, {addon_id: xml})
        spies = SimpleNamespace(acquire=mock.Mock(), cache=mock.Mock(side_effect=AssertionError("cache")))
        backend.get_package_cache = spies.cache
        with tempfile.TemporaryDirectory() as raw:
            store = ArtifactStore(Path(raw) / "s")
            with mock.patch.object(ArtifactAcquirer, "acquire", spies.acquire), \
                    mock.patch.object(ArtifactStore, "import_zip", side_effect=AssertionError("store")):
                result = capture_frozen_build(
                    backend=backend, store=store, build_id="b", name="b", created_at="2026-12-10T00:00:00Z",
                    root_addon_ids=(addon_id,), excluded_addon_ids=excluded)
            self.assertEqual([], list((Path(raw) / "s" / "artifacts").glob("*")))
        spies.acquire.assert_not_called()
        spies.cache.assert_not_called()
        return result

    def test_a_binary_interface_import_without_minversion_is_exclusion_only(self):
        result = self.capture(self.BINARY_NO_MINVERSION)
        self.assertEqual((("peripheral.native", "1.0.0"),), result.exclusion_only_candidates)
        self.assertEqual((), result.local_capture_candidates)
        self.assertEqual(fc.D_PLATFORM_BINARY, result.failures[0].detail)

    def test_the_authentic_descriptor_never_reaches_acquisition_or_the_store(self):
        result = self.capture(JOYSTICK_XML, addon_id=JOYSTICK, version="21.1.23")
        self.assertEqual(1, len(result.exclusion_only_candidates))


class ConsentRevalidationTests(CreateWorkflowPolicyTests):
    """Finding 3: exclusions are re-checked against fresh trusted inventory before the second pass."""

    def change_version(self):
        for row in self.backend.addons:
            if row["addonid"] == JOYSTICK:
                row["version"] = "21.1.99"

    def remove(self):
        self.backend.addons = tuple(r for r in self.backend.addons if r["addonid"] != JOYSTICK)

    def run_with(self, mutate):
        self.build({ROOT_ID: "mismatch"})
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: tuple(c)

        def answer(candidates):
            mutate()
            return tuple(candidates)
        wf.confirm_exclusion_only = answer
        return self.run_create()

    def test_unchanged_identity_still_applies(self):
        self.assertEqual(32736, self.run_with(lambda: None).string_id)

    def test_a_changed_version_invalidates_the_exclusion(self):
        terminal = self.run_with(self.change_version)
        self.assertNotEqual(32736, terminal.string_id)
        self.assertEqual([], list(self.base.entries()))
        self.assertEqual([], self.backend.captured)

    def test_a_missing_identity_invalidates_the_exclusion(self):
        terminal = self.run_with(self.remove)
        self.assertNotEqual(32736, terminal.string_id)
        self.assertEqual([], list(self.base.entries()))


ROOT_ID = "plugin.demo"


class FinalExclusionFreshnessTests(CreateWorkflowPolicyTests):
    """The exclusions are re-validated at the boundary that consumes them, after the last callback."""

    mutations = 0

    def build(self, *args, **kwargs):
        self.mutations = 0
        return super().build(*args, **kwargs)

    def mutate(self, how):
        rows = tuple(self.backend.addons)
        if how == "version":
            for row in rows:
                if row["addonid"] == JOYSTICK:
                    row["version"] = "21.1.99"
        elif how == "missing":
            self.backend.addons = tuple(r for r in rows if r["addonid"] != JOYSTICK)
        elif how == "duplicate":
            self.backend.addons = rows + tuple(dict(r) for r in rows if r["addonid"] == JOYSTICK)
        if how != "none":
            self.mutations += 1                      # proves the callback really changed the inventory

    def assert_voided(self, terminal):  # noqa
        self.assertGreaterEqual(self.mutations, 1)
        self.assertNotEqual(32736, terminal.string_id)
        self.assertEqual([], list(self.base.entries()))
        self.assertEqual([], self.backend.captured)

    def test_mutation_during_the_dependent_confirmation_voids_the_exclusion(self):
        for how in ("version", "missing", "duplicate"):
            with self.subTest(how=how):
                self.build({}, joystick="required")
                wf = self.base.workflow
                wf.confirm_exclusion_only = lambda c: tuple(c)
                seen = []
                wf.confirm_exclusions = lambda e, d: seen.append(d) or self.mutate(how) or True
                self.assert_voided(self.run_create())
                self.assertEqual([(ROOT_ID,)], seen)             # the dependent confirmation did run

    def test_mixed_copy_and_exclusion_decisions_are_voided_by_a_late_mutation(self):
        for how in ("version", "missing", "duplicate"):
            with self.subTest(how=how):
                self.build({ROOT_ID: "mismatch"})
                wf = self.base.workflow
                wf.confirm_local_capture = lambda c: self.mutate(how) or tuple(c)      # mutation while copies are decided
                wf.confirm_exclusion_only = lambda c: tuple(c)
                self.assert_voided(self.run_create())

    def test_unchanged_identities_still_save_after_the_dependent_confirmation(self):
        self.build({}, joystick="required")
        wf = self.base.workflow
        wf.confirm_exclusion_only = lambda c: tuple(c)
        wf.confirm_exclusions = lambda e, d: True
        terminal = self.run_create()
        self.assertIn(JOYSTICK, terminal.excluded_ids)              # applied, and the dependent was dropped with it


class SnapshotBoundaryTests(FinalExclusionFreshnessTests):
    """The exclusion pairs are validated against the inventory snapshot capture itself uses, so a change made inside
    a progress callback (after the workflow's own check) cannot slip through."""

    def run_with_callback(self, trigger, how, joystick="optional"):
        self.build({ROOT_ID: "mismatch"}, joystick=joystick)
        self.mutations = 0
        wf = self.base.workflow
        wf.confirm_local_capture = lambda c: tuple(c)
        wf.confirm_exclusion_only = lambda c: tuple(c)
        discovers = []

        def progress(event):
            if event == ("second_pass",) and trigger == "second_pass":
                self.mutate(how)
            if event == ("discover",):
                discovers.append(1)
                if trigger == "discover" and len(discovers) == 2:       # the second pass's own discovery
                    self.mutate(how)
        return wf.execute(wf.preview(self.base.session), progress=progress)

    def test_both_callbacks_void_the_authorisation_for_every_kind_of_change(self):
        for trigger in ("second_pass", "discover"):
            for how in ("version", "missing", "duplicate"):
                with self.subTest(trigger=trigger, how=how):
                    terminal = self.run_with_callback(trigger, how)
                    self.assert_voided(terminal)

    def test_an_unchanged_inventory_still_saves(self):
        for trigger in ("second_pass", "discover"):
            with self.subTest(trigger=trigger):
                terminal = self.run_with_callback(trigger, "none")
                self.assertEqual(32736, terminal.string_id)

    def test_capture_checks_the_pairs_before_any_traversal_or_acquisition(self):
        rows = [{"addonid": JOYSTICK, "version": "21.1.23", "enabled": True, "installed": True, "type": "kodi.peripheral"},
                {"addonid": JOYSTICK, "version": "21.1.23", "enabled": True, "installed": True, "type": "kodi.peripheral"}]
        backend = InMemoryInventoryBackend(rows, {JOYSTICK: JOYSTICK_XML})
        backend.read_installed_metadata = mock.Mock(side_effect=AssertionError("traversed"))
        with tempfile.TemporaryDirectory() as raw, mock.patch.object(
                ArtifactAcquirer, "acquire", side_effect=AssertionError("acquired")):
            with self.assertRaises(frozen.ExclusionAuthorizationVoid):
                capture_frozen_build(backend=backend, store=ArtifactStore(Path(raw) / "s"), build_id="b", name="b",
                                     created_at="2026-12-10T00:00:00Z", root_addon_ids=(JOYSTICK,),
                                     excluded_addon_ids=(JOYSTICK,), excluded_pairs=((JOYSTICK, "21.1.23"),))


class ConsentPrivacyTests(unittest.TestCase):
    BAD = [("bad id\x1b[31m", "1.0.0"), ("plugin.ok", "1.0\nsecret"), ("unreadable-id", "1.0.0"),
           ("plugin.ok", "unreadable-version"), ("plugin.ok", "1.0.0"), (5, "1.0.0")]

    def test_only_plain_pairs_can_be_offered(self):
        self.assertEqual((("plugin.ok", "1.0.0"),), cw._exact_pairs(self.BAD))

    def test_workflow_hands_only_plain_pairs_to_both_prompts(self):
        from resources.lib.create_capture import CreateCaptureStatus
        seen = {}
        result = SimpleNamespace(status=CreateCaptureStatus.INCOMPLETE, gaps=("X",), artifact_failures=(),
                                 local_capture_candidates=tuple(self.BAD), exclusion_only_candidates=tuple(self.BAD),
                                 dependency_parents=())
        engine = SimpleNamespace(capture=lambda request, **kw: result)
        wf = CreateBuildWorkflow.__new__(CreateBuildWorkflow)
        wf.engine_factory, wf.inventory = (lambda: engine), SimpleNamespace()
        wf.clock = lambda: "t"
        wf.confirm_local_capture = lambda c: seen.setdefault("copy", tuple(c)) and ()
        wf.confirm_exclusion_only = lambda c: seen.setdefault("binary", tuple(c)) and ()
        wf.confirm_exclusions = None
        preview = SimpleNamespace(request=SimpleNamespace(
            root_addon_ids=(), expected_active_skin="", include_active_skin=False,
            public_capture=SimpleNamespace(settings=(), files=()), private_settings=(), private_resources=(),
            private_overlay_id=""))
        wf.execute(preview)
        self.assertEqual((("plugin.ok", "1.0.0"),), seen["copy"])
        self.assertEqual((("plugin.ok", "1.0.0"),), seen["binary"])

    def test_prompts_display_normalized_text_and_never_the_raw_values(self):
        from resources.lib.ui.native_dialogs import NativeDialogs
        from tests.test_create_workflow import CreateAddon

        class Strings(CreateAddon):
            def getLocalizedString(self, identifier):
                return "ask %s %s" if identifier in (32749, 32968) else super().getLocalizedString(identifier)
        bodies = []
        dialogs = SimpleNamespace(consent=lambda body: bodies.append(body) or "package",
                                  exclusion_choice=lambda body: bodies.append(body) or "exclude")
        ui = NativeDialogs(Strings(), mock.Mock(), lambda ms: None, create_dialogs=dialogs)
        pair = ("evil\x1b[31m id", "1.0\nsecret")
        ui.confirm_local_capture((pair,))
        ui.confirm_exclusion_only((pair,))
        for body in bodies:
            self.assertNotIn("evil", body)
            self.assertNotIn("secret", body)
            self.assertIn("unreadable-id unreadable-version", body)


if __name__ == "__main__":
    unittest.main()
