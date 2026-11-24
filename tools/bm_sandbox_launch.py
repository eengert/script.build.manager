"""Fail-closed sandbox launcher for the authorized portable Test.app (NOT ADMITTED FOR LIVE USE).

Launches ONLY ``/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi -p`` through
``/usr/bin/sandbox-exec -f <reviewed profile>``. There is no ``open``/LaunchServices path, no
unsandboxed fallback and no in-app-restart substitute: a relaunch is a separate, explicitly
admitted ``launch`` that must reuse the recorded profile identity.

Scope limits (see docs/SANDBOX_LAUNCHER_RUN_CARD.md):
* Observed sandbox status (``sandbox_check``) is reported separately from demonstrated
  IPv4/IPv6/DNS enforcement; the latter is always ``NOT_ASSESSED`` here.
* No control channel is created or approved here. TCP 9090 is unauthenticated.
* Fresh-disposable-profile admission is an input produced by a separate verification; this
  module only validates its shape and never creates one.

Every outcome is a fixed code; nothing from the process, profile or environment is echoed.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

TARGET_APP = "/Applications/Kodi Build Manager Test.app"
TARGET_EXE = TARGET_APP + "/Contents/MacOS/Kodi"
TARGET_ARGS = ("-p",)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
REVIEWED_PROFILE = str(Path(__file__).resolve().with_name("bm_item8_no_network.sb"))
ADMISSION_KIND = "bm-fresh-disposable-profile-admission-v1"
RELAUNCH_KIND = "bm-sandbox-relaunch-admission-v1"
MAX_PROFILE_BYTES = 64 * 1024
VERIFY_ATTEMPTS = 20

CODES = frozenset({
    "OK", "ADMISSION_MISSING", "ADMISSION_INVALID", "PROFILE_INVALID", "PROFILE_MISMATCH",
    "TARGET_INVALID", "PREFLIGHT_FAILED", "SPAWN_FAILED", "IDENTITY_MISMATCH",
    "SANDBOX_UNVERIFIED", "UNSANDBOXED_PROCESS", "PROCESS_LISTING_FAILED",
    "RELAUNCH_NOT_ADMITTED", "RELAUNCH_PROFILE_MISMATCH", "PRIOR_STILL_RUNNING", "RECORD_INVALID",
})


@dataclass(frozen=True)
class Result:
    status: str                      # "OK" or "STOP"
    code: str
    pid: Optional[int] = None
    record: Optional[Dict[str, Any]] = None
    # Observation of kernel sandbox state only. Enforcement (IPv4/IPv6/DNS) is a separate test.
    network_enforcement_demonstrated: str = "NOT_ASSESSED"


def _stop(code: str, pid: Optional[int] = None, record: Optional[Dict[str, Any]] = None) -> Result:
    assert code in CODES
    return Result("STOP", code, pid, record)


# ----------------------------------------------------------------------------- operations
class Operations:
    """Side effects, isolated so tests never touch Kodi. Production: ``ProductionOperations``."""

    def file_identity(self, path: str) -> Optional[Tuple[str, int]]:
        raise NotImplementedError

    def preflight_stopped(self) -> None:           # raises if running or inconclusive
        raise NotImplementedError

    def spawn(self, argv: Sequence[str]) -> int:
        raise NotImplementedError

    def executable(self, pid: int) -> Optional[str]:
        raise NotImplementedError

    def argv(self, pid: int) -> Optional[Tuple[str, ...]]:
        raise NotImplementedError

    def sandboxed(self, pid: int) -> Optional[bool]:   # None = unverifiable
        raise NotImplementedError

    def kodi_processes(self, root_pid: int) -> List[Tuple[int, str]]:
        """Descendants of root_pid plus every other Kodi-family process: (pid, executable)."""
        raise NotImplementedError


def _regular_file_sha(path: str) -> Optional[Tuple[str, int]]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_PROFILE_BYTES * 4096:
            return None
        h = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            h.update(chunk)
        return h.hexdigest(), st.st_size
    except OSError:
        return None
    finally:
        os.close(fd)


# ----------------------------------------------------------------------------- admission
def _check_admission(adm: Any, kind: str, extra: Tuple[str, ...]) -> bool:
    keys = {"kind", "verified_independently", "profile_sha256", *extra}
    return (isinstance(adm, dict) and set(adm) == keys and adm["kind"] == kind
            and adm["verified_independently"] is True
            and isinstance(adm["profile_sha256"], str) and len(adm["profile_sha256"]) == 64
            and all(isinstance(adm[k], str) and adm[k] for k in extra))


# ----------------------------------------------------------------------------- verification
def verify_process_tree(ops: Operations, pid: int) -> Result:
    """Recheck PID identity and sandbox status of the process and every Kodi-family process."""
    try:
        if ops.executable(pid) != TARGET_EXE or ops.argv(pid) != (TARGET_EXE,) + TARGET_ARGS:
            return _stop("IDENTITY_MISMATCH", pid)
        if ops.sandboxed(pid) is not True:
            return _stop("SANDBOX_UNVERIFIED", pid)
        procs = ops.kodi_processes(pid)
    except Exception:
        return _stop("PROCESS_LISTING_FAILED", pid)
    seen = []
    for cpid, exe in procs:
        if not isinstance(cpid, int) or not isinstance(exe, str) or not exe or exe == '?':
            return _stop("PROCESS_LISTING_FAILED", pid)
        try:
            state = ops.sandboxed(cpid)
        except Exception:
            state = None
        if state is not True:
            return _stop("UNSANDBOXED_PROCESS", pid)
        seen.append({"pid": cpid, "executable": exe, "sandboxed": True})
    return Result("OK", "OK", pid, {"processes": seen})


# ----------------------------------------------------------------------------- launch
def launch(ops: Operations, admission: Any, *, profile: str = REVIEWED_PROFILE,
           prior_record: Optional[Dict[str, Any]] = None, relaunch_admission: Any = None) -> Result:
    if admission is None:
        return _stop("ADMISSION_MISSING")
    if not _check_admission(admission, ADMISSION_KIND, ()):
        return _stop("ADMISSION_INVALID")
    prof = ops.file_identity(profile)
    if not os.path.isabs(profile) or prof is None:
        return _stop("PROFILE_INVALID")
    profile_sha = prof[0]
    if admission["profile_sha256"] != profile_sha:
        return _stop("PROFILE_MISMATCH")
    if prior_record is not None or relaunch_admission is not None:
        if (not isinstance(prior_record, dict) or not isinstance(prior_record.get("launch_id"), str)
                or not _check_admission(relaunch_admission, RELAUNCH_KIND, ("prior_launch_id",))):
            return _stop("RELAUNCH_NOT_ADMITTED")
        if relaunch_admission["prior_launch_id"] != prior_record["launch_id"]:
            return _stop("RELAUNCH_NOT_ADMITTED")
        if (relaunch_admission["profile_sha256"] != profile_sha
                or prior_record.get("profile_sha256") != profile_sha):
            return _stop("RELAUNCH_PROFILE_MISMATCH")
    exe = ops.file_identity(TARGET_EXE)
    if exe is None or ops.file_identity(SANDBOX_EXEC) is None:
        return _stop("TARGET_INVALID")
    try:
        ops.preflight_stopped()
    except Exception:
        return _stop("PREFLIGHT_FAILED")
    argv = (SANDBOX_EXEC, "-f", profile, TARGET_EXE) + TARGET_ARGS
    try:
        pid = ops.spawn(argv)
    except Exception:
        return _stop("SPAWN_FAILED")
    if not isinstance(pid, int) or pid <= 0:
        return _stop("SPAWN_FAILED")
    result = _bounded_verify(ops, pid)
    record = {"launch_id": hashlib.sha256(("%d:%s:%s" % (pid, profile_sha, exe[0])).encode()).hexdigest()[:32],
              "pid": pid, "executable": TARGET_EXE, "executable_sha256": exe[0],
              "profile_sha256": profile_sha, "argv": list(TARGET_ARGS),
              "processes": (result.record or {}).get("processes", []),
              "sandbox_status_observed": result.status == "OK"}
    if result.status != "OK":
        return Result("STOP", result.code, pid, record)
    return Result("OK", "OK", pid, record)


def _bounded_verify(ops: Operations, pid: int, *, sleep: Callable[[float], None] = lambda s: None) -> Result:
    """sandbox-exec execs in place; allow a bounded number of rechecks until the exec is visible."""
    result = _stop("IDENTITY_MISMATCH", pid)
    for _ in range(VERIFY_ATTEMPTS):
        result = verify_process_tree(ops, pid)
        if result.status == "OK" or result.code not in ("IDENTITY_MISMATCH",):
            return result
        sleep(0.25)
    return result


# ----------------------------------------------------------------------------- production
class ProductionOperations(Operations):  # NOT exercised against Kodi in this task
    def __init__(self) -> None:
        from tools import bm_test_app as app
        self._app = app
        self._services = app.Services.production()
        self._lister = self._services.process_lister

    def file_identity(self, path: str) -> Optional[Tuple[str, int]]:
        return _regular_file_sha(path)

    def preflight_stopped(self) -> None:
        self._app.identify(self._services, require="not_running")

    def spawn(self, argv: Sequence[str]) -> int:
        # No shell, no LaunchServices; sandbox-exec execs the target in place (same pid).
        return subprocess.Popen(list(argv), shell=False, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid

    def executable(self, pid: int) -> Optional[str]:
        try:
            return self._lister.native.executable(pid) or None
        except Exception:
            return None

    def argv(self, pid: int) -> Optional[Tuple[str, ...]]:
        try:
            return self._lister.command_line(pid)
        except Exception:
            return None

    def sandboxed(self, pid: int) -> Optional[bool]:
        import ctypes
        try:
            fn = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            return fn(pid, b"network-outbound", 0) == 1
        except (OSError, AttributeError):
            return None

    def kodi_processes(self, root_pid: int) -> List[Tuple[int, str]]:
        listed = self._lister.list_all()
        view = self._app.classify_processes(listed, self._services.target, 'Kodi')
        out = {p.pid: p.exe for group in (view.test_app, view.auxiliary, view.inside_bundle_other, view.foreign)
               for p in group}
        out.update(self.descendants(root_pid))
        return sorted(out.items())

    def descendants(self, root_pid: int) -> Dict[int, str]:
        text = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True,
                              timeout=10, shell=False, check=True).stdout
        kids: Dict[int, List[int]] = {}
        for line in text.splitlines():
            a, b = line.split()
            kids.setdefault(int(b), []).append(int(a))
        found, stack = {}, [root_pid]
        while stack:
            for child in kids.get(stack.pop(), []):
                found[child] = self.executable(child) or "?"
                stack.append(child)
        return found
