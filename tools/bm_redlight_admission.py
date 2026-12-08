"""Minimum admission bridge for the D-034 native Red Light test (NOT a general attestation framework).

Derives ONE in-process ``DisposableAdmission`` from the accepted profile-isolation evidence and
hands the same verified identity to (a) fixture staging (``bm_item8_transfer.stage(admission=...)``)
and (b) the sandbox launcher (``ProductionOperations(admission_provider=adm.launcher_admission)``).

Authority comes only from the isolation helper's hash-chained journal plus fresh, independent
filesystem observation. No self-written marker, caller assertion or file this bridge writes is
authority; the bridge writes nothing.

What the evidence proves, and what it does not
* PROVEN: the original profile is preserved at its recorded location and verifies byte-for-byte
  against its recorded evidence; the journal is a valid, un-advanced ``preserved`` operation (not
  parked, quarantined, torn or reconciled-pending); Kodi is stopped; the active tree is a real
  directory, on the same volume, with an identity different from the original, free of
  transaction/hold/publication artifacts, with a readable ``services.deviceuuid`` that is the
  expected value and differs from the original's.
* PROVEN (the "fresh" predicate, ``af3_disjoint``): no regular, non-empty file of the active tree has
  the same path and the same bytes as the original. A clone of the original therefore cannot pass.
* NOT PROVEN: that the helper or anyone *created* the active tree, or that it is a pristine default
  Estuary profile. No existing record proves creation; ``af3_disjoint`` is the smallest honest
  substitute and is reported as such.
Identity continuity across staging and launch is in-process only: the object is not persisted.
"""

from __future__ import annotations

import os
import stat
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from tools import bm_profile_isolation as p
from tools.bm_sandbox_launch import Admission, PINNED_POLICY_SHA256

# Signed Team Kodi 21.3 release executable recorded by the accepted 2026-11-20 U1 identity
# verification (.orchestrator/HANDOFF.md). The launcher compares it with its own measurement.
PINNED_EXECUTABLE_SHA256 = "565ed77a5279df1d34586ba86bf59d81007d125e6593b18866b139718e4bad3c"


def _uuid(userdata_fd: int) -> str:
    try:
        fd = os.open("guisettings.xml", p.FILE, dir_fd=userdata_fd)
    except OSError:
        raise p.Refusal("admission_uuid_unreadable") from None
    try:
        data = os.read(fd, 8 * 1024 * 1024 + 1)
    finally:
        os.close(fd)
    try:
        if len(data) > 8 * 1024 * 1024:
            raise ValueError
        root = ET.fromstring(data)
        found = [s.text or "" for s in root.iter("setting") if s.get("id") == "services.deviceuuid"]
    except Exception:
        raise p.Refusal("admission_uuid_unreadable") from None
    p.need(len(found) == 1 and found[0], "admission_uuid_unreadable")
    return found[0]


def production_isolation() -> Any:
    """The ONLY helper production code uses: bound to the one authorized Test.app. Tests patch this."""
    from tools import bm_test_app as bm
    return p.Isolation(bm.Services.production())


def _identity(op: str, active_id: tuple, uuid: str, head: str) -> str:
    return "%s:%d:%d:%s:%s" % (op, *active_id, uuid, head)


# The exact state the supported Red Light Install leaves while it awaits the restart it requires.
PENDING_STATUS = "QUIESCENCE_RESTART_REQUIRED"
REDLIGHT_HOLD = ("plugin.video.redlight",)
_COORDINATOR_LOCKS = ("restart_transaction.lock", "frozen_install_transaction.lock",
                      "create_capture_transaction.lock")


def _tree_uuid(parent_fd: int, name: str) -> str:
    root = os.open(name, p.DIR, dir_fd=parent_fd)
    try:
        user = os.open("userdata", p.DIR, dir_fd=root)
        try:
            return _uuid(user)
        finally:
            os.close(user)
    finally:
        os.close(root)


# The one reviewed installation whose files may legitimately coincide with the preserved original (which
# already holds Build Manager). Pinned here, never supplied by a caller: the Git commit that was staged and
# the SHA-256 of its stage manifest. Both add-on trees must still match that manifest AND the Git objects of
# that commit at admission time; nothing written by the stage tool is trusted on its own.
POST_STAGE_PIN = {
    "commit": "8f4d84ae1b0a434e3c81044fe8fb24362bf8802a",
    "manifest_sha256": "1d05b8f086bc5bc2de030e0e46db4904583ae330c0d08cefaca23053d4c79ab9",
    "manifest_path": ("/Users/eengert/Documents/Kodi/qualification-inputs/d034-smoke-evidence-20261205/"
                      "stage-20261205T131942Z-8f4d84ae1b0a/stage_manifest.json"),
}
POST_STAGE_REPO = Path(__file__).resolve().parents[1]


