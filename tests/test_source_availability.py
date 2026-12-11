"""A source that answers with a redirect to a website root or an unrelated file delivered no package: it is
unavailable (never followed, never consumed), while every genuinely hostile redirect stays a hard refusal and no
rejected destination is ever resolved or contacted. Production getter and acquirer; the network is a fake mirror."""
import unittest
import zipfile

from resources.lib import failure_catalog as fc
from resources.lib.frozen import CaptureStatus, classify_refusal
from resources.lib.official_repository import (
    BoundedHttpsGetter, RepositoryArtifactRefusal, RepositoryArtifactUnavailable,
)
from resources.lib.local_capture import LOCAL_REPOSITORY_CAPTURE_SOURCE
from tests.test_official_repository_artifacts import FakeMirror, HOST
from tests.test_source_aware_acquisition import Fixture, repo_xml, plain_xml

TAIL = ("redwizardrepo", "21omega", "addons.xml")
START = "https://repo.example.org/redwizardrepo/21omega/addons.xml"
ELSEWHERE = "other.example.net"


class GetterTests(unittest.TestCase):
    def setUp(self):
        self.mirror = FakeMirror()
        self.getter = BoundedHttpsGetter(connect=self.mirror.connect, resolve=self.mirror.resolve)

    def get(self, location):
        self.mirror.redirect("repo.example.org", "/redwizardrepo/21omega/addons.xml", location)
        return self.getter.get(START, max_bytes=1024, tail=TAIL)

    def contacted(self):
        return {h for h, _ in self.mirror.requests} | set(self.mirror.resolutions)

    def test_unrelated_but_safe_destinations_are_unavailable_and_never_contacted(self):
        for location in ("https://www.google.com/", "https://www.google.com", "/", "/index.html", "/login/",
                         f"https://{ELSEWHERE}/somewhere/else.html", "https://repo.example.org/redwizardrepo/addons.xml",
                         f"https://{ELSEWHERE}/redwizardrepo/21omega/addons.xml/"):
            with self.subTest(location=location):
                self.setUp()
                with self.assertRaises(RepositoryArtifactUnavailable):
                    self.get(location)
                self.assertTrue(self.contacted() <= {"repo.example.org"}, self.contacted())

    def test_a_legitimate_mirror_redirect_is_still_followed(self):
        self.mirror.route(ELSEWHERE, "/mirror/redwizardrepo/21omega/addons.xml", body=b"<addons/>")
        self.assertEqual(b"<addons/>", self.get(f"https://{ELSEWHERE}/mirror/redwizardrepo/21omega/addons.xml"))
        self.assertIn(ELSEWHERE, self.contacted())

    def test_hostile_redirects_stay_hard_refusals_and_are_never_contacted(self):
        hostile = ("http://www.google.com/", "ftp://x.example.org/addons.xml", "https://user:pw@x.example.org/addons.xml",
                   "https://x.example.org:8443/redwizardrepo/21omega/addons.xml", "https://127.0.0.1/a/addons.xml",
                   "https://[::1]/addons.xml", "https://x.example.org/a/../addons.xml",
                   "https://x.example.org/%2e%2e/addons.xml", "https://x.example.org/%252e/addons.xml",
                   "https://x.example.org/a\\b/addons.xml", "https://x.example.org/addons.xml?token=1",
                   "https://x.example.org/addons.xml#frag", "https://x.example.org/./addons.xml", "https://",
                   "https://x.example.org//addons.xml", "https:///addons.xml", "", "   ", "x" * 5000,
                   "//", "///", "///login", "////", "//?x", "// ", "//#f", "/\\/x", "//:443/x",
                   "https://x.example.org/\tadd\nons.xml", "https://www.google.com/\r\n", "https:/\t/www.google.com/", "/\n/",
                   "ht\ttps://x.example.org/redwizardrepo/21omega/addons.xml", "/ind\x00ex.html", "/a\x1fb", "/a\x7fb", "/a\u200bb", "/a\u2028b", "https://x.example.org/a b/addons.xml")
        for location in hostile:
            with self.subTest(location=location[:60]):
                self.setUp()
                with self.assertRaises(RepositoryArtifactRefusal) as caught:
                    self.get(location)
                self.assertNotIsInstance(caught.exception, RepositoryArtifactUnavailable)
                self.assertTrue(self.contacted() <= {"repo.example.org"}, self.contacted())

    def test_a_redirect_loop_is_a_hard_refusal(self):
        self.mirror.redirect("repo.example.org", "/redwizardrepo/21omega/addons.xml", START)
        with self.assertRaises(RepositoryArtifactRefusal) as caught:
            self.getter.get(START, max_bytes=1024, tail=TAIL)
        self.assertNotIsInstance(caught.exception, RepositoryArtifactUnavailable)

    def test_statuses_are_not_reclassified(self):
        self.mirror.route("repo.example.org", "/redwizardrepo/21omega/addons.xml", status=403)
        with self.assertRaises(RepositoryArtifactRefusal):
            self.getter.get(START, max_bytes=1024, tail=TAIL)


