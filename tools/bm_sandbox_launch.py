"""Fail-closed sandbox launcher for the authorized portable Test.app (NOT ADMITTED FOR LIVE USE).

Launches ONLY ``/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi -p`` through
``/usr/bin/sandbox-exec -f <reviewed profile>``. There is no ``open``/LaunchServices path, no
unsandboxed fallback and no in-app-restart substitute: a relaunch is a separate, explicitly
admitted ``launch`` that must reuse the recorded profile identity.

Scope limits (see docs/SANDBOX_LAUNCHER_RUN_CARD.md):
* Observed sandbox status (``sandbox_check``) is reported separately from demonstrated
  IPv4/IPv6/DNS enforcement; the latter is always ``NOT_ASSESSED`` here.
* No control channel is created or approved here. TCP 9090 is unauthenticated.
* Admission authority comes ONLY from ``Operations.admission()``. No caller-supplied value can
  authorize a spawn. ``ProductionOperations.admission()`` returns None because no independent
  fresh-disposable-profile verifier exists yet, so production launch refuses (BLOCKED).

Every outcome is a fixed code; nothing from the process, profile or environment is echoed.
"""

from __future__ import annotations

import hashlib
import os
import stat
import time
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

TARGET_APP = "/Applications/Kodi Build Manager Test.app"
TARGET_EXE = TARGET_APP + "/Contents/MacOS/Kodi"
TARGET_ARGS = ("-p",)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
REVIEWED_PROFILE = str(Path(__file__).resolve().with_name("bm_item8_no_network.sb"))
# Pinned independently of any caller. Changing the reviewed policy requires changing this on purpose.
PINNED_POLICY_SHA256 = "082697dc8002dee30cc12cc0491ffee70caa6181ae52a6d1e88dc344874458bf"
MAX_POLICY_BYTES = 64 * 1024
MAX_EXE_BYTES = 1 << 30
MAX_CENSUS = 64
VERIFY_DEADLINE_SECONDS = 15.0      # total bounded startup observation
VERIFY_INTERVAL_SECONDS = 0.25
MIN_STABLE_SECONDS = 2.0            # identical, fully sandboxed census must persist this long

CODES = frozenset({
    "OK", "ADMISSION_UNAVAILABLE", "ADMISSION_MISMATCH", "POLICY_INVALID", "TARGET_INVALID",
    "PREFLIGHT_FAILED", "SPAWN_FAILED", "IDENTITY_MISMATCH", "SANDBOX_UNVERIFIED",
    "UNSANDBOXED_PROCESS", "PROCESS_LISTING_FAILED", "ROOT_MISSING", "CENSUS_TOO_LARGE",
    "RELAUNCH_NOT_ADMITTED", "RELAUNCH_PROFILE_MISMATCH", "VERIFY_TIMEOUT", "EXEC_PENDING",
})


@dataclass(frozen=True)
class Admission:
    """What an independent verifier asserts about the CURRENT disposable profile."""
    profile_identity: str
    policy_sha256: str
    executable_sha256: str


@dataclass(frozen=True)
class FileId:
    sha256: str
    size: int
    dev: int
    ino: int
    mtime_ns: int


class LaunchRecord:
    """Issued only by ``launch``; relaunch accepts only instances this module created."""

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)


_ISSUED: List[LaunchRecord] = []


@dataclass(frozen=True)
class Result:
    status: str                      # "OK" or "STOP"
    code: str
    pid: Optional[int] = None
    record: Optional[LaunchRecord] = None
    # Observation of kernel sandbox state only. Enforcement (IPv4/IPv6/DNS) is a separate test.
    network_enforcement_demonstrated: str = "NOT_ASSESSED"


def _stop(code: str, pid: Optional[int] = None, record: Optional[LaunchRecord] = None) -> Result:
    assert code in CODES
    return Result("STOP", code, pid, record)


class Operations:
    """Side effects and admission authority, isolated so tests never touch Kodi."""

    def admission(self, prior: Optional[LaunchRecord] = None) -> Optional[Admission]:
        raise NotImplementedError

    def read_policy(self) -> Optional[bytes]:
        raise NotImplementedError

    def file_id(self, path: str) -> Optional[FileId]:
        raise NotImplementedError

    def preflight_stopped(self) -> None:           # raises if running or inconclusive
        raise NotImplementedError

    def spawn(self, argv: Sequence[str]) -> int:
        raise NotImplementedError

    def executable(self, pid: int) -> Optional[str]:
        raise NotImplementedError

    def argv(self, pid: int) -> Optional[Tuple[str, ...]]:
        raise NotImplementedError

    def start_time(self, pid: int) -> Optional[str]:
        raise NotImplementedError

    def sandboxed(self, pid: int) -> Optional[bool]:   # None = unverifiable
        raise NotImplementedError

    def census(self, root_pid: int) -> List[Tuple[int, str, str]]:
        """Root, its descendants and any other Kodi-family process: (pid, executable, start)."""
        raise NotImplementedError


