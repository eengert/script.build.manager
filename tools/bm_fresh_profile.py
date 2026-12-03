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

Attachment: the root and every child directory are held as no-follow descriptors from the moment they are
created; each is re-checked against its name before any further write and the whole tree is re-verified (exact
inventory, bytes, identities, still attached at the authorized path) before ``created.json`` or success.
Evidence records are written completely, fsynced and read back; a short or failed write refuses.

Failure and recovery (fail closed; nothing is deleted or repaired)
* Any existing evidence directory or active path refuses a (re)run: ambiguous state needs a person.
* Partial tree present: run the accepted ``quarantine`` (retains it as evidence) and then ``restore``.
* Active path still vacant after a complete ``intent.json`` (failure before the first mkdir): run
  ``recover_vacant(operation, confirm="recover-vacant-active")``. It re-validates everything, creates ONLY an
  empty ``portable_data`` placeholder and records ``recovery.json`` (never a completed bootstrap or an admission).
  Then run the accepted ``quarantine`` and ``restore``. A missing or corrupt ``intent.json`` is refused.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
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
            "services.upnp", "services.upnpserver", "services.upnpannounce", "services.airplay",
            "services.wsdiscovery")


def guisettings(device_uuid: str) -> bytes:
    rows = ['    <setting id="services.deviceuuid">%s</setting>' % escape(device_uuid),
            '    <setting id="lookandfeel.skin">skin.estuary</setting>']
    rows += ['    <setting id="%s">false</setting>' % name for name in DISABLED]
    return ('<settings version="2">\n' + "\n".join(rows) + "\n</settings>\n").encode()


def evidence_name(operation: str) -> str:
    return ".bm-fresh-profile-" + operation


_write = os.write          # seam: fabricated tests inject short and failing writes
CONFIRM = "recover-vacant-active"


def _write_all(fd: int, data: bytes) -> None:
    """Complete, durable, verified write; any short/zero/failed write refuses."""
    try:
        view = memoryview(data)
        while view:
            n = _write(fd, view)
            p.need(isinstance(n, int) and n > 0, "bootstrap_write_failed")
            view = view[n:]
        os.fsync(fd)
        p.need(os.fstat(fd).st_size == len(data) and os.pread(fd, len(data) + 1, 0) == data,
               "bootstrap_write_incomplete")
    except OSError:
        raise p.Refusal("bootstrap_write_failed") from None


def _create_file(dirfd: int, name: str, data: bytes, mode: int = 0o644) -> list:
    fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=dirfd)
    try:
        ident = p.identity(os.fstat(fd))
        _write_all(fd, data)
    finally:
        os.close(fd)
    os.fsync(dirfd)
    return ident


def _evidence_write(directory: int, name: str, record: dict) -> None:
    _create_file(directory, name, p.encoded(record), 0o600)


def _make_dir(parent: int, name: str, mode: int = 0o755) -> tuple:
    """Create exclusively, hold the exact new directory, require it empty and still attached."""
    os.mkdir(name, mode, dir_fd=parent)
    fd = os.open(name, p.DIR, dir_fd=parent)
    try:
        ident = p.identity(os.fstat(fd))
        named = p.exists(parent, name)
        p.need(named is not None and p.identity(named) == ident and os.listdir(fd) == [], "bootstrap_substituted")
        os.fsync(parent)
    except BaseException:
        os.close(fd)
        raise
    return fd, ident


def _attached(chain: list) -> None:
    for parent, name, ident, _ in chain:
        st = p.exists(parent, name)
        p.need(st is not None and stat.S_ISDIR(st.st_mode) and p.identity(st) == ident, "bootstrap_substituted")


