"""D-039 source-aware package acquisition: origin repositories, File Manager sources, repository-only add-ons.

Offline. Every HTTPS exchange goes through FakeMirror; no socket, no real profile, no real package cache.
"""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from resources.lib.artifacts import ArtifactStore
from resources.lib.frozen import (
    ArtifactAcquirer, CaptureStatus, KodiInventoryBackend, capture_frozen_build)
from resources.lib.local_capture import LOCAL_CAPTURE_SOURCE, LOCAL_REPOSITORY_CAPTURE_SOURCE
from resources.lib.source_discovery import (
    is_repository_only, read_file_sources, read_installed_origins)
from tests.test_official_repository_artifacts import (
    ADDON_FIELDS, HOST, FakeMirror, _addon_xml, _addon_zip, _config_xml, _index, _md5, _standard_index,
    ADDON, VERSION)

ALPHA, BETA = "repo-alpha.example.org", "repo-beta.example.org"


def repo_xml(repo_id, host, *, extra="", minversion=None, maxversion=None, scheme="https"):
    attrs = (f' minversion="{minversion}"' if minversion else "") + (f' maxversion="{maxversion}"' if maxversion else "")
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<addon id="{repo_id}" name="{repo_id}" version="1.0.0" provider-name="x">'
        f'<extension point="xbmc.addon.repository" name="{repo_id}"><dir{attrs}>'
        f'<info compressed="false">{scheme}://{host}/zips/addons.xml</info>'
        f'<checksum>{scheme}://{host}/zips/addons.xml.md5</checksum>'
        f'<datadir zip="true">{scheme}://{host}/zips/</datadir></dir></extension>{extra}'
        '<extension point="xbmc.addon.metadata"><summary>r</summary></extension></addon>\n').encode()


def plain_xml(addon_id, version, point="xbmc.python.script"):
    return (f'<addon id="{addon_id}" name="{addon_id}" version="{version}" provider-name="x">'
            f'<extension point="{point}" library="lib.py"/></addon>').encode()


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home, self.application = self.base / "home", self.base / "app"
        self.packages, self.store_root = self.base / "packages", self.base / "store"
        for path in (self.home, self.application, self.packages):
            path.mkdir()
        self.store = ArtifactStore(self.store_root)
        self.mirror = FakeMirror()
        official = _addon_zip()
        self.mirror.publish(archive=official, index_xml=_standard_index(official))
        (self.application / "repository.xbmc.org").mkdir()
        (self.application / "repository.xbmc.org" / "addon.xml").write_bytes(_config_xml())
        self.listing, self.origins, self.sources, self.files = [], {}, [], {}

    # ---- installing -------------------------------------------------------------------------------------
    def install(self, addon_id, version, xml=None, *, origin=None, lib=b"VALUE = 1\n"):
        xml = xml if xml is not None else plain_xml(addon_id, version)
        files = {"addon.xml": xml, "lib.py": lib}
        directory = self.home / addon_id
        directory.mkdir(exist_ok=True)
        for name, data in files.items():
            (directory / name).write_bytes(data)
        self.listing = [e for e in self.listing if e["addonid"] != addon_id] + [{
            "addonid": addon_id, "version": version, "enabled": True, "installed": True, "broken": False,
            "path": f"special://home/addons/{addon_id}/", "type": "xbmc.python.script", "dependencies": []}]
        if origin:
            self.origins[addon_id] = origin
        self.files[addon_id] = files
        return _addon_zip(addon_id, version, files=files)

    def install_repository(self, repo_id, host, **kwargs):
        return self.install(repo_id, "1.0.0", repo_xml(repo_id, host, **kwargs), origin=repo_id)

    def publish(self, host, entries, *, sidecar=True):
        """entries: (addon_id, version, archive). Third-party repositories usually publish no per-archive digest."""
        index = _index([(i, v, f"{i}/{i}-{v}.zip", len(a)) for i, v, a in entries])
        self.mirror.route(host, "/zips/addons.xml", body=index)
        self.mirror.route(host, "/zips/addons.xml.md5", body=f"{_md5(index)}  addons.xml\n".encode())
        for i, v, a in entries:
            self.mirror.route(host, f"/zips/{i}/{i}-{v}.zip", body=a)
            side = f"/zips/{i}/{i}-{v}.zip.md5"
            if sidecar:
                self.mirror.route(host, side, body=f"{_md5(a)}  {i}-{v}.zip\n".encode())
            else:
                self.mirror.route(host, side, status=404)

    def backend(self, *, sources=None):
        entries = self.listing

        def rpc(method, params):
            if method == "Addons.GetAddons":
                return {"addons": [dict(e) for e in entries]}
            if method == "Application.GetProperties":
                return {"version": {"major": 21, "minor": 3}}
            raise AssertionError(method)
        return KodiInventoryBackend(
            rpc, addons_dir=self.home, package_cache_dir=self.packages, application_addons_dir=self.application,
            https_connect=self.mirror.connect, https_resolve=self.mirror.resolve,
            installed_origins=lambda: dict(self.origins),
            file_sources=lambda: tuple(self.sources if sources is None else sources))

    def acquire(self, addon_id, version, backend=None, approvals=(), fresh=False):
        backend = backend or self.backend()
        store = ArtifactStore(self.base / f"store-{len(os.listdir(self.base))}") if fresh else self.store
        return ArtifactAcquirer(store, backend, approvals).acquire(addon_id, version)

    def hosts_contacted(self):
        return [h for h, _ in self.mirror.requests]


