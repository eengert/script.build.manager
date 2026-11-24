# Sandbox launcher run card (`tools/bm_sandbox_launch.py`)

**Status: NOT ADMITTED FOR LIVE USE.** Offline-tested with fakes only. Kodi has never been
launched through it.

## What it does
Launches only `/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi -p` via
`/usr/bin/sandbox-exec -f tools/bm_item8_no_network.sb`. No `open`, no LaunchServices, no
unsandboxed fallback, no in-app-restart substitute. A relaunch is a separate `launch` call that
needs its own independent relaunch admission, the recorded prior launch id, and the same profile
SHA-256. Any unverified or unsandboxed process yields `STOP` with a fixed code (the process, if
started, is left for the operator; the tool does not kill or quit anything).

## Prerequisites (none are created by this module)
* The first native launch contains **no Red Light** and no fixture transfer.
* A **fresh Estuary disposable profile**, and an independently verified AF3
  preservation/restoration procedure (backup, identity checks, rename swap, restore + inventory
  equality) — see `docs/ITEM8_NATIVE_REDLIGHT_PREPARATION.md` section 5.
* A separately produced `fresh-disposable-profile-admission` object; the module only checks its
  shape and that its `profile_sha256` equals the reviewed profile.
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
