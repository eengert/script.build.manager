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
inventory, bytes, identities, still attached at the authorized path) before ``created.json`` and again after it, before success.
``created.json`` is PROVISIONAL evidence (nothing reads it as success); a failed or OSError re-check records
``invalidated.json`` (best effort) and never returns success. Interrupted runs leave ``created.json`` that must be
independently re-verified before any use.
Evidence records are written completely, fsynced and read back; a short or failed write refuses.

Failure and recovery (fail closed; nothing is deleted or repaired)
* Any existing evidence directory or active path refuses a (re)run: ambiguous state needs a person.
* Partial tree present: run the accepted ``quarantine`` (retains it as evidence) and then ``restore``.
* Active path still vacant after a complete ``intent.json`` (failure before the first mkdir): run
  ``recover_vacant(operation, confirm="recover-vacant-active")``. It re-validates everything, creates ONLY an
  empty ``portable_data`` placeholder and records ``recovery.json`` (never a completed bootstrap or an admission).
  A torn ``intent.json`` (a proper prefix of the record this operation would have written, or empty) is accepted
  as untrusted evidence and kept unchanged; anything contradictory, extra or unrecognizable is refused (manual).
  Then run the accepted ``quarantine`` and ``restore``. A missing or corrupt ``intent.json`` is refused.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import time
import uuid
from typing import Any, Callable
from xml.sax.saxutils import escape
import xml.etree.ElementTree as ET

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


def verify_services_off(operation: str, device_uuid: str, *, helper=None) -> dict:
    """Read-only, fail-closed STOP gate to run IMMEDIATELY before the first launch.

    Reads the actual authorized disposable profile's ``userdata/guisettings.xml`` through no-follow
    descriptors and requires EXACTLY the accepted bootstrap baseline: the given device UUID, Estuary and
    every DISABLED service (webserver, EventServer/TCP 9090, WS-Discovery, zeroconf, UPnP, AirPlay)
    equal to ``false``. A missing, malformed, duplicated, unexpected or enabled setting refuses. It
    never changes a setting and is not an admission.
    """
    helper = helper or bridge.production_isolation()
    paths = helper.paths(operation)
    p.need(isinstance(device_uuid, str) and device_uuid, "services_check_input")
    with p.directory(helper.parent) as parent:
        root = os.open(paths["active"], p.DIR, dir_fd=parent)
        try:
            user = os.open("userdata", p.DIR, dir_fd=root)
            try:
                fd = os.open("guisettings.xml", p.FILE, dir_fd=user)
            except OSError:
                raise p.Refusal("services_baseline_missing") from None
            finally:
                os.close(user)
        finally:
            os.close(root)
        try:
            data = os.read(fd, 1024 * 1024 + 1)
        finally:
            os.close(fd)
    p.need(len(data) <= 1024 * 1024, "services_baseline_malformed")
    try:
        tree = ET.fromstring(data)
    except ET.ParseError:
        raise p.Refusal("services_baseline_malformed") from None
    p.need(tree.tag == "settings" and all(c.tag == "setting" for c in tree), "services_baseline_malformed")
    seen = {}
    for child in tree:
        key = child.get("id")
        p.need(key and key not in seen and len(child) == 0, "services_baseline_malformed")
        seen[key] = child.text or ""
    expected = {"services.deviceuuid": device_uuid, "lookandfeel.skin": "skin.estuary"}
    expected.update({name: "false" for name in DISABLED})
    p.need(set(seen) == set(expected), "services_baseline_unexpected")
    p.need(all(seen[name] == "false" for name in DISABLED), "services_enabled")
    p.need(seen == expected, "services_baseline_mismatch")
    p.need(data == guisettings(device_uuid), "services_baseline_mismatch")   # exact generated bytes (pristine, pre-first-launch)
    return {"operation": operation, "services_off": True, "checked": sorted(DISABLED)}


def evidence_name(operation: str) -> str:
    return ".bm-fresh-profile-" + operation


_mkdir = os.mkdir          # seam: fabricated tests substitute directories in the mkdir/open window
_write = os.write          # seam: fabricated tests inject short and failing writes
CONFIRM = "recover-vacant-active"
NOTE = "creation evidence only; not an admission and never read by admission"
CREATED_NOTE = ("PROVISIONAL: written before the final attachment check; not proof of success. Valid only if "
                "no invalidated.json exists and the tree is independently re-verified; " + NOTE)
_TAIL = b'0000-00-00T00:00:00Z","version":1}'


def _uuid_prefix(part: bytes) -> bool:
    """Position by position canonical lowercase UUID syntax: hyphens only at 8, 13, 18 and 23."""
    return len(part) <= 36 and all((c == 45) if i in (8, 13, 18, 23) else c in b"0123456789abcdef"
                                   for i, c in enumerate(part))


def _torn_prefix(raw: bytes, operation: str, head: str) -> bool:
    """True only if raw is a PROPER prefix of the intent record this operation would have written.

    The bytes confer no authority (the UUID in them is never used); this only recognizes an interrupted write.
    """
    lead = b'{"device_uuid":"'
    if len(raw) <= len(lead) + 36:
        return lead.startswith(raw[:len(lead)]) and _uuid_prefix(raw[len(lead):])
    try:
        text = raw[len(lead):len(lead) + 36].decode("ascii")
        p.need(str(uuid.UUID(text)) == text, "x")
    except (UnicodeDecodeError, ValueError, p.Refusal):
        return False
    common = p.encoded({"device_uuid": text, "files": evidence_digests(text), "journal_head": head,
                        "note": NOTE, "operation": operation})[:-1] + b',"time":"'
    if len(raw) <= len(common):
        return common.startswith(raw)
    tail = raw[len(common):]
    if not raw.startswith(common) or len(tail) >= len(_TAIL):
        return False
    return all((c in b"0123456789") if t == 48 else c == t for c, t in zip(tail, _TAIL))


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