RW = "repo.redwizard.xyz"
DESCRIPTOR = (
    b'<addon id="repository.redwizard" name="r" version="1.2.2"><extension point="xbmc.addon.repository" name="r">'
    b'<dir><info compressed="false">https://repo.redwizard.xyz/redwizardrepo/main/addons.xml</info>'
    b'<checksum>https://repo.redwizard.xyz/redwizardrepo/main/addons.xml.md5</checksum>'
    b'<datadir zip="true">https://repo.redwizard.xyz/redwizardrepo/main/</datadir></dir>'
    b'<dir minversion="20.9.0" maxversion="21.8.9"><info compressed="false">https://repo.redwizard.xyz/redwizardrepo/21omega/addons.xml</info>'
    b'<checksum>https://repo.redwizard.xyz/redwizardrepo/21omega/addons.xml.md5</checksum>'
    b'<datadir zip="true">https://repo.redwizard.xyz/redwizardrepo/21omega/</datadir></dir></extension>'
    b'<extension point="xbmc.addon.metadata"><summary>r</summary></extension></addon>')


class AcquisitionTests(Fixture):
    ID, VER = "plugin.video.redlight", "3.3.2"

    def website_root(self, target="https://www.google.com/"):
        self.install("repository.redwizard", "1.2.2", xml=DESCRIPTOR)
        for d in ("main", "21omega"):
            for p in ("addons.xml", "addons.xml.md5"):
                self.mirror.redirect(RW, f"/redwizardrepo/{d}/{p}", target)

    def ordinary(self, target="https://www.google.com/"):
        self.website_root(target)
        self.install(self.ID, self.VER, origin="repository.redwizard")

    def contacted(self):
        return {h for h, _ in self.mirror.requests} | set(self.mirror.resolutions)

    def test_ordinary_add_on_is_offered_a_local_copy_not_refused(self):
        self.ordinary()
        offered = self.acquire(self.ID, self.VER)
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, True, "NOT_IN_OFFICIAL_INDEX"),
                         (offered.status, offered.local_capture_eligible, offered.reason))
        self.assertNotIn("www.google.com", self.contacted())
        taken = self.acquire(self.ID, self.VER, approvals=((self.ID, self.VER),), fresh=True)
        self.assertEqual((CaptureStatus.COMPLETE, "installed_local_capture"), (taken.status, taken.source))

    def test_repository_only_add_on_is_captured_automatically(self):
        self.website_root()
        self.install("repository.gamma", "1.0.0", xml=repo_xml("repository.gamma", "gamma.example.org"),
                     origin="repository.redwizard")
        result = self.acquire("repository.gamma", "1.0.0")
        self.assertEqual((CaptureStatus.COMPLETE, LOCAL_REPOSITORY_CAPTURE_SOURCE), (result.status, result.source))
        self.assertNotIn("www.google.com", self.contacted())

    def test_unrelated_safe_destinations_behave_the_same(self):
        for target in ("/index.html", f"https://{ELSEWHERE}/page.html", "/dir/"):
            with self.subTest(target=target):
                self.setUp()
                self.ordinary(target)
                result = self.acquire(self.ID, self.VER)
                self.assertEqual((True, "NOT_IN_OFFICIAL_INDEX"), (result.local_capture_eligible, result.reason))
                self.assertNotIn(ELSEWHERE, self.contacted())

    def test_a_hostile_redirect_still_blocks_with_no_offer_and_is_never_contacted(self):
        for target in ("http://evil.example.net/", "https://u:p@evil.example.net/addons.xml",
                       "https://evil.example.net:8443/x/addons.xml", "https://evil.example.net/a/../addons.xml"):
            with self.subTest(target=target):
                self.setUp()
                self.ordinary(target)
                result = self.acquire(self.ID, self.VER, approvals=((self.ID, self.VER),))
                self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False),
                                 (result.status, result.local_capture_eligible))
                self.assertIn(result.reason, ("SOURCE_REFUSED", "NETWORK"))
                self.assertNotEqual(fc.D_REFUSED, result.detail)                 # and the detail is specific
                self.assertNotIn("evil.example.net", self.contacted())

    def test_malformed_authority_locations_never_authorise_a_fallback_from_any_source(self):
        folder = self.base / "drop"
        folder.mkdir()
        for target in ("//", "///login", "////", "/\t/", "https://www.google.com/\r\n", "/in\ndex.html", "https:/\t/www.google.com/"):
            with self.subTest(target=target):
                self.setUp()
                self.ordinary(target)
                result = self.acquire(self.ID, self.VER, approvals=((self.ID, self.VER),))
                self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))
                self.setUp()                                          # the same through a File Manager source
                self.install(self.ID, self.VER)
                for path in (f"/pub/{self.ID}-{self.VER}.zip", f"/pub/{self.ID}/{self.ID}-{self.VER}.zip"):
                    self.mirror.redirect("files.example.org", path, target)
                result = self.acquire(self.ID, self.VER, self.backend(sources=("https://files.example.org/pub/",)),
                                      approvals=((self.ID, self.VER),))
                self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False), (result.status, result.local_capture_eligible))

    def test_403_keeps_its_existing_hard_handling(self):
        self.install("repository.redwizard", "1.2.2", xml=DESCRIPTOR)
        for d in ("main", "21omega"):
            for p in ("addons.xml", "addons.xml.md5"):
                self.mirror.route(RW, f"/redwizardrepo/{d}/{p}", status=403)
        self.install(self.ID, self.VER, origin="repository.redwizard")
        result = self.acquire(self.ID, self.VER, approvals=((self.ID, self.VER),))
        self.assertEqual((CaptureStatus.INCOMPLETE_ARTIFACT, False, "NETWORK"),
                         (result.status, result.local_capture_eligible, result.reason))