def _post_stage_files(helper: Any) -> dict:
    """{opaque path key: expected file sha256} for the two installed add-on trees, or {} when this profile
    holds no installation of the pinned stage.

    Established here, not assumed: the pinned manifest file hash, its pinned commit, and the installed trees
    equal to both the manifest and the commit's Git objects (``verify_installed`` with Git binding). Any other
    state of the add-on trees yields no allowance (so shared files simply refuse as before) or refuses.
    """
    from tools import bm_test_app as app
    target = helper.target
    present = [os.path.lexists(os.fspath(target.addon_dir(name))) for name in (app.BUILD_MANAGER_ID, app.DRIVER_ID)]
    if not any(present):
        return {}
    pin = POST_STAGE_PIN
    try:
        manifest, sha = app.load_manifest(pin["manifest_path"], helper.services)
        p.need(sha == pin["manifest_sha256"] and manifest["candidate"]["commit"] == pin["commit"],
               "post_stage_manifest_mismatch")
        report = app.verify_installed(helper.services, manifest, git_repo=POST_STAGE_REPO)
        p.need(report["installed_equals_candidate"] is True, "post_stage_install_mismatch")
        # The shared verifier deliberately ignores Python caches (ordinary runs create them). This
        # pre-first-launch admission requires the exact staged trees: no ignored cache directory or file.
        for tree_id in (app.BUILD_MANAGER_ID, app.DRIVER_ID):
            tree = report["trees"].get(tree_id)
            p.need(isinstance(tree, dict), "post_stage_cache_present")
            for counter in ("ignored_pycache_dirs", "ignored_pyc_files"):
                value = tree.get(counter)
                p.need(type(value) is int and value == 0, "post_stage_cache_present")
    except app.HelperError:
        raise p.Refusal("post_stage_unverified") from None
    allowed = {}
    for key in ("build_manager", "driver"):
        tree = manifest[key]
        for entry in tree["files"]:
            rel = "/addons/%s/%s" % (tree["install_dir"], entry["path"])
            allowed[p.digest(rel.encode())] = entry["sha256"]
    return allowed


_FIXTURE_ARTIFACT_DIR = "/userdata/addon_data/script.build.manager/frozen-artifacts/artifacts/"


def _fixture_artifact_files() -> dict:
    """{opaque path key: pinned sha256} for the six public ZIPs of the reviewed Item 8 fixture only.

    These are content-addressed public packages that the preserved original may legitimately also hold. This
    allowance is about disjointness of identical files ONLY: the exact canonical path plus a file hash equal to
    the pinned package hash. It is not evidence that the frozen artifacts are intact; package integrity is
    authenticated elsewhere (the transfer's artifact validation). No sidecar, library state, overlay or other path.
    """
    from tools import bm_item8_fixture as fixture
    return {p.digest((_FIXTURE_ARTIFACT_DIR + sha + ".zip").encode()): sha
            for _version, sha in fixture.PACKAGES.values()}


def _disjoint(active: dict, original: dict, allowed: Optional[dict] = None) -> None:
    allowed = allowed or {}
    for key, row in active.items():
        old = original.get(key)
        if ("bytes" in row and old is not None and "bytes" in old and row["size"] > 0
                and row["bytes"] == old["bytes"] and row["size"] == old["size"]):
            if allowed.get(key) == row["bytes"]:          # a file of the verified, pinned installation
                continue
            raise p.Refusal("af3_content_carried_over")


