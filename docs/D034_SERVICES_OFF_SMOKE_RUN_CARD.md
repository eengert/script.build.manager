# D-034 services-off native smoke run card

**Status: PROPOSED, NOT AUTHORIZED, NOT RUN.** Needs independent Codex review, then Eric's separate
authorization for each live step. Every GUI, launcher, enablement and exit step below is
**native-unverified**: nothing here has been observed in a real Kodi window.

Scope: the first native session of the reviewed Build Manager candidate in the fresh Estuary
`Kodi Build Manager Test.app` profile. No Red Light, no fixture transfer, no private settings.

## Network policy (settled for this smoke, per Codex review)
All Kodi network services stay **OFF**: HTTP webserver, TCP 9090 EventServer, zeroconf, UPnP,
AirPlay, WS-Discovery. This is exactly the fresh bootstrap's `guisettings.xml`. There is **no**
HTTP JSON-RPC, credential, Keychain item or host-side control: Eric operates the real Test.app
window. This supersedes the "authenticated web server stays on" wording in
`docs/ITEM8_NATIVE_REDLIGHT_PREPARATION.md` section 3 for this smoke only; it changes no product
policy. `bm_test_app.py run`/`quit` need HTTP/TCP and are **not used**.

## Fixed identities (re-verify every item before use)
- Operation `f500585042ec162bab1d36edc202af68`; fresh device UUID `376f4e19-595c-45e8-918b-d43c5c98ee04`.
- Fresh root `[16777220, 488985699]`; preserved AF3 original `[16777220, 442000438]`
  at `portable_data.bm-original-<op>`; journal `000.json`+`001.json`, phase `preserved`.
- Candidate: the **full 40-hex commit SHA** of the Codex-reviewed HEAD, passed verbatim (never a branch
  or abbreviation); the stage dry run must echo the same `candidate.commit`. Product files are unchanged
  since `699861c`. Machine-local stage config at
  `/Users/eengert/Documents/Kodi/qualification-inputs/d034-smoke-stage-config.json` (0600, outside Git and Test.app).

## Procedure (operator: Eric, at the Mac)
**A. Stopped-state preflight (read-only).** No Test.app process, no open files under its
`Resources/Kodi`; `identify` reports `not_running`; `bm_redlight_admission.admit(...)` with the real
UUID passes `verify_full`; the original verifies (accepted provenance policy). Any failure: STOP.

**B. One stage and verification.**
1. `python3 tools/bm_test_app.py stage --candidate <full 40-hex sha> --config <config> --evidence-dir <NEW empty directory outside Test.app, approved by Eric> --create-addons-dir`
   (a prior `--dry-run` must report `would_create_addons_dir: true`). It refuses if `addons` already exists,
   if the root is substituted, or if anything is running. Cleanup runs only while both the bound profile
   root and this invocation's stage area are verified; if ownership is lost, everything is retained and
   nothing is cleaned or retried. The create-only `addons` directory is bound the same way. A `stage_outcome_uncertain`
   result (ownership lost after publication) is **not** success: publication may be durable in the
   originally held tree, the active path is unverified; retain everything and report. A failure after the directory was created is retained as uncertain
   state: do **not** retry or delete; stop and report.
2. `python3 tools/bm_test_app.py verify --manifest <stage_manifest.json>` must report
   `installed_equals_candidate: true`.
3. Re-run `admit(...)`: the profile must still be admitted (the stage adds only `addons/`).

**C0. Services-off STOP gate (read-only, immediately before launch; nothing between it and C).**
`python3 -c "from tools import bm_fresh_profile as F; print(F.verify_services_off('<op>','<uuid>'))"`
It reads the actual disposable profile's `userdata/guisettings.xml` and requires exactly the bootstrap
baseline: the device UUID, Estuary, and `services.webserver`, `services.esenabled` (TCP 9090),
`services.esallinterfaces`, `services.wsdiscovery`, `services.zeroconf`, `services.upnp`,
`services.upnpserver`, `services.upnpannounce`, `services.airplay` all `false`, and the file bytes must equal the exact
generated bootstrap baseline (any other root version, attribute, text or setting refuses). Anything but `services_off: True` is a STOP; never edit a
setting to make it pass. Initial admission alone does not check this.

