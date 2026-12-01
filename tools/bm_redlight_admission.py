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
from typing import Any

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


def _disjoint(active: dict, original: dict) -> None:
    for key, row in active.items():
        old = original.get(key)
        if ("bytes" in row and old is not None and "bytes" in old and row["size"] > 0
                and row["bytes"] == old["bytes"] and row["size"] == old["size"]):
            raise p.Refusal("af3_content_carried_over")


@dataclass(frozen=True)
class DisposableAdmission:
    helper: Any
    operation: str
    head: str                    # digest of the journal's last (preserved) record
    original_id: tuple
    active_id: tuple
    device_uuid: str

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
                p.verify(fd, paths["original"], rec["original"], h.native)
                h.clear_transactions(fd, paths["original"])          # original: always strict
                h.clear_transactions(fd, paths["active"])            # disposable must be clean
                _disjoint(p.snapshot(fd, paths["active"], h.native), rec["original"])
                p.need(_tree_uuid(fd, paths["active"]) == self.device_uuid
                       and self.device_uuid != _tree_uuid(fd, paths["original"]), "admission_uuid_mismatch")

    def recheck(self, portable_fd: int) -> None:
        """Light per-write check used by staging: the destination descriptor IS the admitted tree."""
        p.need(tuple(p.identity(os.fstat(portable_fd))) == self.active_id, "admission_identity_mismatch")
        self._observe(full=False)

    def verify_full(self) -> None:
        self._observe(full=True)

    def launcher_admission(self) -> Admission:
        """Provider for ``bm_sandbox_launch.ProductionOperations``; re-verifies everything first."""
        self.verify_full()
        return Admission(profile_identity="%s:%d:%d:%s:%s" % (self.operation, *self.active_id,
                                                              self.device_uuid, self.head),
                         policy_sha256=PINNED_POLICY_SHA256, executable_sha256=PINNED_EXECUTABLE_SHA256)


def admit(helper: Any, operation: str, *, expected_device_uuid: str) -> DisposableAdmission:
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
                              expected_device_uuid)
    adm.verify_full()
    return adm