class ReportedProblemTests(Fixture):
    """Eric's beta finding: installed third-party repositories each asked for individual local-package consent."""

    def test_two_installed_repositories_without_cached_zips_need_no_consent_and_no_prompt(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install_repository("repository.beta", BETA)
        backend = self.backend()
        results = [self.acquire(i, "1.0.0", backend) for i in ("repository.alpha", "repository.beta")]
        for result in results:
            self.assertEqual(CaptureStatus.COMPLETE, result.status)
            self.assertFalse(result.local_capture_eligible)             # baseline: eligible, consent required
            self.assertEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.source)
            self.assertEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.metadata.source)

    def test_whole_capture_reports_no_consent_candidates_for_repository_add_ons(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install_repository("repository.beta", BETA)
        self.install("plugin.root", "1.0.0", plain_xml("plugin.root", "1.0.0").replace(
            b'</addon>', b'<requires><import addon="repository.alpha"/></requires></addon>'))
        self.publish(ALPHA, [])                                         # alpha lists nothing
        captured = capture_frozen_build(backend=self.backend(), store=self.store, build_id="b1", name="b", created_at="2026-12-09T00:00:00Z",
                                        root_addon_ids=("repository.alpha", "repository.beta"))
        self.assertEqual((), captured.local_capture_candidates)
        self.assertTrue(captured.complete)


class RepositoryOnlyClassificationTests(Fixture):
    def test_classification_uses_verified_metadata_not_the_name(self):
        self.assertTrue(is_repository_only(repo_xml("acme.sources", ALPHA), "acme.sources", "1.0.0"))
        self.assertFalse(is_repository_only(
            repo_xml("repository.fake", ALPHA, extra='<extension point="xbmc.python.script" library="x.py"/>'),
            "repository.fake", "1.0.0"))
        self.assertFalse(is_repository_only(plain_xml("repository.named.like.one", "1.0.0"),
                                            "repository.named.like.one", "1.0.0"))
        self.assertFalse(is_repository_only(repo_xml("repository.alpha", ALPHA), "repository.alpha", "2.0.0"))
        self.assertFalse(is_repository_only(repo_xml("repository.alpha", ALPHA), "other.id", "1.0.0"))
        self.assertFalse(is_repository_only(b"<addon", "repository.alpha", "1.0.0"))
        self.assertFalse(is_repository_only(b'<!DOCTYPE x><addon id="a" version="1"/>', "a", "1"))

    def test_a_repository_named_add_on_that_also_ships_code_still_needs_consent(self):
        self.install("repository.fake", "1.0.0", repo_xml(
            "repository.fake", ALPHA, extra='<extension point="xbmc.python.script" library="lib.py"/>'))
        result = self.acquire("repository.fake", "1.0.0")
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertTrue(result.local_capture_eligible)         # not repository-only: the ordinary per-add-on consent

    def test_an_add_on_without_a_repository_prefix_but_with_only_repository_metadata_is_automatic(self):
        self.install("acme.sources", "1.0.0", repo_xml("acme.sources", ALPHA))
        result = self.acquire("acme.sources", "1.0.0")
        self.assertEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.source)