def _plain_attrs(attrs: list) -> bool:
    """No ACL; the only xattr tolerated is the OS-managed provenance marker macOS adds to new nodes."""
    return attrs[1] == "absent" and all(row[0] == p.digest(b"com.apple.provenance") for row in attrs[0])


def _make_dir(parent: int, name: str, native: Any, mode: int = 0o755) -> tuple:
    """Create exclusively, hold the new directory, and require it to look exactly like a fresh one.

    macOS has no atomic create-and-open for directories, so the first identity of a new directory is taken
    from a name we just created and cannot be proven to be ours. What is verified instead: the parent gained
    exactly this one entry and lost none (detects rename-aside), and the opened directory is empty, same device,
    owned by us, not group/other writable, no flags/ACL/user xattrs, born inside this call's time window (detects a
    pre-existing substitute). A hostile same-user process that removes ours and recreates an indistinguishable
    empty directory inside that window cannot be detected; the final inventory/attachment checks still prove the
    tree at the path is exactly the expected one, and admission re-verifies it independently.
    """
    before = set(os.listdir(parent))
    t0 = time.time()
    _mkdir(name, mode, dir_fd=parent)
    fd = os.open(name, p.DIR, dir_fd=parent)
    try:
        st = os.fstat(fd)
        named = p.exists(parent, name)
        now = time.time()
        p.need(named is not None and p.identity(named) == p.identity(st) and os.listdir(fd) == [] and
               st.st_dev == os.fstat(parent).st_dev and st.st_uid == os.getuid() and st.st_flags == 0 and
               stat.S_IMODE(st.st_mode) & 0o022 == 0 and t0 - 0.05 <= st.st_birthtime <= now + 0.05 and
               _plain_attrs(native.attrs(fd)) and
               set(os.listdir(parent)) == before | {name} and name not in before, "bootstrap_substituted")
        os.fsync(parent)
    except BaseException:
        os.close(fd)
        raise
    return fd, p.identity(st)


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
    p.verify(fd, paths["original"], rec["original"], helper.native, renamed=True)  # original intact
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
                    "note": NOTE}
            _evidence_write(evidence, "intent.json", dict(base, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            fault("after_intent")
            helper.safety()
            chain: list = []
            idents: dict = {}
            root, idents[""] = _make_dir(fd, active, helper.native)  # exclusive; held from creation
            held.append(root)
            chain.append((fd, active, idents[""], ""))
            fault("after_mkdir_active")
            rel = ""
            for part in ("userdata", "addon_data", BM_ID, "build-library"):
                _attached(chain)
                child, ident = _make_dir(held[-1], part, helper.native)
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
            fault("before_created")
            result = dict(base, note=CREATED_NOTE, provisional=True, tree_identity=idents[""], nodes=len(created),
                          time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            _evidence_write(evidence, "created.json", result)
            fault("after_created")
            try:                                               # success only if still attached and exact NOW
                _attached(chain)
                _verify_tree(fd, active, tree, idents)
            except (p.Refusal, OSError) as exc:
                try:                                           # keep both records; never overwrite or delete
                    _evidence_write(evidence, "invalidated.json", {
                        "version": 1, "operation": operation, "reason": "tree not attached/exact after created.json",
                        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "note": "created.json for this operation is NOT valid; not an admission"})
                except (p.Refusal, OSError):
                    pass                                       # invalidation unwritten: still no success
                if isinstance(exc, p.Refusal):
                    raise
                raise p.Refusal("bootstrap_verification_failed") from None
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
                ist = os.fstat(ifd)
                p.need(stat.S_ISREG(ist.st_mode) and ist.st_nlink == 1 and ist.st_uid == os.getuid() and
                       ist.st_size <= 4096, "recovery_intent_invalid")
                raw = os.read(ifd, 4097)
            finally:
                os.close(ifd)
            head = p.digest(p.encoded(rec))
            try:
                intent = json.loads(raw)
            except ValueError:
                intent = None
            if intent is None:                                 # not JSON: only a recognizable interrupted write
                p.need(_torn_prefix(raw, operation, head), "recovery_intent_invalid")
                state = "torn"
            else:                                              # well-formed: must be exactly this operation's intent
                try:
                    new_uuid = intent["device_uuid"]
                    base = {k: v for k, v in intent.items() if k != "time"}
                    p.need(raw == p.encoded(intent) and str(uuid.UUID(new_uuid)) == new_uuid and
                           type(intent["version"]) is int and intent["version"] == 1 and
                           intent["operation"] == operation and intent["journal_head"] == head and
                           intent["files"] == evidence_digests(new_uuid) and isinstance(intent["time"], str) and
                           set(base) == {"version", "operation", "journal_head", "device_uuid", "files", "note"} and
                           intent["note"] == NOTE, "recovery_intent_invalid")
                except (KeyError, TypeError, AttributeError, ValueError):
                    raise p.Refusal("recovery_intent_invalid") from None
                state = "valid"
            fault("before_placeholder")
            helper.safety()
            root, ident = _make_dir(fd, active, helper.native)  # ONLY an empty placeholder, exclusive
            os.close(root)
            fault("after_placeholder")
            _evidence_write(evidence, "recovery.json", {
                "version": 1, "operation": operation, "journal_head": head, "intent_state": state,
                "intent_bytes": len(raw), "intent_sha256": hashlib.sha256(raw).hexdigest(), "placeholder_identity": ident,
                "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "note": "empty placeholder only; not a completed bootstrap and not an admission"})
        finally:
            os.close(evidence)
        return {"operation": operation, "placeholder": True, "created": False, "admission": "NOT_GRANTED"}