def _verify_tree(parent: int, active: str, tree: dict, idents: dict) -> None:
    """Exact inventory, bytes and identities, reached again from the authorized path."""
    def walk(fd, node, rel):
        p.need(sorted(os.listdir(fd)) == sorted(node), "bootstrap_inventory_mismatch")
        for name, want in node.items():
            path = rel + "/" + name
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            p.need(p.identity(st) == idents[path], "bootstrap_substituted")
            if isinstance(want, dict):
                child = os.open(name, p.DIR, dir_fd=fd)
                try:
                    p.need(p.identity(os.fstat(child)) == idents[path], "bootstrap_substituted")
                    walk(child, want, path)
                finally:
                    os.close(child)
            else:
                f = os.open(name, p.FILE, dir_fd=fd)
                try:
                    p.need(stat.S_ISREG(st.st_mode) and p.identity(os.fstat(f)) == idents[path] and
                           os.read(f, len(want) + 1) == want, "bootstrap_inventory_mismatch")
                finally:
                    os.close(f)
    root = os.open(active, p.DIR, dir_fd=parent)
    try:
        p.need(p.identity(os.fstat(root)) == idents[""], "bootstrap_substituted")
        walk(root, tree, "")
    finally:
        os.close(root)


def evidence_digests(device_uuid: str) -> dict:
    return {"userdata/guisettings.xml": hashlib.sha256(guisettings(device_uuid)).hexdigest(),
            "userdata/addon_data/%s/build-library/registry.json" % BM_ID: hashlib.sha256(EMPTY_REGISTRY).hexdigest()}


def bootstrap(operation: str) -> dict:
    """Production entry: always the one authorized Test.app profile; no override surface."""
    return _bootstrap(bridge.production_isolation(), operation)


def recover_vacant(operation: str, *, confirm: str) -> dict:
    """Narrow, explicitly confirmed recovery of one state only; no override surface."""
    return _recover_vacant(bridge.production_isolation(), operation, confirm=confirm)


def _preconditions(helper: Any, operation: str, fd: int, paths: dict) -> dict:
    names = os.listdir(fd)
    p.need([n for n in names if n.startswith(".bm-profile-isolation-")] == [paths["record"]],
           "bootstrap_operation_invalid")
    journal = os.open(paths["record"], p.DIR, dir_fd=fd)
    try:
        rec, _ = helper.load(journal, operation, fd)
    finally:
        os.close(journal)
    p.need(rec["phase"] == "preserved" and "quarantine" not in rec and rec["fresh"] is None,
           "bootstrap_phase_invalid")
    p.verify(fd, paths["original"], rec["original"], helper.native)                  # original intact
    helper.bind_publication(helper.clear_transactions(fd, paths["original"], original=True), rec["original"])
    return rec


