"""Minimal bootstrap of the genuinely fresh disposable Test.app profile for D-034 (NOT an admission).

After the accepted isolation helper has ``preserve``d the original and the active path is vacant,
this creates ``portable_data`` from constants only (never a copy of any profile):

    userdata/guisettings.xml                    new services.deviceuuid, Estuary, discovery/remote services off
    userdata/addon_data/script.build.manager/build-library/registry.json   the empty registry staging expects

Nothing else exists: no add-ons, accounts, credentials, private overlays or databases. The Build Manager
candidate is installed later by the separately reviewed supported mechanism.

Authority and evidence
* Preconditions are re-derived from the isolation journal and live observation, like the admission bridge:
  valid ``preserved`` journal, original verified byte-for-byte (strict guards, completed publication only),
  conclusive stopped-process evidence, vacant active path.
* An evidence record is written to ``.bm-fresh-profile-<op>/`` BEFORE any creation (intent) and after (result).
  It documents creation for reviewers and is NOT read by admission and NOT an admission marker.

Failure and recovery (fail closed; nothing is deleted or repaired)
* Any existing evidence directory or active path refuses a (re)run: ambiguous state needs a person.
* Partial tree present: run the accepted ``quarantine`` (retains it as evidence) and then ``restore``.
* Active path still vacant (failure before the first mkdir): restore cannot run with no disposable profile;
  create an empty ``portable_data`` directory by hand, then ``quarantine`` and ``restore``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
import uuid
from typing import Any, Callable
from xml.sax.saxutils import escape

from tools import bm_profile_isolation as p
from tools import bm_redlight_admission as bridge

EMPTY_REGISTRY = b'{"schema_version":1,"entries":{}}'
BM_ID = "script.build.manager"
# Network discovery and remote-control surfaces disabled (TCP 9090 follows services.esenabled).
DISABLED = ("services.zeroconf", "services.webserver", "services.esenabled", "services.esallinterfaces",
            "services.upnp", "services.upnpserver", "services.upnpannounce", "services.airplay")


def guisettings(device_uuid: str) -> bytes:
    rows = ['    <setting id="services.deviceuuid">%s</setting>' % escape(device_uuid),
            '    <setting id="lookandfeel.skin">skin.estuary</setting>']
    rows += ['    <setting id="%s">false</setting>' % name for name in DISABLED]
    return ('<settings version="2">\n' + "\n".join(rows) + "\n</settings>\n").encode()


def evidence_name(operation: str) -> str:
    return ".bm-fresh-profile-" + operation


def _create_file(dirfd: int, name: str, data: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dirfd)
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            p.need(n > 0, "bootstrap_write_failed")
            view = view[n:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.fsync(dirfd)


def _evidence_write(directory: int, name: str, record: dict) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        os.write(fd, p.encoded(record))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.fsync(directory)


def bootstrap(operation: str) -> dict:
    """Production entry: always the one authorized Test.app profile; no override surface."""
    return _bootstrap(bridge.production_isolation(), operation)


def _bootstrap(helper: Any, operation: str, *, uuid_factory: Callable[[], Any] = uuid.uuid4,
               fault: Callable[[str], None] = lambda point: None) -> dict:
    p.need(isinstance(helper, p.Isolation), "bootstrap_target_invalid")
    paths = helper.paths(operation)
    active, original = paths["active"], paths["original"]
    helper.safety()                                           # conclusive stopped-process check
    with p.directory(helper.parent) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        names = os.listdir(fd)
        p.need([n for n in names if n.startswith(".bm-profile-isolation-")] == [paths["record"]],
               "bootstrap_operation_invalid")
        p.need(evidence_name(operation) not in names and p.exists(fd, active) is None,
               "bootstrap_state_ambiguous")                   # vacant active, no prior attempt
        journal = os.open(paths["record"], p.DIR, dir_fd=fd)
        try:
            rec, _ = helper.load(journal, operation, fd)
        finally:
            os.close(journal)
        p.need(rec["phase"] == "preserved" and "quarantine" not in rec and rec["fresh"] is None,
               "bootstrap_phase_invalid")
        p.verify(fd, original, rec["original"], helper.native)               # original intact
        helper.bind_publication(helper.clear_transactions(fd, original, original=True), rec["original"])
        old_uuid = bridge._tree_uuid(fd, original)
        new_uuid = str(uuid_factory())
        p.need(str(uuid.UUID(new_uuid)) == new_uuid and new_uuid != old_uuid, "bootstrap_uuid_invalid")
        files = {"userdata/guisettings.xml": guisettings(new_uuid),
                 "userdata/addon_data/%s/build-library/registry.json" % BM_ID: EMPTY_REGISTRY}
        head = p.digest(p.encoded(rec))
        os.mkdir(evidence_name(operation), 0o700, dir_fd=fd)
        os.fsync(fd)
        evidence = os.open(evidence_name(operation), p.DIR, dir_fd=fd)
        try:
            base = {"version": 1, "operation": operation, "journal_head": head, "device_uuid": new_uuid,
                    "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
                    "note": "creation evidence only; not an admission and never read by admission"}
            _evidence_write(evidence, "intent.json", dict(base, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            fault("after_intent")
            helper.safety()
            os.mkdir(active, 0o755, dir_fd=fd)                # exclusive: refuses any collision
            os.fsync(fd)
            fault("after_mkdir_active")
            opened = [os.open(active, p.DIR, dir_fd=fd)]
            try:
                for part in ("userdata", "addon_data", BM_ID, "build-library"):
                    os.mkdir(part, 0o755, dir_fd=opened[-1])
                    os.fsync(opened[-1])
                    opened.append(os.open(part, p.DIR, dir_fd=opened[-1]))
                    fault("after_dir_" + part)
                _create_file(opened[1], "guisettings.xml", files["userdata/guisettings.xml"])
                fault("after_guisettings")
                _create_file(opened[-1], "registry.json", EMPTY_REGISTRY)
                fault("after_registry")
            finally:
                for d in opened:
                    os.close(d)
            created = p.snapshot(fd, active, helper.native)
            _evidence_write(evidence, "created.json", dict(
                base, tree_identity=p.identity(p.exists(fd, active)), nodes=len(created),
                time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        finally:
            os.close(evidence)
        return {"operation": operation, "device_uuid": new_uuid, "created": True, "admission": "NOT_GRANTED"}