def _read_regular(path: str, limit: int, want_bytes: bool) -> Any:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        h, chunks = hashlib.sha256(), []
        while chunk := os.read(fd, 1 << 20):
            h.update(chunk)
            if want_bytes:
                chunks.append(chunk)
        data = b"".join(chunks)
        if want_bytes:
            return data
        return FileId(h.hexdigest(), st.st_size, st.st_dev, st.st_ino, st.st_mtime_ns)
    except OSError:
        return None
    finally:
        os.close(fd)


def _observe(ops: Operations, pid: int, start: str) -> Result:
    """One full observation; root must be present, unchanged and sandboxed, census bounded."""
    try:
        if ops.start_time(pid) != start:
            return _stop("IDENTITY_MISMATCH", pid)
        if ops.executable(pid) != TARGET_EXE or ops.argv(pid) != (TARGET_EXE,) + TARGET_ARGS:
            return _stop("EXEC_PENDING", pid)            # exec not yet visible, or wrong program
        census = ops.census(pid)
        if len(census) > MAX_CENSUS:
            return _stop("CENSUS_TOO_LARGE", pid)
        if sum(1 for c in census if c[0] == pid) != 1:
            return _stop("ROOT_MISSING", pid)
        for cpid, exe, cstart in census:
            if (type(cpid) is not int or not isinstance(exe, str) or not exe or exe == "?"
                    or not isinstance(cstart, str) or not cstart):
                return _stop("PROCESS_LISTING_FAILED", pid)
            if cpid == pid and (exe != TARGET_EXE or cstart != start):
                return _stop("IDENTITY_MISMATCH", pid)
        for cpid, _, cstart in census:
            if ops.sandboxed(cpid) is not True:
                return _stop("SANDBOX_UNVERIFIED" if cpid == pid else "UNSANDBOXED_PROCESS", pid)
            if ops.start_time(cpid) != cstart:             # PID reused or vanished mid-check
                return _stop("IDENTITY_MISMATCH", pid)
        final = ops.census(pid)                            # root still present at the final look
        if sorted(final) != sorted(census):
            return _stop("PROCESS_LISTING_FAILED", pid)
        if ops.executable(pid) != TARGET_EXE or ops.start_time(pid) != start:
            return _stop("ROOT_MISSING", pid)
    except Exception:
        return _stop("PROCESS_LISTING_FAILED", pid)
    return Result("OK", "OK", pid, LaunchRecord(census=sorted(census)))


def verify_process_tree(ops: Operations, pid: int, start: str, *, clock: Callable[[], float] = time.monotonic,
                        sleep: Callable[[float], None] = time.sleep) -> Result:
    """Bounded monotonic window: the identical, fully sandboxed census must hold for MIN_STABLE_SECONDS.

    Only an unstable OBSERVATION (``PROCESS_LISTING_FAILED``: a listing that raised, a malformed or not yet
    readable census entry, or two looks that disagree) is reconsidered, and only inside the same deadline. Every
    such failure discards the stability window, so OK always needs a fresh, complete, uninterrupted window.
    Identity, sandbox, executable/argv, census-size and root-presence failures are never retried.
    """
    begin = clock()
    stable_since, last, pending, seen_ok, unstable = None, None, False, False, False
    for attempt in range(int(VERIFY_DEADLINE_SECONDS / VERIFY_INTERVAL_SECONDS) + 2):   # also bounds a frozen clock
        if attempt and clock() - begin >= VERIFY_DEADLINE_SECONDS:
            break                                    # never begin an observation once the deadline is reached
        result = _observe(ops, pid, start)
        now = clock()
        if result.status != "OK":
            if result.code == "PROCESS_LISTING_FAILED":
                last, stable_since, unstable = None, None, True          # recoverable instability; window restarts
            else:
                # The exec becomes visible shortly after spawn; only that state is retried, and only before the
                # first successful observation.
                if not (result.code == "EXEC_PENDING" and not seen_ok):
                    return _stop("IDENTITY_MISMATCH", pid) if result.code == "EXEC_PENDING" else result
                pending, stable_since, unstable = True, None, False
        else:
            if now - begin > VERIFY_DEADLINE_SECONDS:
                break                                # finished AFTER the absolute deadline: never OK (exactly at it may be)
            seen_ok, unstable = True, False
            if result.record.census != last:
                last, stable_since = result.record.census, now
            elif now - stable_since >= MIN_STABLE_SECONDS:
                return result
        if now - begin >= VERIFY_DEADLINE_SECONDS:
            break
        sleep(VERIFY_INTERVAL_SECONDS)
    return _stop("PROCESS_LISTING_FAILED" if unstable else ("IDENTITY_MISMATCH" if pending else "VERIFY_TIMEOUT"), pid)