@dataclass(frozen=True)
class DisposableAdmission:
    helper: Any
    operation: str
    head: str                    # digest of the journal's last (preserved) record
    original_id: tuple
    active_id: tuple
    device_uuid: str
    pending: Optional[tuple] = None   # (build_id, overlay_id): relaunch mode, exact pending-restart state

    @property
    def portable(self) -> Path:
        return Path(self.helper.target.portable_data)

    # ---- verification ------------------------------------------------------------------------
    def _observe(self, *, full: bool) -> None:
        h, paths = self.helper, self.helper.paths(self.operation)
        h.safety()                                   # conclusive stopped-process check
        with p.directory(h.parent) as fd:
            names = [n for n in os.listdir(fd) if n.startswith(".bm-profile-isolation-")]
            p.need(names == [paths["record"]], "admission_operation_invalid")
            journal = os.open(paths["record"], p.DIR, dir_fd=fd)
            try:
                rec, _ = h.load(journal, self.operation, fd)
            finally:
                os.close(journal)
            p.need(rec["phase"] == "preserved" and "quarantine" not in rec and rec["fresh"] is None,
                   "admission_phase_invalid")
            p.need(p.digest(p.encoded(rec)) == self.head, "admission_stale")
            orig, act = p.exists(fd, paths["original"]), p.exists(fd, paths["active"])
            p.need(orig is not None and act is not None and tuple(p.identity(orig)) == self.original_id
                   and tuple(p.identity(act)) == self.active_id and self.active_id != self.original_id
                   and tuple(rec["original"][p.digest(b"")]["id"]) == self.original_id,
                   "admission_identity_mismatch")
            if full:
                p.verify(fd, paths["original"], rec["original"], h.native, renamed=True)
                h.bind_publication(h.clear_transactions(fd, paths["original"], original=True), rec["original"])
                if self.pending is None:
                    h.clear_transactions(fd, paths["active"])        # initial: disposable must be clean
                    allowed = _post_stage_files(h)
                    if allowed:                                   # only beside the verified, pinned installation
                        allowed = {**_fixture_artifact_files(), **allowed}
                    _disjoint(p.snapshot(fd, paths["active"], h.native), rec["original"], allowed)
                else:
                    self._pending_guard(fd, paths["active"])         # relaunch: exactly the pending Install
                p.need(_tree_uuid(fd, paths["active"]) == self.device_uuid
                       and self.device_uuid != _tree_uuid(fd, paths["original"]), "admission_uuid_mismatch")

    def _pending_guard(self, fd: int, active: str) -> None:
        """Accept ONLY the supported Red Light Install's pending-restart coordinator state.

        Nothing is cleared, acknowledged, released or advanced; unknown state refuses.
        """
        from resources.lib.frozen_install import FrozenInstallPhase, FrozenInstallStore, FrozenLifecycleStage
        h = self.helper
        build_id, overlay_id = self.pending
        root = os.open(active, p.DIR, dir_fd=fd)
        try:
            p.need(p.exists(root, ".bm-stage") is None, "pending_state_unexpected")
            data = root
            for part in ("userdata", "addon_data", "script.build.manager"):
                nxt = os.open(part, p.DIR, dir_fd=data)
                if data != root:
                    os.close(data)
                data = nxt
            try:
                found = os.listdir(data)
                p.need("frozen_install_transaction.json" in found and "restart_transaction.json" not in found,
                       "pending_state_unexpected")
                for name in found:
                    if name == "frozen_install_transaction.json":
                        continue
                    if name in _COORDINATOR_LOCKS or name in p.UX_LOCKS:
                        # The UX lock carriers get exactly the coordinators' descriptor-bound verification:
                        # regular file, one link, our uid, no group/other write, stable identity, and a
                        # non-blocking exclusive lock (so no live writer). Never deleted or modified.
                        h.probe_lock(data, name)
                    elif ("transaction" in name or "hold" in name or name.endswith(".lock")
                          or name == "applied-publication.json" or name.startswith((".stage-", ".frozen-install."))
                          or p.unexpected_ux_name(name)):
                        # An unknown lock, or a result record / interrupted write (not the supported state).
                        raise p.Refusal("pending_state_unexpected")
                    elif name == "build-library":
                        child = os.open(name, p.DIR, dir_fd=data)
                        try:
                            h.coordinator_guard(child, library=True)
                        finally:
                            os.close(child)
                    elif name in ("private_overlays", "frozen-artifacts"):
                        kind = "private" if name == "private_overlays" else "artifact-root"
                        h.producer_directory(data, name, lambda child, k=kind: h.producer_guard(child, k))
                    elif name == "install_resolutions":
                        child = os.open(name, p.DIR, dir_fd=data)
                        try:
                            h.resolution_guard(child)
                        finally:
                            os.close(child)
            finally:
                if data != root:
                    os.close(data)
        finally:
            os.close(root)
        from resources.lib.build_library import BuildLibrary, isolated_library_install_authority
        library = str(h.target.build_library_dir)
        try:
            # Production parser; the transaction's library root must be THIS profile's library.
            with isolated_library_install_authority(BuildLibrary(library)):
                tx = FrozenInstallStore.read_snapshot(Path(h.target.bm_data_dir))
        except Exception:
            raise p.Refusal("pending_state_invalid") from None
        p.need(tx is not None and tx.library_target is not None and tx.library_target.source.root == library,
               "pending_state_mismatch")
        # Resolve the ACTUAL staged entry through the trusted library API (read-only): the entry must
        # verify, be this build, declare this overlay and contain the transaction's logical device profile.
        entry_id = tx.library_target.source.entry_id
        try:
            lib = BuildLibrary(library)
            entry, overlays = lib.get(entry_id), lib.private_identifiers(entry_id)
        except Exception:
            raise p.Refusal("pending_state_mismatch") from None
        p.need(entry.entry_id == entry_id and entry.build_id == build_id == tx.build_id
               and overlay_id in overlays and tx.private_overlay_id == overlay_id
               and isinstance(tx.device_profile_id, str) and tx.device_profile_id
               and tx.device_profile_id == tx.library_target.device_profile_id
               and tx.device_profile_id in entry.device_profiles, "pending_state_mismatch")
        p.need(tx is not None and tx.phase is FrozenInstallPhase.AWAITING_RESTART
               and tx.lifecycle_stage is FrozenLifecycleStage.QUIESCENCE_AWAITING_RESTART
               and tx.activation_hold_released is False and tuple(tx.activation_hold_ids) == REDLIGHT_HOLD
               and tx.status_code == PENDING_STATUS and tx.lifecycle_restart_count == 1
               and tx.restart_transaction_id == "" and tx.private_overlay_required is True
               and tx.build_id == build_id and tx.private_overlay_id == overlay_id
               and tx.library_target is not None, "pending_state_mismatch")
        again = p.exists(fd, active)       # the tree read through its path is still the admitted one
        p.need(again is not None and tuple(p.identity(again)) == self.active_id, "admission_identity_mismatch")

    def recheck(self, portable_fd: int) -> None:
        """Light per-write check used by staging: the destination descriptor IS the admitted tree."""
        p.need(tuple(p.identity(os.fstat(portable_fd))) == self.active_id, "admission_identity_mismatch")
        self._observe(full=False)

    def verify_full(self) -> None:
        self._observe(full=True)

    def launcher_admission(self) -> Admission:
        """Provider for ``bm_sandbox_launch.ProductionOperations``; re-verifies everything first."""
        self.verify_full()
        return Admission(profile_identity=_identity(self.operation, self.active_id, self.device_uuid, self.head),
                         policy_sha256=PINNED_POLICY_SHA256, executable_sha256=PINNED_EXECUTABLE_SHA256)