class OriginRepositoryTests(Fixture):
    def test_exact_original_comes_from_the_installed_origin_repository_without_touching_the_official_one(self):
        self.install_repository("repository.alpha", ALPHA)
        archive = self.install("plugin.alpha", "2.0.0", origin="repository.alpha")
        self.publish(ALPHA, [("plugin.alpha", "2.0.0", archive)], sidecar=False)
        result = self.acquire("plugin.alpha", "2.0.0")
        self.assertEqual(CaptureStatus.COMPLETE, result.status)
        self.assertEqual("origin_repository", result.source)
        self.assertEqual(hashlib.sha256(archive).hexdigest(), result.metadata.sha256)
        self.assertEqual({ALPHA}, set(self.hosts_contacted()))

    def test_several_third_party_repositories_each_supply_their_own_add_ons_and_each_index_is_read_once(self):
        for repo, host in (("repository.alpha", ALPHA), ("repository.beta", BETA)):
            self.install_repository(repo, host)
        a1 = self.install("plugin.a1", "1.0.0", origin="repository.alpha")
        a2 = self.install("plugin.a2", "1.0.0", origin="repository.alpha")
        b1 = self.install("plugin.b1", "1.0.0", origin="repository.beta")
        self.publish(ALPHA, [("plugin.a1", "1.0.0", a1), ("plugin.a2", "1.0.0", a2)], sidecar=False)
        self.publish(BETA, [("plugin.b1", "1.0.0", b1)])
        backend = self.backend()
        for addon in ("plugin.a1", "plugin.a2", "plugin.b1"):
            result = self.acquire(addon, "1.0.0", backend)
            self.assertEqual(("origin_repository", False), (result.source, result.local_capture_eligible), addon)
        indexes = [r for r in self.mirror.requests if r[1] == "/zips/addons.xml"]
        self.assertEqual(2, len(indexes))
        self.assertNotIn(HOST, self.hosts_contacted())

    def test_a_published_sidecar_is_honoured_and_a_wrong_one_is_an_integrity_failure(self):
        self.install_repository("repository.alpha", ALPHA)
        archive = self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        self.publish(ALPHA, [("plugin.alpha", "1.0.0", archive)])
        self.assertEqual("origin_repository", self.acquire("plugin.alpha", "1.0.0").source)
        self.mirror.route(ALPHA, "/zips/plugin.alpha/plugin.alpha-1.0.0.zip.md5", body=b"0" * 32 + b"  plugin.alpha-1.0.0.zip\n")
        result = self.acquire("plugin.alpha", "1.0.0", fresh=True)
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertFalse(result.local_capture_eligible)
        self.assertIn("checksum", result.error)

    def test_a_listed_archive_that_differs_from_the_installed_content_is_never_accepted_only_copied_with_consent(self):
        # D-045 (supersedes the D-039 "never replaced locally" rule): the different original is never stored or used;
        # without approval the installed copy is only offered, with approval it is captured and recorded as local.
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        other = _addon_zip("plugin.alpha", "1.0.0", files={"addon.xml": plain_xml("plugin.alpha", "1.0.0"), "lib.py": b"OTHER = 2\n"})
        self.publish(ALPHA, [("plugin.alpha", "1.0.0", other)], sidecar=False)
        offered = self.acquire("plugin.alpha", "1.0.0")
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, offered.status)
        self.assertIn("differs from the archive", offered.error)
        self.assertTrue(offered.local_capture_eligible)
        self.assertEqual("CONTENT_MISMATCH", offered.reason)
        result = self.acquire("plugin.alpha", "1.0.0", approvals=(("plugin.alpha", "1.0.0"),))
        self.assertEqual(CaptureStatus.COMPLETE, result.status)
        self.assertEqual("installed_local_capture", result.source)
        self.assertNotEqual(hashlib.sha256(other).hexdigest(), result.metadata.sha256)

    def test_only_the_exact_version_is_used_never_a_newer_one(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        newer = _addon_zip("plugin.alpha", "1.1.0", files={"addon.xml": plain_xml("plugin.alpha", "1.1.0"), "lib.py": b"VALUE = 1\n"})
        self.publish(ALPHA, [("plugin.alpha", "1.1.0", newer)], sidecar=False)
        result = self.acquire("plugin.alpha", "1.0.0")
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertTrue(result.local_capture_eligible)          # ordinary consent case, as before
        self.assertNotIn("origin_repository", result.source)

    def test_an_archive_with_another_version_inside_is_refused_without_fallback(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        wrong = _addon_zip("plugin.alpha", "1.0.1", files={"addon.xml": plain_xml("plugin.alpha", "1.0.1"), "lib.py": b"VALUE = 1\n"})
        index = _index([("plugin.alpha", "1.0.0", "plugin.alpha/plugin.alpha-1.0.0.zip", len(wrong))])
        self.mirror.route(ALPHA, "/zips/addons.xml", body=index)
        self.mirror.route(ALPHA, "/zips/addons.xml.md5", body=f"{_md5(index)}  addons.xml\n".encode())
        self.mirror.route(ALPHA, "/zips/plugin.alpha/plugin.alpha-1.0.0.zip", body=wrong)
        self.mirror.route(ALPHA, "/zips/plugin.alpha/plugin.alpha-1.0.0.zip.md5", status=404)
        result = self.acquire("plugin.alpha", "1.0.0", approvals=(("plugin.alpha", "1.0.0"),))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertFalse(result.local_capture_eligible)
        self.assertIn("failed exact validation", result.error)

    def test_a_corrupt_archive_and_a_bad_index_checksum_are_refusals_not_fallbacks(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        self.publish(ALPHA, [("plugin.alpha", "1.0.0", b"not a zip")], sidecar=False)
        result = self.acquire("plugin.alpha", "1.0.0", approvals=(("plugin.alpha", "1.0.0"),))
        self.assertFalse(result.local_capture_eligible)
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.mirror.route(ALPHA, "/zips/addons.xml.md5", body=b"0" * 32 + b"  addons.xml\n")
        result = self.acquire("plugin.alpha", "1.0.0", approvals=(("plugin.alpha", "1.0.0"),))
        self.assertFalse(result.local_capture_eligible)
        self.assertIn("checksum", result.error)

    def test_tls_failure_of_an_origin_repository_never_falls_back(self):
        self.install_repository("repository.alpha", ALPHA)
        self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        class FakeTlsError(OSError):
            """This interpreter has no usable ssl module; the production code asks _tls_error_types() for the class."""
        self.mirror.connect_errors[ALPHA] = FakeTlsError("bad certificate")
        with mock.patch("resources.lib.official_repository._tls_error_types", return_value=(FakeTlsError,)):
            result = self.acquire("plugin.alpha", "1.0.0", approvals=(("plugin.alpha", "1.0.0"),))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertFalse(result.local_capture_eligible)
        self.assertIn("TLS", result.error)

    def test_a_plain_http_origin_repository_is_skipped_and_the_add_on_keeps_the_consent_path(self):
        self.install("repository.http", "1.0.0", repo_xml("repository.http", ALPHA, scheme="http"), origin="repository.http")
        self.install("plugin.alpha", "1.0.0", origin="repository.http")
        result = self.acquire("plugin.alpha", "1.0.0")
        self.assertEqual([], [r for r in self.mirror.requests if r[0] == ALPHA])
        self.assertTrue(result.local_capture_eligible)

    def test_kodi_version_ranges_of_directories_are_honoured(self):
        self.install("repository.old", "1.0.0", repo_xml("repository.old", ALPHA, maxversion="19.9.9"), origin="repository.old")
        self.install("plugin.alpha", "1.0.0", origin="repository.old")
        result = self.acquire("plugin.alpha", "1.0.0")
        self.assertEqual([], [r for r in self.mirror.requests if r[0] == ALPHA])
        self.assertTrue(result.local_capture_eligible)


class CorrectionFindingTests(Fixture):
    """The four independent review findings, through the real acquisition paths."""

    def source_backend(self, xml_path):
        backend = self.backend()
        backend._file_sources = lambda: read_file_sources(str(xml_path))
        return backend

    # 1. automatic capture authorization -------------------------------------------------------------------
    def test_metadata_replaced_after_classification_cannot_bypass_consent(self):
        self.install("repository.swap", "1.0.0", repo_xml("repository.swap", ALPHA))
        backend = self.backend()
        real = backend.is_repository_only

        def hint(addon_id, version):
            answer = real(addon_id, version)
            (self.home / addon_id / "addon.xml").write_bytes(plain_xml(addon_id, version))   # now it ships a script
            return answer
        backend.is_repository_only = hint
        result = self.acquire("repository.swap", "1.0.0", backend)
        self.assertNotEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.source)
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertTrue(result.local_capture_eligible)           # the ordinary per-add-on consent path

    def test_the_packaged_addon_xml_is_the_classified_one(self):
        self.install("repository.keep", "1.0.0", repo_xml("repository.keep", ALPHA))
        result = self.acquire("repository.keep", "1.0.0")
        import zipfile, io
        data = self.store.read_bytes(result.metadata.sha256)
        packaged = zipfile.ZipFile(io.BytesIO(data)).read("repository.keep/addon.xml")
        self.assertEqual(repo_xml("repository.keep", ALPHA), packaged)
        self.assertTrue(is_repository_only(packaged, "repository.keep", "1.0.0"))

    # 2. local source safety ---------------------------------------------------------------------------------
    def local_source(self, name="drop"):
        folder = self.base / name
        folder.mkdir()
        return folder

    def test_a_fifo_candidate_is_rejected_without_blocking(self):
        import threading
        self.install("plugin.loose", "1.0.0")
        folder = self.local_source()
        fifo = folder / "plugin.loose-1.0.0.zip"
        os.mkfifo(fifo)
        outcome = {}
        worker = threading.Thread(target=lambda: outcome.update(result=self.acquire(
            "plugin.loose", "1.0.0", self.backend(sources=(str(folder),)), approvals=(("plugin.loose", "1.0.0"),))), daemon=True)
        worker.start()
        worker.join(3)
        if worker.is_alive():                                     # release a blocked reader so the test can finish
            writer = os.open(fifo, os.O_WRONLY)
            os.close(writer)
            worker.join(3)
            self.fail("a FIFO in a configured source blocked acquisition")
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, outcome["result"].status)
        self.assertFalse(outcome["result"].local_capture_eligible)

    def test_a_symlinked_directory_component_is_rejected(self):
        archive = self.install("plugin.loose", "1.0.0")
        real = self.local_source("realdir")
        (real / "zips").mkdir()
        (real / "zips" / "plugin.loose-1.0.0.zip").write_bytes(archive)
        os.symlink(real, self.base / "linkdir")
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(self.base / "linkdir" / "zips"),)))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)      # nothing was read through the link
        self.assertTrue(result.local_capture_eligible)    # the source is skipped as unusable: the consent path remains
        self.assertEqual([], os.listdir(self.store_root / "artifacts") if (self.store_root / "artifacts").exists() else [])

    def test_a_symlinked_candidate_file_is_rejected_not_treated_as_missing(self):
        archive = self.install("plugin.loose", "1.0.0")
        folder = self.local_source()
        (self.base / "elsewhere.zip").write_bytes(archive)
        os.symlink(self.base / "elsewhere.zip", folder / "plugin.loose-1.0.0.zip")
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder),)))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertFalse(result.local_capture_eligible)

    def test_a_symlinked_add_on_subdirectory_is_rejected(self):
        archive = self.install("plugin.loose", "1.0.0")
        folder = self.local_source()
        outside = self.local_source("outside")
        (outside / "plugin.loose-1.0.0.zip").write_bytes(archive)
        os.symlink(outside, folder / "plugin.loose")
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder),)))
        self.assertFalse(result.local_capture_eligible)
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)

    def test_a_regular_file_one_level_below_the_source_is_still_read(self):
        archive = self.install("plugin.loose", "1.0.0")
        folder = self.local_source()
        (folder / "plugin.loose").mkdir()
        (folder / "plugin.loose" / "plugin.loose-1.0.0.zip").write_bytes(archive)
        self.assertEqual("file_source", self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder),))).source)

    def test_oversized_local_candidates_are_refused_without_reading_them_whole(self):
        from resources.lib import frozen
        self.install("plugin.loose", "1.0.0")
        folder = self.local_source()
        (folder / "plugin.loose-1.0.0.zip").write_bytes(b"x" * 64)
        with mock.patch.object(frozen, "ARCHIVE_MAX_BYTES", 16):
            result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder),)))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertFalse(result.local_capture_eligible)

    def test_descriptors_are_not_leaked_by_any_local_source_outcome(self):
        archive = self.install("plugin.loose", "1.0.0")
        folder = self.local_source()
        (folder / "plugin.loose-1.0.0.zip").write_bytes(archive)
        before = len(os.listdir("/dev/fd"))
        for _ in range(5):
            self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder), str(self.base / "missing"))), fresh=True)
        self.assertLessEqual(len(os.listdir("/dev/fd")), before + 1)

    # 3. File Manager source scope -----------------------------------------------------------------------------
    def test_only_files_sources_are_contacted_never_media_sources(self):
        self.install("plugin.loose", "1.0.0")
        xml = self.base / "sources.xml"
        xml.write_text(
            "<sources><programs><default pathversion='1'></default></programs>"
            "<video><source><name>v</name><path pathversion='1'>https://video.example.org/v/</path></source></video>"
            "<music><source><name>m</name><path pathversion='1'>https://music.example.org/m/</path></source></music>"
            "<pictures><source><name>p</name><path pathversion='1'>https://pictures.example.org/p/</path></source></pictures>"
            "<programs><source><name>x</name><path pathversion='1'>https://programs.example.org/x/</path></source></programs>"
            "<files><default pathversion='1'></default>"
            "<source><name>f</name><path pathversion='1'>https://files.example.org/pub/</path></source></files></sources>")
        self.assertEqual(("https://files.example.org/pub/",), read_file_sources(str(xml)))
        for path in ("/pub/plugin.loose-1.0.0.zip", "/pub/plugin.loose/plugin.loose-1.0.0.zip"):
            self.mirror.route("files.example.org", path, status=404)
        self.acquire("plugin.loose", "1.0.0", self.source_backend(xml))
        self.assertEqual({HOST, "files.example.org"} - {HOST}, {h for h in self.hosts_contacted() if h != HOST})

    # 4. acquisition order ---------------------------------------------------------------------------------------
    def first_hosts(self):
        order = []
        for host, _ in self.mirror.requests:
            if host not in order:
                order.append(host)
        return order

    def test_order_is_origin_then_official_then_file_sources(self):
        self.install_repository("repository.alpha", ALPHA)
        archive = self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        self.publish(ALPHA, [])                                   # the origin does not list it
        self.mirror.route("files.example.org", "/pub/plugin.alpha-1.0.0.zip", body=archive)
        result = self.acquire("plugin.alpha", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertEqual("file_source", result.source)
        self.assertEqual([ALPHA, HOST, "files.example.org"], self.first_hosts())

    def test_the_official_repository_wins_over_a_file_source(self):
        self.install_repository("repository.alpha", ALPHA)
        archive = self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        self.publish(ALPHA, [])
        official = self.mirror
        index = _index([("plugin.alpha", "1.0.0", "plugin.alpha/plugin.alpha-1.0.0.zip", len(archive))])
        official.route(HOST, "/addons/omega/addons.xml", body=index)
        official.route(HOST, "/addons/omega/addons.xml.md5", body=f"{_md5(index)}  addons.xml\n".encode())
        official.route(HOST, "/addons/omega/plugin.alpha/plugin.alpha-1.0.0.zip", body=archive)
        official.route(HOST, "/addons/omega/plugin.alpha/plugin.alpha-1.0.0.zip.md5",
                       body=f"{_md5(archive)}  plugin.alpha-1.0.0.zip\n".encode())
        result = self.acquire("plugin.alpha", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertEqual("repository", result.source)
        self.assertNotIn("files.example.org", self.hosts_contacted())

    def test_without_a_recorded_origin_the_official_repository_is_still_before_file_sources(self):
        archive = self.install("plugin.alpha", "1.0.0")
        self.mirror.route("files.example.org", "/pub/plugin.alpha-1.0.0.zip", body=archive)
        result = self.acquire("plugin.alpha", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertEqual("file_source", result.source)
        self.assertEqual([HOST, "files.example.org"], self.first_hosts())

    def test_the_origin_repository_wins_over_everything_after_it(self):
        self.install_repository("repository.alpha", ALPHA)
        archive = self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        self.publish(ALPHA, [("plugin.alpha", "1.0.0", archive)], sidecar=False)
        result = self.acquire("plugin.alpha", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertEqual("origin_repository", result.source)
        self.assertEqual([ALPHA], self.first_hosts())


class DefaultResolverDnsTests(Fixture):
    """The real default resolver, with only socket.getaddrinfo failing (as in the network-isolated Test.app)."""

    def default_backend(self, sources=()):
        backend = self.backend(sources=sources)
        backend._https_resolve = None                    # use the product's own resolver and connector
        backend._https_connect = None
        return backend

    def dns_failure(self, error=None):
        return mock.patch("socket.getaddrinfo", side_effect=error or __import__("socket").gaierror(8, "nodename nor servname"))

    def test_both_repository_only_add_ons_are_packaged_automatically_through_the_acquisition_path(self):
        self.install_repository("repository.three", ALPHA)
        self.install_repository("repository.four", BETA)
        with self.dns_failure() as lookup:
            backend = self.default_backend()
            results = [self.acquire(i, "1.0.0", backend) for i in ("repository.three", "repository.four")]
            captured = capture_frozen_build(backend=backend, store=ArtifactStore(self.base / "capture-store"),
                build_id="b1", name="b", created_at="2026-12-09T00:00:00Z",
                root_addon_ids=("repository.three", "repository.four"))
        self.assertTrue(lookup.called)
        for result in results:
            self.assertEqual((CaptureStatus.COMPLETE, LOCAL_REPOSITORY_CAPTURE_SOURCE, False),
                             (result.status, result.source, result.local_capture_eligible))
        self.assertTrue(captured.complete)
        self.assertEqual((), captured.local_capture_candidates)
        self.assertEqual([], self.mirror.requests)           # nothing was ever sent

    def test_an_ordinary_add_on_cannot_bypass_consent_when_dns_fails(self):
        self.install("plugin.plain", "1.0.0")
        with self.dns_failure():
            backend = self.default_backend()
            asked = self.acquire("plugin.plain", "1.0.0", backend)
            approved = self.acquire("plugin.plain", "1.0.0", backend, approvals=(("plugin.plain", "1.0.0"),), fresh=True)
        for result in (asked, approved):
            self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
            self.assertNotEqual(LOCAL_CAPTURE_SOURCE, result.source)
            self.assertFalse(result.local_capture_eligible)      # absence was never proven, so it is never offered

    def test_the_failed_lookup_is_classified_unavailable_but_other_resolver_outcomes_keep_their_class(self):
        from resources.lib.official_repository import (
            BoundedHttpsGetter, RepositoryArtifactRefusal, RepositoryArtifactUnavailable)
        getter = BoundedHttpsGetter()
        url = "https://mirrors.kodi.tv/addons/omega/addons.xml.md5"
        with self.dns_failure(PermissionError(1, "operation not permitted")):
            with self.assertRaises(RepositoryArtifactUnavailable):
                getter.get(url, max_bytes=100, tail=("addons.xml.md5",))
        with self.dns_failure(UnicodeError("label empty")):
            with self.assertRaises(RepositoryArtifactRefusal) as caught:
                getter.get(url, max_bytes=100, tail=("addons.xml.md5",))
            self.assertNotIsInstance(caught.exception, RepositoryArtifactUnavailable)

    def test_a_dns_answer_that_is_not_public_is_still_refused_and_nothing_connects(self):
        from resources.lib.official_repository import BoundedHttpsGetter, RepositoryArtifactRefusal
        answer = [(2, 1, 6, "", ("10.0.0.5", 443))]
        connected = []
        getter = BoundedHttpsGetter(connect=lambda *a: connected.append(a))
        with mock.patch("socket.getaddrinfo", return_value=answer):
            with self.assertRaises(RepositoryArtifactRefusal):
                getter.get("https://mirrors.kodi.tv/x.zip", max_bytes=100, tail=("x.zip",))
        self.assertEqual([], connected)

    def test_a_repository_add_on_whose_installed_content_was_altered_is_not_auto_packaged_for_other_failures(self):
        # An integrity refusal (here: a wrong official digest) still blocks automatic packaging.
        self.install_repository("repository.alpha", ALPHA)
        official = _addon_zip("repository.alpha", "1.0.0", files={"addon.xml": repo_xml("repository.alpha", ALPHA), "lib.py": b"VALUE = 9\n"})
        index = _index([("repository.alpha", "1.0.0", "repository.alpha/repository.alpha-1.0.0.zip", len(official))])
        self.mirror.publish(archive=official, index_xml=index)
        self.mirror.route(HOST, "/addons/omega/repository.alpha/repository.alpha-1.0.0.zip", body=official)
        self.mirror.route(HOST, "/addons/omega/repository.alpha/repository.alpha-1.0.0.zip.md5", body=b"0" * 32 + b"  x.zip\n")
        result = self.acquire("repository.alpha", "1.0.0")
        self.assertNotEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.source)


class NoSourceTests(Fixture):
    def test_nothing_to_look_at_costs_no_kodi_call_and_no_network(self):
        from resources.lib.official_repository import RepositoryArtifactUnavailable
        self.install("plugin.plain", "1.0.0")
        calls = []
        backend = self.backend()
        real = backend.get_installed_addons
        backend.get_installed_addons = lambda: calls.append(1) or real()
        for method in (backend.get_origin_artifact, backend.get_file_source_artifact):
            with self.assertRaises(RepositoryArtifactUnavailable):
                method("plugin.plain", "1.0.0")
        self.assertEqual([], calls)
        self.assertEqual([], self.mirror.requests)


class UnavailableSourceTests(Fixture):
    def test_a_dead_origin_host_costs_one_wait_and_leaves_ordinary_add_ons_on_the_consent_path(self):
        self.install_repository("repository.alpha", ALPHA)
        for name in ("plugin.a1", "plugin.a2", "plugin.a3"):
            self.install(name, "1.0.0", origin="repository.alpha")
        self.mirror.connect_errors[ALPHA] = ConnectionRefusedError("down")
        backend = self.backend()
        results = [self.acquire(n, "1.0.0", backend) for n in ("plugin.a1", "plugin.a2", "plugin.a3")]
        self.assertTrue(all(r.local_capture_eligible for r in results))
        self.assertEqual(1, len([c for c in self.mirror.connections if c[0] == ALPHA]))

    def test_a_repository_add_on_is_packaged_automatically_even_when_every_source_is_unreachable(self):
        self.install_repository("repository.alpha", ALPHA)
        self.mirror.connect_errors[HOST] = TimeoutError("slow")
        result = self.acquire("repository.alpha", "1.0.0")
        self.assertEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.source)

    def test_an_integrity_refusal_from_the_official_repository_still_blocks_automatic_packaging(self):
        self.install_repository("repository.alpha", ALPHA)
        official = _addon_zip("repository.alpha", "1.0.0", files={"addon.xml": repo_xml("repository.alpha", ALPHA), "lib.py": b"VALUE = 9\n"})
        index = _index([("repository.alpha", "1.0.0", "repository.alpha/repository.alpha-1.0.0.zip", len(official))])
        self.mirror.publish(archive=official, index_xml=index)         # a different official copy (and wrong digest below)
        self.mirror.route(HOST, "/addons/omega/repository.alpha/repository.alpha-1.0.0.zip", body=official)
        self.mirror.route(HOST, "/addons/omega/repository.alpha/repository.alpha-1.0.0.zip.md5", body=b"0" * 32 + b"  x.zip\n")
        result = self.acquire("repository.alpha", "1.0.0")
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)
        self.assertNotEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, result.source)

    def test_the_operation_cache_is_reset_between_operations(self):
        self.install_repository("repository.alpha", ALPHA)
        archive = self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        self.mirror.connect_errors[ALPHA] = ConnectionRefusedError("down")
        backend = self.backend()
        self.assertTrue(self.acquire("plugin.alpha", "1.0.0", backend).local_capture_eligible)
        del self.mirror.connect_errors[ALPHA]
        self.publish(ALPHA, [("plugin.alpha", "1.0.0", archive)], sidecar=False)
        self.assertTrue(self.acquire("plugin.alpha", "1.0.0", backend).local_capture_eligible)   # remembered
        backend.reset_source_cache()
        self.assertEqual("origin_repository", self.acquire("plugin.alpha", "1.0.0", backend).source)