class DiagnosticTests(unittest.TestCase):
    MESSAGES = (
        "official repository URL carries credentials", "official repository URL uses a non-default port",
        "official repository URL is not HTTPS", "official repository URL path is unsafe",
        "bundled repository configuration is invalid", "bundled repository index name is unexpected",
        "repository configuration names another add-on", "add-on is not a repository", "official index is invalid",
        "installed add-on content has an unsafe name", "installed add-on content has too many entries",
        "installed add-on content could not be read safely", "installed add-on location is not trusted",
        "exact add-on identity is invalid", "platform-provided add-ons are never acquired",
    )

    def test_no_known_refusal_is_generic_any_more(self):
        for message in self.MESSAGES:
            with self.subTest(message=message):
                reason, detail = classify_refusal(RepositoryArtifactRefusal(message))
                self.assertNotEqual(fc.D_REFUSED, detail)
                self.assertIn(detail, fc.DETAILS)
                self.assertEqual(detail, fc.safe_detail(detail))

    def test_details_never_echo_the_message(self):
        _, detail = classify_refusal(RepositoryArtifactRefusal("official repository URL carries credentials user:secret"))
        self.assertNotIn("secret", detail)

    def test_unrelated_redirect_unavailable_is_named(self):
        self.assertEqual(("NETWORK", fc.D_REDIRECT_UNRELATED), classify_refusal(
            RepositoryArtifactUnavailable("official repository redirected to an unrelated location")))

    def test_an_unknown_refusal_still_gets_the_generic_sentence(self):
        self.assertEqual(fc.D_REFUSED, classify_refusal(RepositoryArtifactRefusal("something new"))[1])


if __name__ == "__main__":
    unittest.main()
