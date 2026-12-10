"""Beta findings from Eric's Kodi 21.1 installation (0.1.3 diagnostics): archive and content-difference diagnostics.

The archive shapes mirror authentic public releases examined in scratch: ``script.kodi.loguploader`` 1.0.5 and
``script.xbmcbackup`` 1.7.3 (Kodi official repository) ship language folders that differ only by letter case
(``resource.language.he_il`` and ``resource.language.he_IL``), and ``repository.umbrella`` 2.2.6 ships its files under a
top folder that is not the add-on ID. Offline; the HTTPS side is a fake mirror."""
import io
import unittest
from pathlib import Path
import zipfile

from resources.lib import failure_catalog as fc
from resources.lib.frozen import CaptureStatus, classify_refusal
from resources.lib.official_repository import RepositoryArtifactRefusal
from tests.test_source_aware_acquisition import ALPHA, Fixture, plain_xml


def zip_of(root, files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(f"{root}/{name}", data)
    return out.getvalue()


class OriginFixture(Fixture):
    def served(self, addon_id, version, archive, **install):
        self.install_repository("repository.alpha", ALPHA)
        self.install(addon_id, version, origin="repository.alpha", **install)
        self.publish(ALPHA, [(addon_id, version, archive)], sidecar=False)
        return self.acquire(addon_id, version)


class ArchiveDiagnosticTests(OriginFixture):
    FILES = {"addon.xml": plain_xml("script.kodi.loguploader", "1.0.5"), "lib.py": b"VALUE = 1\n"}

    def test_case_colliding_language_folders_are_named_as_such(self):
        files = dict(self.FILES)
        files["resources/language/resource.language.he_il/strings.po"] = b"a"
        files["resources/language/resource.language.he_IL/strings.po"] = b"b"
        result = self.served("script.kodi.loguploader", "1.0.5", zip_of("script.kodi.loguploader", files))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)     # the original itself stays rejected
        self.assertEqual(("INVALID_ARCHIVE", fc.D_COLLISION), (result.reason, result.detail))
        self.assertTrue(result.local_capture_eligible)                         # D-045: representation, not hostility

    def test_a_top_folder_that_is_not_the_add_on_id_is_accepted_when_content_is_exact(self):
        # D-045: repository.umbrella 2.2.6 ships under repository.umbrellaplug.github.io; identity comes from addon.xml.
        archive = zip_of("repository.umbrellaplug.github.io", {"addon.xml": plain_xml("repository.umbrella", "2.2.6"),
                                                              "lib.py": b"VALUE = 1\n"})
        self.install_repository("repository.alpha", ALPHA)
        self.install("repository.umbrella", "2.2.6", origin="repository.alpha",
                     xml=plain_xml("repository.umbrella", "2.2.6"))
        self.publish(ALPHA, [("repository.umbrella", "2.2.6", archive)], sidecar=False)
        result = self.acquire("repository.umbrella", "2.2.6")
        self.assertEqual((CaptureStatus.COMPLETE, "origin_repository"), (result.status, result.source))

    def test_an_ordinary_validation_failure_keeps_the_generic_detail(self):
        archive = zip_of("plugin.x", {"addon.xml": plain_xml("plugin.x", "9.9.9")})        # wrong version inside
        result = self.served("plugin.x", "1.0.0", archive)
        self.assertEqual(("INVALID_ARCHIVE", fc.D_DOWNLOAD_INVALID), (result.reason, result.detail))

    def test_genuine_collisions_are_still_refused_not_relaxed(self):
        files = dict(self.FILES)
        files["a/Readme.txt"], files["a/readme.txt"] = b"1", b"2"
        result = self.served("script.kodi.loguploader", "1.0.5", zip_of("script.kodi.loguploader", files))
        self.assertNotEqual(CaptureStatus.COMPLETE, result.status)