class FileSourceTests(Fixture):
    def test_an_https_file_source_holding_the_exact_zip_is_used_with_exact_names_only(self):
        archive = self.install("plugin.loose", "1.0.0")
        self.mirror.route("files.example.org", "/pub/plugin.loose-1.0.0.zip", body=archive)
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertEqual("file_source", result.source)
        self.assertEqual([("files.example.org", "/pub/plugin.loose-1.0.0.zip")],
                         [r for r in self.mirror.requests if r[0] == "files.example.org"])

    def test_a_source_that_does_not_hold_the_file_costs_two_exact_requests_and_never_a_listing(self):
        self.install("plugin.loose", "1.0.0")
        for path in ("/pub/plugin.loose-1.0.0.zip", "/pub/plugin.loose/plugin.loose-1.0.0.zip"):
            self.mirror.route("files.example.org", path, status=404)
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertTrue(result.local_capture_eligible)
        self.assertEqual(2, len([r for r in self.mirror.requests if r[0] == "files.example.org"]))

    def test_a_local_directory_source_is_read_without_following_links(self):
        archive = self.install("plugin.loose", "1.0.0")
        folder = self.base / "drop"
        folder.mkdir()
        (folder / "plugin.loose-1.0.0.zip").write_bytes(archive)
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder),)))
        self.assertEqual("file_source", result.source)
        (folder / "plugin.loose-1.0.0.zip").unlink()
        os.symlink(self.base / "elsewhere.zip", folder / "plugin.loose-1.0.0.zip")
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(str(folder),)), fresh=True)
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, result.status)

    def test_a_source_is_a_candidate_not_proof_wrong_content_is_refused(self):
        self.install("plugin.loose", "1.0.0")
        other = _addon_zip("plugin.loose", "1.0.0", files={"addon.xml": plain_xml("plugin.loose", "1.0.0"), "lib.py": b"EVIL = 1\n"})
        self.mirror.route("files.example.org", "/pub/plugin.loose-1.0.0.zip", body=other)
        offered = self.acquire("plugin.loose", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)))
        self.assertEqual(CaptureStatus.INCOMPLETE_ARTIFACT, offered.status)      # never accepted as the original
        self.assertTrue(offered.local_capture_eligible)                          # D-045: only a consented local copy
        self.assertIn("differs", offered.error)
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=("https://files.example.org/pub/",)),
                              approvals=(("plugin.loose", "1.0.0"),), fresh=True)
        self.assertEqual("installed_local_capture", result.source)

    def test_unusable_source_strings_are_ignored(self):
        self.install("plugin.loose", "1.0.0")
        result = self.acquire("plugin.loose", "1.0.0", self.backend(sources=(
            "http://insecure.example.org/", "smb://nas/share", "special://home/", "https://127.0.0.1/pub/", "relative/dir")))
        self.assertTrue(result.local_capture_eligible)
        self.assertEqual([], [r for r in self.mirror.requests if r[0] not in (HOST,)])


