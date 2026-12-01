# Sandbox launcher run card (`tools/bm_sandbox_launch.py`)

**Status: NOT ADMITTED FOR LIVE USE.** Offline-tested with fakes only. Kodi has never been
launched through it.

## What it does
Launches only `/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi -p` via
`/usr/bin/sandbox-exec -p <policy text>`; the policy bytes are read once, must match the pinned
SHA-256 in the module, and are the exact bytes handed to `sandbox-exec` (no path is re-read).
No `open`, no LaunchServices, no unsandboxed fallback, no in-app-restart substitute.

* **Admission authority** comes only from `Operations.admission()`. The caller supplies nothing.
  `ProductionOperations()` still returns none, so launch refuses (`ADMISSION_UNAVAILABLE`) unless an
  operator wires `ProductionOperations(admission_provider=...)` to an independent verifier. The
  provider shipped for this is `tools/bm_redlight_admission.DisposableAdmission.launcher_admission`
  (helper-evidence based; see the admission-bridge section of `ITEM8_NATIVE_REDLIGHT_PREPARATION.md`).
  The launcher itself remains PARTIAL and not independently accepted.
* A relaunch needs a `LaunchRecord` actually issued by this module in this process, the same
  profile identity and the same executable digest, and a conclusive stopped-process check.
* Observation: root PID, executable, argv and process start time are rechecked; the census
  (bounded to 64) must hold identical and fully `sandbox_check`ed for at least 2 s of real
  monotonic time within a 15 s deadline; the root must be present at the final look.
* Executable identity (SHA-256, dev, ino, size, mtime) is compared before spawn and after
  verification. This **detects** a swap; it does **not** prevent a swap between hashing and exec
  (macOS has no supported exec-by-descriptor).
* Any failure is `STOP` with a fixed code; nothing is killed or quit by this tool.

## Prerequisites (none are created by this module)
* The first native launch contains **no Red Light** and no fixture transfer.
* A **fresh Estuary disposable profile**, and an independently verified AF3
  preservation/restoration procedure (backup, identity checks, rename swap, restore + inventory
  equality) — see `docs/ITEM8_NATIVE_REDLIGHT_PREPARATION.md` section 5.
* An independent verifier behind `Operations.admission()` (does not exist yet; none is simulated).
* **No secret from the existing Test.app profile may be reused** (web-server credentials, device
  identity, account data).

## Not decided / not verified
* **TCP 9090 JSON-RPC is unauthenticated**, even if loopback-bound; its use is not approved here.
  The control policy for the dry run is a separate admission decision. No control code is added.
* Whether the signed GUI Kodi runs under `sandbox-exec` at all is **unverified**.
* `sandbox_check` status is an *observation* of kernel sandbox state. IPv4/IPv6/DNS enforcement
  (including the mach resolver path), actual listener binding, and local forwarding are
  **unverified** and reported as `NOT_ASSESSED`; neither proves the other.
* The SBPL profile cannot restrict wildcard binds to loopback.