class ContentDifferenceTests(OriginFixture):
    def run_case(self, installed_extra=None, archive_extra=None, installed_lib=b"VALUE = 1\n", archive_lib=b"VALUE = 1\n"):
        xml = plain_xml("plugin.custom", "1.0.0")
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.custom", "1.0.0", xml=xml, origin="repository.alpha", lib=installed_lib)
        for name, data in (installed_extra or {}).items():
            (self.home / "plugin.custom" / name).write_bytes(data)
        files = {"addon.xml": xml, "lib.py": archive_lib, **(archive_extra or {})}
        self.publish(ALPHA, [("plugin.custom", "1.0.0", zip_of("plugin.custom", files))], sidecar=False)
        return self.acquire("plugin.custom", "1.0.0")

    def test_each_kind_of_difference_has_its_own_fixed_detail(self):
        cases = {
            fc.D_DIFF_CHANGED: dict(installed_lib=b"VALUE = 2\n"),
            fc.D_DIFF_EXTRA: dict(installed_extra={"settings.json": b"{}"}),
            fc.D_DIFF_MISSING: dict(archive_extra={"extra.py": b"x"}),
            fc.D_DIFF_CHANGED_EXTRA: dict(installed_lib=b"VALUE = 2\n", installed_extra={"settings.json": b"{}"}),
            fc.D_DIFF_CHANGED_MISSING: dict(installed_lib=b"VALUE = 2\n", archive_extra={"extra.py": b"x"}),
            fc.D_DIFF_EXTRA_MISSING: dict(installed_extra={"settings.json": b"{}"}, archive_extra={"extra.py": b"x"}),
            fc.D_DIFF_ALL: dict(installed_lib=b"VALUE = 2\n", installed_extra={"s.json": b"{}"}, archive_extra={"e.py": b"x"}),
        }
        for expected, kwargs in cases.items():
            with self.subTest(expected=expected):
                self.setUp()                                   # a fresh installation and mirror for every case
                result = self.run_case(**kwargs)
                self.assertEqual(("CONTENT_MISMATCH", expected), (result.reason, result.detail))
                self.assertIn(result.status, (CaptureStatus.INCOMPLETE_ARTIFACT,))
                self.assertTrue(result.local_capture_eligible)        # D-045: offered, never silent

    def test_a_clean_match_still_succeeds(self):
        self.assertEqual(CaptureStatus.COMPLETE, self.run_case().status)

    def test_classification_reads_only_the_three_fixed_words(self):
        reason, detail = classify_refusal(RepositoryArtifactRefusal(
            "installed add-on content differs from the official archive [changed,secret-token]"))
        self.assertEqual(("CONTENT_MISMATCH", fc.D_MISMATCH), (reason, detail))
        self.assertEqual(fc.D_DIFF_EXTRA, classify_refusal(RepositoryArtifactRefusal(
            "installed add-on content differs from the official archive [extra]"))[1])


class JoystickBinaryAddonTests(unittest.TestCase):
    """``peripheral.joystick`` 21.1.23 (Team Kodi), the authentic descriptor from the Kodi 21.3 macOS image.

    Root cause established: its imports of ``kodi.binary.*`` carry ``minversion``, which the strict builtin parser refuses
    for every origin. Behind that, none of the ``kodi.binary.*`` interfaces has a pinned passive descriptor. This is a
    platform binary add-on that Build Manager must never package; the supported outcome is a precise diagnostic."""

    XML = (Path(__file__).parent / "fixtures/kodi_builds/peripheral.joystick-21.1.23.addon.xml").read_bytes()

    def capture(self, application):
        from resources.lib.artifacts import ArtifactStore
        from resources.lib.frozen import InMemoryInventoryBackend, capture_frozen_build
        import tempfile
        rows = [{"addonid": "peripheral.joystick", "version": "21.1.23", "enabled": True, "installed": True,
                 "type": "kodi.peripheral", "path": "special://xbmc/addons/peripheral.joystick/" if application else
                 "special://home/addons/peripheral.joystick/"}]
        backend = InMemoryInventoryBackend(rows, {"peripheral.joystick": self.XML},
                                           application_addon_ids=("peripheral.joystick",) if application else ())
        with tempfile.TemporaryDirectory() as tmp:
            return capture_frozen_build(backend=backend, store=ArtifactStore(Path(tmp) / "s"), build_id="b", name="b",
                                        created_at="2026-12-10T00:00:00Z", root_addon_ids=("peripheral.joystick",))

    def test_both_origins_report_the_exact_cause(self):
        for application in (False, True):
            with self.subTest(application=application):
                captured = self.capture(application)
                self.assertFalse(captured.complete)
                self.assertEqual([("peripheral.joystick", "21.1.23", "METADATA_INVALID", fc.D_PLATFORM_BINARY)],
                                 [(f.addon_id, f.version, f.reason, f.detail) for f in captured.failures])

    def test_the_descriptor_is_the_authentic_one(self):
        self.assertIn(b'<import addon="kodi.binary.global.main" minversion="2.0.0" version="2.0.2"/>', self.XML)
        self.assertIn(b'version="21.1.23"', self.XML)