class SafetyTests(Fixture):
    def test_platform_provided_add_ons_are_never_acquired_or_packaged(self):
        (self.application / "skin.bundled").mkdir()
        (self.application / "skin.bundled" / "addon.xml").write_bytes(repo_xml("skin.bundled", ALPHA))
        self.listing.append({"addonid": "skin.bundled", "version": "1.0.0", "enabled": True, "installed": True,
                             "broken": False, "path": "special://xbmc/addons/skin.bundled/", "type": "xbmc.gui.skin",
                             "dependencies": []})
        self.origins["skin.bundled"] = "repository.alpha"
        backend = self.backend(sources=("https://files.example.org/pub/",))
        from resources.lib.official_repository import RepositoryArtifactRefusal
        with self.assertRaises(RepositoryArtifactRefusal):
            backend.get_origin_artifact("skin.bundled", "1.0.0")
        with self.assertRaises(RepositoryArtifactRefusal):
            backend.get_file_source_artifact("skin.bundled", "1.0.0")
        self.assertFalse(backend.is_repository_only("skin.bundled", "1.0.0"))

    def test_store_and_package_cache_still_come_first(self):
        archive = self.install("plugin.alpha", "1.0.0", origin="repository.alpha")
        (self.packages / "plugin.alpha-1.0.0.zip").write_bytes(archive)
        self.assertEqual("package_cache", self.acquire("plugin.alpha", "1.0.0").source)
        self.assertEqual([], self.mirror.requests)
        self.assertEqual("artifact_store", self.acquire("plugin.alpha", "1.0.0").source)

    def test_consent_is_still_required_for_ordinary_add_ons_and_only_after_the_official_index_proves_absence(self):
        self.install("plugin.plain", "1.0.0")
        result = self.acquire("plugin.plain", "1.0.0")
        self.assertTrue(result.local_capture_eligible)
        approved = self.acquire("plugin.plain", "1.0.0", approvals=(("plugin.plain", "1.0.0"),))
        self.assertEqual(LOCAL_CAPTURE_SOURCE, approved.source)
        offline = self.mirror
        offline.connect_errors[HOST] = TimeoutError("slow")
        self.assertFalse(self.acquire("plugin.plain", "1.0.0", self.backend()).local_capture_eligible)

    def test_cancellation_between_add_ons_stops_before_any_further_network_work(self):
        from resources.lib.frozen import CaptureCancelled
        self.install_repository("repository.alpha", ALPHA)
        a1 = self.install("plugin.a1", "1.0.0", origin="repository.alpha")
        a2 = self.install("plugin.a2", "1.0.0", origin="repository.alpha")
        self.publish(ALPHA, [("plugin.a1", "1.0.0", a1), ("plugin.a2", "1.0.0", a2)], sidecar=False)
        calls = {"n": 0}

        def cancel():
            calls["n"] += 1
            return calls["n"] > 1
        with self.assertRaises(CaptureCancelled):
            capture_frozen_build(backend=self.backend(), store=self.store, build_id="b1", name="b",
                                 created_at="2026-12-09T00:00:00Z", root_addon_ids=("plugin.a1", "plugin.a2"),
                                 should_cancel=cancel)
        self.assertEqual([], [r for r in self.mirror.requests if r[0] == ALPHA and "plugin.a2" in r[1]])