def launch(ops: Operations, *, prior: Optional[LaunchRecord] = None,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Result:
    if prior is not None and not any(prior is r for r in _ISSUED):
        return _stop("RELAUNCH_NOT_ADMITTED")        # only a record this module issued; checked first
    try:
        adm = ops.admission(prior)
    except Exception:
        adm = None                                   # a failing verifier is a refusal, not a crash
    if not isinstance(adm, Admission):
        return _stop("ADMISSION_UNAVAILABLE")
    policy = ops.read_policy()
    if (not isinstance(policy, bytes) or len(policy) > MAX_POLICY_BYTES
            or hashlib.sha256(policy).hexdigest() != PINNED_POLICY_SHA256):
        return _stop("POLICY_INVALID")
    exe_before = ops.file_id(TARGET_EXE)
    if exe_before is None or ops.file_id(SANDBOX_EXEC) is None:
        return _stop("TARGET_INVALID")
    if adm.policy_sha256 != PINNED_POLICY_SHA256 or adm.executable_sha256 != exe_before.sha256:
        return _stop("ADMISSION_MISMATCH")
    if prior is not None:
        if prior.profile_identity != adm.profile_identity or prior.executable_sha256 != exe_before.sha256:
            return _stop("RELAUNCH_PROFILE_MISMATCH")
    try:
        ops.preflight_stopped()
    except Exception:
        return _stop("PREFLIGHT_FAILED")
    # The verified bytes themselves are the policy (-p): no path is re-read by sandbox-exec.
    argv = (SANDBOX_EXEC, "-p", policy.decode("utf-8"), TARGET_EXE) + TARGET_ARGS
    try:
        pid = ops.spawn(argv)
        start = ops.start_time(pid) if isinstance(pid, int) and pid > 0 else None
    except Exception:
        return _stop("SPAWN_FAILED")
    if not start:
        return _stop("SPAWN_FAILED")
    result = verify_process_tree(ops, pid, start, clock=clock, sleep=sleep)
    if result.status == "OK" and ops.file_id(TARGET_EXE) != exe_before:
        result = _stop("IDENTITY_MISMATCH", pid)           # detected after the fact; races not prevented
    record = LaunchRecord(pid=pid, start=start, executable=TARGET_EXE, executable_sha256=exe_before.sha256,
                          policy_sha256=PINNED_POLICY_SHA256, profile_identity=adm.profile_identity,
                          processes=(result.record.census if result.status == "OK" else []),
                          sandbox_status_observed=result.status == "OK")
    if result.status != "OK":
        return Result("STOP", result.code, pid, record)
    _ISSUED.append(record)
    return Result("OK", "OK", pid, record)


# ----------------------------------------------------------------------------- production
class ProductionOperations(Operations):  # NOT exercised against Kodi; admission deliberately absent
    def __init__(self, operation: str, device_uuid: str, build_id: Optional[str] = None,
                 overlay_id: Optional[str] = None) -> None:
        # Identifiers select WHICH helper operation to verify; they carry no authority.
        self._operation, self._uuid, self._build, self._overlay = operation, device_uuid, build_id, overlay_id
        from tools import bm_test_app as app
        self._app = app
        self._services = app.Services.production()
        self._lister = self._services.process_lister

    def admission(self, prior: Optional[LaunchRecord] = None) -> Optional[Admission]:
        # Always the trusted verifier against the actual authorized profile; no callback, no override.
        from tools import bm_redlight_admission as bridge
        if prior is not None and not any(prior is r for r in _ISSUED):
            return None
        return bridge.launch_admission(
            bridge.production_isolation(), self._operation, self._uuid,
            prior_identity=None if prior is None else prior.profile_identity,
            build_id=self._build, overlay_id=self._overlay)

    def read_policy(self) -> Optional[bytes]:
        return _read_regular(REVIEWED_PROFILE, MAX_POLICY_BYTES, True)

    def file_id(self, path: str) -> Optional[FileId]:
        return _read_regular(path, MAX_EXE_BYTES, False)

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

    def start_time(self, pid: int) -> Optional[str]:
        try:
            out = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=10, shell=False).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
        return out or None

    def sandboxed(self, pid: int) -> Optional[bool]:
        import ctypes
        try:
            fn = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            return fn(pid, b"network-outbound", 0) == 1
        except (OSError, AttributeError):
            return None

    def descendants(self, root_pid: int) -> Dict[int, str]:
        text = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True,
                              timeout=10, shell=False, check=True).stdout
        kids: Dict[int, List[int]] = {}
        for line in text.splitlines():
            a, b = line.split()
            kids.setdefault(int(b), []).append(int(a))
        found, stack = {}, [root_pid]
        while stack and len(found) <= MAX_CENSUS:
            for child in kids.get(stack.pop(), []):
                found[child] = self.executable(child) or "?"
                stack.append(child)
        return found

    def census(self, root_pid: int) -> List[Tuple[int, str, str]]:
        listed = self._lister.list_all()
        view = self._app.classify_processes(listed, self._services.target, "Kodi")
        found = {p.pid: p.exe for group in (view.test_app, view.auxiliary, view.inside_bundle_other, view.foreign)
                 for p in group}
        found.update(self.descendants(root_pid))
        root = self.executable(root_pid)
        if root:
            found[root_pid] = root
        return sorted((pid, exe, self.start_time(pid) or "") for pid, exe in found.items())