**C. Sandboxed launch.** From a Terminal tab kept open for the whole session:
`python3 -c "from tools import bm_sandbox_launch as L; r=L.launch(L.ProductionOperations('<op>','<uuid>')); print(r.status, r.code, r.pid)"`.
Launch is proven only by `OK OK <pid>`: admission passed, policy hash matched, the root PID, executable
and argv matched, and the process census was stable and `sandbox_check`ed for at least 2 s. Retain the
non-secret result next to the evidence: status, code, pid and the `LaunchRecord` fields (profile identity,
executable and policy SHA-256, start time, observed process census, `sandbox_status_observed`). It is
evidence only: a saved copy is **not** relaunch authority (relaunch needs the genuine in-process record), and
it shows kernel sandbox status, **not** that network containment is enforced. The launcher never kills or
quits anything. Identify the window by the PID's Kodi window (one portable Test.app); a second Kodi or the
normal Kodi.app is a STOP. If the code is anything but `OK` (including Kodi failing to start under
`sandbox-exec`, which is unverified): do not retry with another method, no unsandboxed fallback; STOP.

**D. GUI session (Eric).** Estuary: Add-ons -> My add-ons -> Program add-ons -> Build Manager.
- Witness discovery: Build Manager listed. If it is missing, or offered only with an Enable prompt,
  enable it **only** through the supported Kodi Enable action; if it is still absent or disabled,
  exit and report (no manual file edits). The driver add-on (`script.build.manager.bm023a_driver`) is
  not needed for the smoke; do not run it.
- Open Build Manager; confirm the real native dashboard (approved icon, Estuary rendering, no error
  dialog). Do not Create, Install, Apply or touch private settings. Optional: Help and Status only.

**E. Exit.** Kodi's own Power -> Exit. Then verify stopped: `identify` reports `not_running` (no
Test.app or XBMCHelper process). If Kodi hangs or the exit is ambiguous: wait, re-check; do **not**
signal or kill it; report the state and leave the profile retained for review.

**F. Evidence and retention.** Keep the stage evidence dir, manifest, verify output, launcher result,
and a stopped `identify`/`verify`. Keep the profile exactly as left. Kodi's first run writes new files
(logs, databases, settings), so the smoke profile is **no longer the verified bootstrap tree**: before any
Red Light staging it must be re-admitted (`admit`) and its new content independently inspected, or a
new fresh profile must be bootstrapped through the isolation helper's `quarantine`/`restore` path. The
single-use transfer marker and the "one staging attempt per profile" rule are unchanged. Red Light
restoration (D-034) is a separate, later task.

## Failure handling summary
Admission, stage, verify or launch refusal: stop, retain everything, report the fixed code. No retry
with a different mechanism, no manual repair, no network service enabled "to make it work".

## Resumption after a completed stage (post-stage admission)
Status: **2026-12-05 resumption** of the already-completed stage; the stage and dry run are NOT repeated.
Installed payload: commit `8f4d84ae1b0a434e3c81044fe8fb24362bf8802a` (evidence
`/Users/eengert/Documents/Kodi/qualification-inputs/d034-smoke-evidence-20261205/`, manifest
`stage-20261205T131942Z-8f4d84ae1b0a/stage_manifest.json`, SHA-256 `1d05b8f0...c79ab9`).

Why ordinary initial admission refused after staging: the preserved AF3 original already holds Build
Manager, so 90 staged files coincide with it byte for byte (`af3_content_carried_over`). Admission now
allows exactly those coincidences, and only when it itself proves them: `bm_redlight_admission` pins the
installed commit and the stage-manifest SHA-256 in source (no caller argument), re-reads the manifest,
and requires both add-on trees (`script.build.manager`, `script.build.manager.bm023a_driver`) to equal the
manifest **and** that commit's Git objects (`verify_installed` with Git binding). An overlap is excused
only for a file of those trees whose bytes equal the manifest's; every other shared file, clone, tampered,
missing, extra or symlinked file, or manifest/commit mismatch refuses. The pre-stage seven-node admission is
unchanged. `ProductionOperations(...).admission()` (and so `launch`) reaches this through
`launch_admission -> admit -> verify_full`; the relaunch (pending-restart) path is unchanged.

Resumption procedure (replaces steps A-B above; C0 onward unchanged):
1. Stopped state: no Test.app process or open files; `identify` reports `not_running`; original
   preservation and journal (`preserved`, `000.json`+`001.json`) re-verified; fresh root and UUID unchanged.
2. Do **not** require `addons` absent or the profile to contain only seven nodes.
3. `python3 tools/bm_test_app.py verify --manifest <the manifest above> --repo <reviewed worktree>` must
   report `installed_equals_candidate: true` for the original manifest and commit.
4. `bm_redlight_admission.admit(...).verify_full()` (post-stage admission) must pass.
5. C0 services-off gate, then C launch, D GUI session, E native Exit, F evidence, as above.