def admit(helper: Any, operation: str, *, expected_device_uuid: str,
          pending: Optional[tuple] = None) -> DisposableAdmission:
    """Verify helper evidence + the live disposable tree; return the admission or raise Refusal."""
    p.need(isinstance(expected_device_uuid, str) and expected_device_uuid, "admission_uuid_unreadable")
    paths = helper.paths(operation)
    helper.safety()
    with p.directory(helper.parent) as fd:
        names = [n for n in os.listdir(fd) if n.startswith(".bm-profile-isolation-")]
        p.need(names == [paths["record"]], "admission_operation_invalid")
        journal = os.open(paths["record"], p.DIR, dir_fd=fd)
        try:
            rec, _ = helper.load(journal, operation, fd)
        finally:
            os.close(journal)
        act = p.exists(fd, paths["active"])
        orig = p.exists(fd, paths["original"])
        p.need(act is not None and orig is not None and stat.S_ISDIR(act.st_mode), "admission_identity_mismatch")
    adm = DisposableAdmission(helper, operation, p.digest(p.encoded(rec)),
                              tuple(rec["original"][p.digest(b"")]["id"]), tuple(p.identity(act)),
                              expected_device_uuid, pending)
    adm.verify_full()
    return adm


def launch_admission(helper: Any, operation: str, device_uuid: str, *, prior_identity: Optional[str] = None,
                     build_id: Optional[str] = None, overlay_id: Optional[str] = None) -> Admission:
    """Initial launch: strict clean-profile admission. Relaunch: the same tree identity, plus exactly the
    supported Red Light Install pending-restart state. The caller must already have validated that
    ``prior_identity`` came from a launch record issued by the launcher."""
    if prior_identity is None:
        return admit(helper, operation, expected_device_uuid=device_uuid).launcher_admission()
    p.need(isinstance(build_id, str) and build_id and isinstance(overlay_id, str) and overlay_id,
           "pending_state_mismatch")
    adm = admit(helper, operation, expected_device_uuid=device_uuid, pending=(build_id, overlay_id))
    result = adm.launcher_admission()
    p.need(result.profile_identity == prior_identity, "admission_identity_mismatch")
    return result