class CreateSummaryTests(unittest.TestCase):
    """A repository-only add-on is packaged without any question and is counted in the Create summary."""

    def setUp(self):
        from resources.lib.create_capture import CreateBuildCaptureEngine
        from resources.lib.create_workflow import CreateBuildWorkflow
        from tests.test_local_capture_fallback import CreateIntegrationTests, LocalBackend
        CreateIntegrationTests.setUp(self)
        base = self.base

        class RepositoryRootBackend(LocalBackend):
            def is_repository_only(self, addon_id, version):
                return addon_id == self.ROOT
        base.inventory = RepositoryRootBackend(list(base.inventory.addons), dict(base.inventory.addon_xml),
                                               package_cache=dict(base.inventory.package_cache))
        base.engine = CreateBuildCaptureEngine(inventory=base.inventory, artifact_store=base.artifacts,
            configuration=base.config, inspect_state=lambda: base.state)
        base.factory.return_value = base.engine
        base.workflow = CreateBuildWorkflow(inventory=base.inventory, inspect_state=lambda: base.state,
            library=base.library, engine_factory=base.factory, private_store_factory=base.private_factory,
            catalog=base.workflow.catalog, clock=base.clock)
        base.session = base.workflow.open("Current device")
        base.session.name = "My Build"
        base.session.include_private = False

    def test_no_consent_is_asked_and_the_summary_counts_the_automatic_copy(self):
        asked = []
        self.base.workflow.confirm_local_capture = lambda candidates: asked.append(candidates) or ()
        terminal = self.base.workflow.execute(self.base.workflow.preview(self.base.session))
        self.assertEqual([], asked)
        self.assertEqual(32736, terminal.string_id)
        self.assertEqual((1, 1), (terminal.local_copy_count, terminal.repository_copy_count))
        entry = self.base.artifacts.find("plugin.demo", "1.0.0")
        self.assertEqual(LOCAL_REPOSITORY_CAPTURE_SOURCE, entry.source)

    def test_the_summary_string_exists_and_names_the_count(self):
        text = (Path(__file__).resolve().parents[1] / "resources/language/resource.language.en_gb/strings.po").read_text()
        self.assertIn('msgctxt "#32941"\nmsgid "Repository add-ons packaged automatically from their installed copies: %d"', text)