def _bootstrap(helper: Any, operation: str, *, uuid_factory: Callable[[], Any] = uuid.uuid4,
               fault: Callable[[str], None] = lambda point: None) -> dict:
    p.need(isinstance(helper, p.Isolation), "bootstrap_target_invalid")
    paths = helper.paths(operation)
    active = paths["active"]
    helper.safety()                                           # conclusive stopped-process check
    with p.directory(helper.parent) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        names = os.listdir(fd)
        p.need(evidence_name(operation) not in names and p.exists(fd, active) is None,
               "bootstrap_state_ambiguous")                   # vacant active, no prior attempt
        rec = _preconditions(helper, operation, fd, paths)
        old_uuid = bridge._tree_uuid(fd, paths["original"])
        new_uuid = str(uuid_factory())
        p.need(str(uuid.UUID(new_uuid)) == new_uuid and new_uuid != old_uuid, "bootstrap_uuid_invalid")
        gui = guisettings(new_uuid)
        head = p.digest(p.encoded(rec))
        os.mkdir(evidence_name(operation), 0o700, dir_fd=fd)
        os.fsync(fd)
        evidence = os.open(evidence_name(operation), p.DIR, dir_fd=fd)
        held: list = []
        try:
            base = {"version": 1, "operation": operation, "journal_head": head, "device_uuid": new_uuid,
                    "files": evidence_digests(new_uuid),
                    "note": "creation evidence only; not an admission and never read by admission"}
            _evidence_write(evidence, "intent.json", dict(base, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            fault("after_intent")
            helper.safety()
            chain: list = []
            idents: dict = {}
            root, idents[""] = _make_dir(fd, active)           # exclusive; held from creation
            held.append(root)
            chain.append((fd, active, idents[""], ""))
            fault("after_mkdir_active")
            rel = ""
            for part in ("userdata", "addon_data", BM_ID, "build-library"):
                _attached(chain)
                child, ident = _make_dir(held[-1], part)
                rel += "/" + part
                idents[rel] = ident
                chain.append((held[-1], part, ident, rel))
                held.append(child)
                fault("after_dir_" + part)
            _attached(chain)
            idents["/userdata/guisettings.xml"] = _create_file(held[1], "guisettings.xml", gui)
            fault("after_guisettings")
            _attached(chain)
            idents["/userdata/addon_data/%s/build-library/registry.json" % BM_ID] = \
                _create_file(held[-1], "registry.json", EMPTY_REGISTRY)
            fault("after_registry")
            tree = {"userdata": {"guisettings.xml": gui, "addon_data": {BM_ID: {"build-library": {
                "registry.json": EMPTY_REGISTRY}}}}}
            _attached(chain)
            _verify_tree(fd, active, tree, idents)
            created = p.snapshot(fd, active, helper.native)
            p.need(len(created) == 7, "bootstrap_inventory_mismatch")
            _verify_tree(fd, active, tree, idents)             # unchanged through the snapshot
            _evidence_write(evidence, "created.json", dict(
                base, tree_identity=idents[""], nodes=len(created),
                time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        finally:
            for d in held:
                os.close(d)
            os.close(evidence)
        return {"operation": operation, "device_uuid": new_uuid, "created": True, "admission": "NOT_GRANTED"}


def _recover_vacant(helper: Any, operation: str, *, confirm: str,
                    fault: Callable[[str], None] = lambda point: None) -> dict:
    p.need(confirm == CONFIRM, "explicit_gate_required")
    p.need(isinstance(helper, p.Isolation), "bootstrap_target_invalid")
    paths = helper.paths(operation)
    active = paths["active"]
    helper.safety()
    with p.directory(helper.parent) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        p.need(p.exists(fd, active) is None, "recovery_state_ambiguous")            # exactly the vacant state
        rec = _preconditions(helper, operation, fd, paths)
        st = p.exists(fd, evidence_name(operation))
        p.need(st is not None and stat.S_ISDIR(st.st_mode), "recovery_intent_missing")
        evidence = os.open(evidence_name(operation), p.DIR, dir_fd=fd)
        try:
            p.need(os.listdir(evidence) == ["intent.json"], "recovery_state_ambiguous")  # no created/recovery record
            ifd = os.open("intent.json", p.FILE, dir_fd=evidence)
            try:
                raw = os.read(ifd, 1 << 20)
            finally:
                os.close(ifd)
            try:
                intent = json.loads(raw)
                new_uuid = intent["device_uuid"]
                base = {k: v for k, v in intent.items() if k != "time"}
                p.need(str(uuid.UUID(new_uuid)) == new_uuid and intent["version"] == 1 and
                       intent["operation"] == operation and
                       intent["journal_head"] == p.digest(p.encoded(rec)) and
                       intent["files"] == evidence_digests(new_uuid) and
                       isinstance(intent["time"], str) and
                       set(base) == {"version", "operation", "journal_head", "device_uuid", "files", "note"},
                       "recovery_intent_invalid")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise p.Refusal("recovery_intent_invalid") from None
            fault("before_placeholder")
            helper.safety()
            root, ident = _make_dir(fd, active)               # ONLY an empty placeholder, exclusive
            os.close(root)
            fault("after_placeholder")
            _evidence_write(evidence, "recovery.json", {
                "version": 1, "operation": operation, "journal_head": intent["journal_head"],
                "intent_sha256": hashlib.sha256(raw).hexdigest(), "placeholder_identity": ident,
                "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "note": "empty placeholder only; not a completed bootstrap and not an admission"})
        finally:
            os.close(evidence)
        return {"operation": operation, "placeholder": True, "created": False, "admission": "NOT_GRANTED"}