class DiscoveryTests(unittest.TestCase):
    def test_origins_are_read_read_only_and_bad_input_means_no_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "Addons33.db")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE installed (id INTEGER PRIMARY KEY, addonID TEXT UNIQUE, enabled BOOLEAN, "
                        "installDate TEXT, lastUpdated TEXT, lastUsed TEXT, origin TEXT NOT NULL DEFAULT '', "
                        "disabledReason INTEGER NOT NULL DEFAULT 0)")
            con.executemany("INSERT INTO installed(addonID, origin) VALUES (?,?)", [
                ("plugin.a", "repository.alpha"), ("plugin.b", ""), ("../bad", "repository.alpha"), ("plugin.c", "bad origin!")])
            con.commit()
            con.close()
            before = hashlib.sha256(open(db, "rb").read()).hexdigest()
            self.assertEqual({"plugin.a": "repository.alpha"}, read_installed_origins(db))
            self.assertEqual(before, hashlib.sha256(open(db, "rb").read()).hexdigest())
            self.assertEqual({}, read_installed_origins(os.path.join(tmp, "missing.db")))
            link = os.path.join(tmp, "link.db")
            os.symlink(db, link)
            self.assertEqual({}, read_installed_origins(link))
            open(os.path.join(tmp, "junk.db"), "wb").write(b"not a database")
            self.assertEqual({}, read_installed_origins(os.path.join(tmp, "junk.db")))

    def test_file_sources_keep_only_https_and_absolute_directories_and_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sources.xml")
            body = "".join(f"<source><name>n</name><path pathversion='1'>{p}</path></source>" for p in (
                "https://a.example.org/x/", "http://b.example.org/", "smb://nas/s", "special://home/", "/Users/me/zips",
                "https://a.example.org/x/"))
            open(path, "w").write(f"<sources><files>{body}</files></sources>")
            self.assertEqual(("https://a.example.org/x/", "/Users/me/zips"), read_file_sources(path))
            open(path, "w").write("<!DOCTYPE x><sources/>")
            self.assertEqual((), read_file_sources(path))
            self.assertEqual((), read_file_sources(os.path.join(tmp, "none.xml")))


if __name__ == "__main__":
    unittest.main()
