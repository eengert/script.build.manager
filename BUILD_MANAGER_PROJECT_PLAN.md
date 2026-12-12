# Build Manager — Project Plan

## Current Outcome: Build Manager macOS Beta Qualification

### Milestone objective

Establish enough trustworthy backend and complete user-facing workflow evidence to call the macOS product beta-qualified. A fully designed and implemented frontend is a major part of manual beta testing and evaluation; backend qualification alone does not satisfy product beta readiness. This is the active milestone; it does not mean completing every Build Manager feature, the full MVP, or all platform work. The longer-range phases and old “Recommended First Milestone” below are planning history and do not override this current outcome.

### Beta exit checklist

Initial macOS beta territory is reached only when all eight evidence items are satisfied:

1. **Clean trustworthy candidate** — one clearly identified product candidate suitable for beta qualification.
2. **Supported restart/resume/recovery** — the existing Install/Update/Repair restart/resume/recovery implementation, automated coverage, accepted offline validation evidence, and runtime safeguards remain required for initial beta. Ordinary non-restart Install, Update and Repair workflows also remain initial-beta live requirements, including their native UI entry, plan review, explicit operator confirmation, truthful results and error handling. Live native end-to-end restart/resume demonstrations for supported Install, Update or Repair operations that require a genuine Kodi process restart are **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA** (D-030); while deferred, they must not be reported as tested, PASS, complete, operationally qualified, or proven through native Test.app execution. Offline or synthetic evidence is not live qualification. A broken supported operation or discovered safety defect remains an initial-beta blocker, and a restart-required path may not be bypassed or falsely marked successful to satisfy qualification. Advanced interrupted-Create recovery is separately deferred past the initial beta (D-029).
3. **Frozen install/artifact truth** — frozen software/artifact behavior is validated and reports truthful state.
4. **Configuration/skin/private resources** — required configuration, skin state, and structured private resources reach their intended state. Red Light `redlight.settings` restoration additionally requires the native result defined in D-034 and the section below.
5. **Truthful final validation** — final validation correctly distinguishes success from failure.
6. **Second reconciliation** — a second run demonstrates idempotence or basic repair/reconciliation behavior.
7. **No harmful residual state** — normal Kodi is undamaged; no secret/private data is exposed; no unsafe restart, updater quarantine, activation hold, or transaction state remains.
8. **Complete User-Facing Workflow** — The candidate provides a coherent, remote-friendly Kodi frontend for Create Build, Install Build, Update / Repair Build, Build Status, Settings, and Help / Information. Ordinary native UI workflows for supported Create, selection, plan review, explicit artifact decisions, Build Status, Settings, Help / Information, truthful status/validation, and error handling remain required for initial-beta live qualification through authorized portable Test.app, without host-side harnesses, temporary validation adapters, hand-written manifests, or developer commands. For Install, Update and Repair, ordinary non-restart application remains a live beta requirement with its normal UI entry, plan review, explicit operator confirmation, truthful results and error handling. Meaningful mutations are reviewed and explicitly confirmed before execution; unmanaged add-ons are left alone; private values are never rendered. The existing supported restart/resume implementation and its UI entry paths, accepted offline validation evidence, and runtime safeguards remain required, but they do not establish end-to-end restart/resume usability through native Test.app. Live native end-to-end restart/resume demonstrations for supported Install, Update or Repair operations that require a genuine Kodi process restart are **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA** (D-030); while deferred, they must not be represented as tested, PASS, complete, operationally qualified, or proven through native Test.app execution. A broken supported operation or discovered safety defect remains an initial-beta blocker, and a restart-required path may not be bypassed or falsely marked successful to satisfy qualification. The complete frontend is manually validated in authorized portable Test.app, including Estuary, error states, and second-run/no-op presentation, with durable evidence tied to the exact candidate. Backend qualification alone does not satisfy product beta readiness.

### Initial personal beta accepted (D-035, 2026-12-08)

Eric accepted the eight beta criteria for the **initial personal macOS beta** and approved publication of Build Manager 0.1.0 (frozen product `73cf24d8`, package SHA-256 `259c4c92d6d8020e58935018d4bd9969f9dc91d4d066ab8b84e97f744a34e5b9`) to the Eengert Repository. Deferred and **not passed**: formal A15 / D-032 preservation qualification; final-package native artifact-decision and blocked-missing-package coverage; final-package native Needs Attention coverage. D-029 and D-030 deferrals and every runtime safety requirement are unchanged. The published-repository native install check is still outstanding. The sections below keep their historical wording.

### Beta qualification closed (D-036, 2026-12-08)

Initial personal macOS beta qualification is **ACCEPTED**. Published version 0.1.0 at Eengert Repository commit `b80dd28bed7b3a0c4db1854b4090f3c991ec3655`. Direct HTTPS installation in Kodi remains untested and moves to Eric's personal beta testing. All D-035 limitations (deferred, not passed) and every safety requirement are preserved.

### Build Manager 0.1.8 D-054 corrections under review (2026-12-11)

The local candidate addresses three remaining exact-version replacement failures.
Validated installs keep finalization ownership through commit-marker failures,
restore retries re-establish directory durability, and Build Status can retry
software restoration under an existing activation hold. Offline fault coverage
supports the existing recovery, final validation, and residual-state criteria
(items 2, 5, and 7). Independent re-review and native validation remain open.

### Build Manager 0.1.4 published (D-047, 2026-12-10)

Live at distribution commit `462287db`, ZIP SHA-256 `a8015558d7bd2f919b3d0c49df1e7f25db30d5b07ed74dd67dca1aee7377c877`. Native exercise of the new prompts is outstanding.

### Build Manager 0.1.4 compatibility policy implemented locally (D-045, 2026-12-10)

Approved by Eric after the real-world beta findings: alternate archive roots, consented local copies for differing or case-colliding originals (automatic for repository-only add-ons), exclusion-only handling of platform binary add-ons, and no stale stored/cached package over a differing installed copy. Unreleased; no version bump, publication or push. Native exercise of the new prompts is outstanding.

### Build Manager 0.1.3 published (D-043, 2026-12-10)

Live at distribution commit `f766d8f0`, ZIP SHA-256 `bdf02e966ddb441b16b0d9666ec5c4236350844d11c3ca370c91423dc6c50f49`. Native exercise of the new failure dialog is still outstanding.

### Build Manager 0.1.3 diagnostic beta prepared (D-042, 2026-12-10)

Create Build now names each blocking add-on with exact version and reason. Release `05a1396a`, ZIP SHA-256 `bdf02e966ddb441b16b0d9666ec5c4236350844d11c3ca370c91423dc6c50f49`, prepared distribution commit `f766d8f0` (local, unpublished, awaiting Eric's approval). Acquisition and consent policy unchanged; native exercise of the new dialog is still outstanding.

### Build Manager 0.1.2 published (D-041, 2026-12-09)

Live at distribution commit `a40a7172`, ZIP SHA-256 `4eb6e083acd9d7d58a10af8d7dda865ec2a503332274d12082f2b74f72592076`. Native HTTPS install and real third-party HTTPS acquisition remain untested.

### Build Manager 0.1.2 release prepared (D-040, 2026-12-09)

Product `8cb0759` accepted; native fallback retry PASS; release commit `50501d33`, package SHA-256 `4eb6e083acd9d7d58a10af8d7dda865ec2a503332274d12082f2b74f72592076`, prepared (unpublished) distribution commit `a40a7172`. Real third-party HTTPS acquisition is untested natively. Publication awaits Eric's approval.

### Build Manager 0.1.1 published (D-038, 2026-12-09)

Live at distribution commit `96ae3f70`, ZIP SHA-256 `deac0054bde8e3756f168873b5681fb8b0e96401d2b8003b0faaee12c51dc1db`. Native HTTPS install, cancellation-before-saving and artifact-consent coverage remain untested.

### Build Manager 0.1.1 release prepared (D-037, 2026-12-09)

Product `07bdeab` accepted after independent review; release commit `c8760fb`, package SHA-256 `deac0054bde8e3756f168873b5681fb8b0e96401d2b8003b0faaee12c51dc1db`, prepared (unpublished) distribution commit `96ae3f70`. Native smoke test: no defect in the exercised Create / Install / Update-Repair flows, but cancellation before saving and all artifact-consent choices were **not exercised natively** and are not passed. Publication awaits Eric's approval.

### Red Light restoration is a mandatory native beta result (D-034, 2026-11-24)

Eric requires Red Light 2.6.8 structured private-resource restoration (`redlight.settings`) to be tested and demonstrated natively before the initial macOS beta is accepted. This is a narrow exception to D-030 for this scenario only; D-030 still defers every other restart-producing Install/Update/Repair demonstration. It adds to checklist item 4 and does not weaken any other item. A successful offline fixture transfer, a synthetic restart or an isolated dummy-setting check does not by itself establish complete Red Light restoration.

Required native evidence, reported truthfully as PASS, FAIL or INCONCLUSIVE:

- the exact reviewed Red Light package and Build Manager candidate;
- a fresh isolated disposable Test.app profile;
- the supported native Install/restore workflow;
- the intended Red Light settings applied correctly;
- the necessary real Kodi restart/relaunch and continuation;
- private settings verified without disclosure;
- correct activation, hold and final state;
- no unrelated configuration damage;
- the original AF3 profile restored and independently verified;
- retention of any uncertain or failed evidence.

The existing network, credential, source-admission and router safety requirements are preserved (fake or non-functional values only). Status as of 2026-11-24: not started. Offline staging passed independent review at `9d8c552`; the sandbox launcher at `9f11d46` is PARTIAL and production-blocked.

Normal/live Mac Kodi and Shield testing begins only after item 8 is accepted. Acceptance of item 8 does not itself authorize live access: a subsequent task must explicitly name the target and permitted actions.

The original seven backend criteria and their accepted qualification evidence remain intact. Item 8 is an additional product requirement, not a reinterpretation or reopening of backend qualification. Older seven-item counts, including the current AGENTS.md admission wording, are superseded by this eight-item checklist; AGENTS.md itself is unchanged in this documentation task.

Each criterion requires durable evidence tied to the exact candidate and authorized portable Test.app profile. D-030 defers only live native restart/resume demonstrations for supported Install, Update and Repair operations that require a genuine Kodi process restart; accepted offline evidence remains required but does not count as live qualification. Ordinary non-restart Install/Update/Repair workflows and all other checklist evidence and gates remain required. A task is in this milestone only when it advances one item or removes a demonstrated blocker to one. If it maps to neither, defer it post-beta.

### Initial-beta Create failure scope (Eric decision, 2026-10-13)

**Removed as a beta prerequisite:** advanced recovery/resumption of an interrupted Create operation that depends on unproven global Kodi-operation exclusion, operation-bound native restart proof, or guaranteed restoration of the exact pre-Create state. Do not resume building those providers to close beta item 8. Preserve the accepted offline reservation/witness research without wiring it into runtime or weakening its contracts.

**Still required:** ordinary *supported* Create Build works end-to-end through the native UI; the existing supported Install/Update/Repair restart/resume implementation, accepted offline validation evidence, and safety/recovery behavior remain beta requirements. Live native restart/resume demonstrations for supported Install, Update and Repair operations that require a genuine Kodi process restart are deferred to post-beta under D-030. Blocked/failed/uncertain outcomes are truthful. A protected Create capture path requiring the unproven lifecycle must remain unavailable/fail-closed rather than substituting a BM-only lock, polling, UUID change or constant no-competition answer. This Create deferral does not silently waive separately required private-resource coverage; reconcile any such target against the actual beta scope before claiming qualification.

**Data preservation is a hard beta gate:** Build Manager must not cause loss or destructive overwrite of existing user settings, add-on resources, databases/WAL, credentials, configuration, or unrelated builds during supported Create and its failures. Existing data and transaction evidence must not be deleted merely to clear a blocker. Verify preservation with bounded failure-path evidence; do not claim it is already proved or guarantee protection from unrelated external actors. When safety cannot be established, stop without further mutations. Preservation evidence follows the practical preservation contract in `docs/A15_NATIVE_PRESERVATION_RUNBOOK.md` (D-032): whole-session byte equality is not a beta requirement, but every strict difference must be classified (ordinary uptime and texture-cache maintenance only through the reviewed comparator), strict results are never rewritten, and every unwitnessed scope is reported as a limitation.

**Truthful manual recovery guidance is preferred:** where trustworthy state is observable or persisted, Build Status/Create failure UI should report the last verified phase, what is known to be incomplete, any held/uncertain state, and specific safe manual next steps. Never claim prior-state restoration, successful capture, or safe-to-retry when unproven; never display secrets or private values. An abrupt crash can prevent immediate reporting. A new durable automated Create recovery/reporting subsystem is not required for this beta, but existing error and Needs Attention presentation must remain honest.

**Post-beta direction:** consider a simpler, separately reviewed recovery mechanism that brings Kodi to a known safe state without necessarily recreating the pre-failure state, prioritizes zero BM-caused data loss, and supports manual repair with an accurate report. This is not advance authority for automatic restoration, clearing holds, disabling unexpectedly enabled Red Light, or overriding P5 / D2 Option A. Those accepted protections remain unchanged until a separate explicit design decision.

### Critical-path admission

Admit work to the macOS beta critical path only when failure to do it would prevent safe install/reconciliation on the current beta platform, risk data/configuration damage, expose secrets/private data, make success/failure materially untrustworthy, prevent supported Install/Update/Repair restart/resume/recovery behavior from operating safely and truthfully, impair any runtime safeguard or truthful failure/error handling, invalidate required accepted offline validation evidence, prevent safe ordinary Create behavior, prevent completion or trustworthy evaluation of the complete user-facing workflow required by item 8, or represent a demonstrated blocker in the manual workflow or its safe host-side helpers (not retired ai-supervisor infrastructure) to one of those outcomes. Only live native end-to-end restart/resume demonstrations for supported Install, Update or Repair operations that require a genuine Kodi process restart are excluded from initial-beta critical-path admission under D-030; a broken supported operation, demonstrated safety defect, or untruthful error/result remains in scope.

### Frontend design authority and early visual review

Eric has approved `.qualification-evidence/ui-design-20261006T113406Z/UI_DESIGN.md` as the frontend UX/architecture basis, with the adopted amendments in that document. Frontend work advances item 8. No UI implementation is authorized by this documentation adoption.

BM-UI-001 implements the real Dashboard + Help / Information (H01-H10) + Settings foundation. After focused automated tests pass, validate it interactively only in `/Applications/Kodi Build Manager Test.app`, portable `-p`. Then STOP for Eric/ChatGPT visual UX review before using that foundation to build the remaining major workflows. Review visual feel, spacing, readability, focus treatment, remote navigation, long Help content, Settings terminology, Estuary consistency, and whether it feels like a finished Kodi add-on rather than a developer harness. BM-UI-001 completion is not automatic visual-design approval.

### Beta Candidate phase exit and remaining frontend sequence

Eric visually accepted the BM-UI-001 native-dialog model (native main menu, direct Settings, native Help selection/dialog). The one remaining UX problem was verbose, technical Help; BM-UI-002A rewrites H01-H10 in plain, scannable language.

The Beta Candidate phase is not finished until Build Manager is:

- functionally complete for the approved beta workflows;
- packaged as a normal Kodi add-on;
- published in Eric's Eengert Kodi Repository (`/Users/eengert/Documents/Kodi/repository.eengert`, distribution layout `omega/zips/`, built only with `scripts/build_repository.py`, public source `https://eengert.github.io/repository.eengert/`);
- installable/updateable through that repository in portable Test.app;
- using Eric's supplied custom Build Manager icon (exact artwork from `BuildManager-addon-icon.svg`, square 512x512 PNG at `resources/images/icon.png`; the generic skeleton icon must not ship; hard package-exit check);
- manually qualified from the repository-distributed package against all applicable initial-beta requirements in revised checklist items 1-8, including Item 8's ordinary native UI live qualification; only live native restart/resume demonstrations for restart-requiring Install/Update/Repair operations in items 2 and 8 are deferred under D-030.

Remaining frontend sequence:

1. Help simplification / package baseline (BM-UI-002A).
2. Truthful read-only Status / plan interfaces.
3. Supported Create Build end-to-end, including truthful failure/uncertainty presentation; no advanced interrupted-Create recovery requirement.
4. Install + Update/Repair + Status + the supported restart/resume implementation, accepted offline validation evidence, and failure presentation. Ordinary non-restart Install/Update/Repair application and its normal UI review, confirmation, truthful results and error handling remain live requirements; only live restart/resume demonstrations for operations requiring a genuine Kodi process restart are deferred to post-beta under D-030.
5. Full frontend qualification and Eengert Repository publication.

Phase exit: install Build Manager from the Eengert Repository into a clean/authorized portable Test.app and verify the distributed package, custom icon, metadata, native UI, Help, and every initial-beta requirement explicitly defined by revised checklist items 1-8. This includes Item 8's ordinary native UI workflow qualification and the live qualification of ordinary non-restart Install/Update/Repair application; only live native restart/resume demonstrations for supported Install, Update or Repair operations that require a genuine Kodi process restart are deferred under D-030. No other package, publication, workflow, or safety gate is changed. Normal Kodi and Shield remain prohibited until that exit is accepted and a later task explicitly authorizes the live target/action. Publication happens only at the completed-candidate boundary, not earlier.

Carry forward Backup Pro UX principles as guidance, not copied implementation: persistent terminal results after all required work finishes; one canonical owned Build Library; human-readable labels consistent across workflows, Settings and Help; descriptive truthful stages rather than fake percentages; distinct valid warnings and actual failures; comprehensive task-organized Help. A notification supplements but never replaces an unacknowledged final result.

### Validation tools and retired framework work

Historical note: earlier in this milestone a nonessential-feature freeze applied to the ai-supervisor framework (generalized provenance, provider architecture, Operator Controls, dashboard/UI polish, notifications, portability, generalized diagnostics, unrelated observability), with a framework-work admission rule for exceptions. ai-supervisor was retired to cold storage on 2026-10-03 (D-025 in `.orchestrator/DECISIONS.md`), so no framework work is active, admitted, or required for beta. Do not resume any of it under this milestone; it returns only if Eric explicitly resurrects ai-supervisor as a separate project.

Treat BM-023A adapter `0.0.15` as validation infrastructure. Do not create `0.0.16+` for diagnostics, observability, cleanup, ergonomics, theory, or nicer status. A new adapter version is justified only when bounded live beta qualification demonstrates a real blocker the current adapter cannot diagnose or correct.

The known non-blocking ai-supervisor Operator Controls follow-ups (stale README wording about evaluation failure/user pause; overstated prerequisite wording in `OPERATOR_CONTROLS.md`; optional negative controller/restart-hold tests; the one-shot `replan` behavior that skips the dirty-checkpoint decision inside `consume_reconcile`) were post-beta framework items. They survive only in the ai-supervisor cold-storage archive and are not Build Manager work.

Current execution is manual relay (D-025; `.orchestrator/BOOTSTRAP.md` and `.orchestrator/WORKFLOW.md`): ChatGPT plans and supervises, Eric runs bounded Codex or Claude prompts in the Agent Handoff endpoints, and reports return to ChatGPT. Apply the outcome-driven task-selection principle (D-023; its supervisor mechanisms are superseded by D-025) throughout this milestone: define the expected product/evidence change before dispatching a prompt, suppress duplicate work on unchanged blockers, require independent review according to risk, and run full product suites at meaningful candidate/qualification/release boundaries. Preserve valid full-suite evidence when candidate source is unchanged. Never weaken exact-identity, protected-branch, private-data, credential-isolation, device/production, restart/recovery, or truthful-reporting safeguards. The controller, sandbox, provider/quota, trusted-action, and provenance safeguards formerly listed here were ai-supervisor mechanisms; they are retired with it and are not current requirements.

## 1. Project Identity

**Name:** Build Manager  
**Kodi add-on ID:** `script.build.manager`  
**Repository:** Eric's `eengert` Kodi repository  
**Primary purpose:** Provision, configure, update, repair, and reconcile Eric's personal Kodi builds across multiple device types.

### Supported target platforms

- Apple TV / tvOS
- Nvidia Shield Pro / Android TV
- Fire TV / Fire OS
- macOS

Future platforms may be supported if they require little additional complexity, but Build Manager is initially a personal tool rather than a general-purpose public build framework.

---

# 2. Project Goal

Build Manager should make it possible to take a fresh Kodi installation and rapidly transform it into one of Eric's desired Kodi configurations.

The target experience is:

```text
Fresh Kodi
    ↓
Install eengert repository
    ↓
Install Build Manager
    ↓
Launch Build Manager
    ↓
Choose device/profile
    ↓
Install / Reconcile Build
    ↓
Repositories installed
Add-ons installed
Dependencies enabled
Skin installed/configured
Portable settings applied
Device-specific settings applied
Portable account state restored where safe
    ↓
Restart/reload Kodi as necessary
    ↓
Validation
    ↓
Ready to use
```

Build Manager should also work on an existing installation:

```text
Existing Kodi
    ↓
Build Manager
    ↓
Compare actual state with desired state
    ↓
Install missing components
Update changed configuration
Disable/remove unwanted components
Repair drift
    ↓
Validate
```

The long-term objective is therefore not merely "install my Kodi build."

It is:

> Maintain a declarative desired Kodi configuration across multiple heterogeneous devices.

---

# 3. Design Philosophy

Build Manager should follow several principles learned from Backup Pro.

## 3.1 Desired state instead of captured state

Backup Pro answers:

> What did this Kodi installation look like when it was backed up?

Build Manager answers:

> What should this Kodi installation look like now?

This distinction should drive the architecture.

## 3.2 Declarative configuration

The desired Kodi setup should be defined through manifests and configuration packages rather than hardcoded throughout the Python implementation.

Example:

```yaml
build:
  id: eric-main
  version: 1.0.0

skin:
  addon: skin.arctic.fuse.3

addons:
  - plugin.video.redlight
  - plugin.video.themoviedb.helper

profiles:
  apple_tv:
    disable:
      - example.android.only

  shield:
    enable:
      - example.android.only
```

The exact serialization format can be JSON, YAML, or another suitable format. JSON may initially be preferable because it is built into Python and requires no additional dependency.

## 3.3 Idempotency

Running Build Manager repeatedly should be safe.

If the device already matches the desired configuration:

```text
Build is current.
No changes required.
```

It should not unnecessarily overwrite settings or reinstall components.

## 3.4 Reconciliation

Build Manager should compare:

```text
Desired State
      vs.
Actual Kodi State
```

and calculate required operations.

Example:

```text
+ Install plugin.video.foo
+ Enable plugin.video.bar
~ Update AF3 configuration
- Disable plugin.video.baz
✓ Red Light already current
✓ Repository already installed
```

## 3.5 Platform-aware behavior

Never assume tvOS, Android/Fire OS, and macOS behave identically.

Platform-specific behavior should live behind explicit abstractions or profile rules rather than scattered conditional statements.

## 3.6 Conservative file management

Only files explicitly owned or managed by Build Manager should be altered.

Unknown Kodi files should remain untouched.

## 3.7 Verification over assumption

Every significant operation should have a corresponding validation mechanism.

For example:

```text
Install addon
→ verify addon exists
→ verify enabled state
```

or:

```text
Apply AF3 configuration
→ rebuild/reload skin
→ verify managed settings/files
```

---

# 4. Scope

## MVP Scope

The first useful Build Manager release should support:

- Build manifest loading
- Platform detection
- Device/profile selection
- Repository installation
- Add-on installation
- Add-on dependency enablement
- Add-on enable/disable state
- AF3 installation
- Controlled AF3 configuration deployment
- Portable add-on settings deployment
- Kodi settings deployment where appropriate
- Build version tracking
- Installation/reconciliation plan
- Restart/reload orchestration
- Post-install verification
- Useful logs
- Safe failure reporting

The MVP does **not** need:

- A visual build designer
- Public/community build support
- Arbitrary third-party builds
- Remote fleet management
- Automatic synchronization between Kodi devices
- A desktop companion application
- Cloud account infrastructure
- Sophisticated secrets management server
- Backup functionality duplicating Backup Pro
- Automatic rollback of every conceivable Kodi change

Those can be reconsidered only if real usage demonstrates a need.

---

# 5. Proposed Architecture

```text
script.build.manager
│
├── Build Manager Engine
│
├── Manifest Parser
│
├── State Inspector
│
├── Planner / Reconciler
│
├── Operation Executor
│
├── Platform Adapter
│
├── Configuration Manager
│
├── Add-on Manager
│
├── Skin Manager
│
├── Authentication/Secrets Layer
│
├── Validator
│
├── Restart Coordinator
│
└── Kodi UI
```

The core workflow:

```text
Manifest
   ↓
Resolve profile
   ↓
Inspect current Kodi state
   ↓
Calculate desired state
   ↓
Create operation plan
   ↓
Execute operations
   ↓
Restart/reload if necessary
   ↓
Validate
   ↓
Report result
```

---

# 6. Repository Structure

Recommended source structure:

```text
script.build.manager/
├── addon.xml
├── icon.png
├── fanart.jpg
├── changelog.txt
├── default.py
│
├── resources/
│   ├── lib/
│   │   ├── build_manager/
│   │   │   ├── __init__.py
│   │   │   ├── manifest.py
│   │   │   ├── planner.py
│   │   │   ├── executor.py
│   │   │   ├── state.py
│   │   │   ├── addons.py
│   │   │   ├── dependencies.py
│   │   │   ├── config.py
│   │   │   ├── skin.py
│   │   │   ├── platform.py
│   │   │   ├── restart.py
│   │   │   ├── validator.py
│   │   │   ├── secrets.py
│   │   │   └── logging.py
│   │   │
│   │   └── ui/
│   │
│   ├── builds/
│   │   ├── eric-main.json
│   │   └── profiles/
│   │       ├── apple-tv.json
│   │       ├── shield.json
│   │       ├── fire-tv.json
│   │       └── mac.json
│   │
│   └── settings.xml
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── fixtures/
│   └── kodi/
│
├── tools/
│   └── kodi_test.py
│
├── docs/
│   ├── ARCHITECTURE.md
│   ├── MANIFEST.md
│   ├── TESTING.md
│   ├── SECURITY.md
│   └── AGENT_WORKFLOW.md
│
├── BUILD_MANAGER_PROJECT_PLAN.md
├── BUILD_MANAGER_SUPERVISOR_HANDOFF.md
├── CLAUDE.md
└── AGENTS.md
```

Exact structure may evolve, but responsibilities should remain separated.

---

# 7. Build Definition Architecture

Build data should be separated into layers.

```text
Base Build
   +
Platform Profile
   +
Device Profile
   +
Optional Components
   +
Personal Configuration
   +
Optional Secrets
   =
Desired Device State
```

## Base Build

Contains settings common to virtually all devices:

- Repositories
- AF3
- Red Light
- TMDb Helper
- POV
- Umbrella
- common helper add-ons
- common Kodi settings
- common AF3 configuration
- common widgets

## Platform Profile

Examples:

```text
tvOS
Android
Fire OS
macOS
```

Controls platform-specific behavior.

## Device Profile

Examples:

```text
bonus-room
family-room
shield
travel-firestick
macbook
```

A device profile should override only what differs from the common build.

Example:

```json
{
  "id": "bonus-room",
  "extends": "apple-tv",
  "disable_addons": [
    "plugin.video.example"
  ]
}
```

---

# 8. Add-on Management

Build Manager should know how to:

- Detect whether an add-on exists
- Detect its version
- Determine enabled/disabled state
- Install from configured repositories
- Enable dependencies
- Disable unwanted add-ons
- Determine whether restart is required
- Validate resulting state

Whenever possible, Build Manager should allow Kodi's normal add-on/repository mechanisms to install binaries and platform-dependent packages.

Avoid shipping copies of arbitrary add-ons inside the build unless necessary.

---

# 9. Dependency Handling

Reuse the lessons from Backup Pro's dependency-closure work.

Given a set of desired add-ons:

```text
A
B
C
```

Build Manager should compute or resolve the required dependency closure:

```text
A
├── X
└── Y
    └── Z
```

and ensure required dependencies are enabled.

The implementation should:

1. Identify required dependencies.
2. Traverse transitively.
3. Detect missing dependencies.
4. Enable required installed dependencies.
5. Allow Kodi to resolve installable repository dependencies.
6. Validate the resulting closure.

Circular dependency protection is required.

---

# 10. Skin Management

AF3 will initially be the managed skin.

Skin handling should be abstract enough that AF3 can later be replaced.

Responsibilities:

- Install desired skin
- Apply managed configuration
- Activate skin
- Handle Kodi's skin confirmation behavior
- Rebuild/reload skin where necessary
- Verify activation
- Verify managed configuration

Backup Pro's discovery that Kodi's skin confirmation can require deterministic interaction should inform implementation.

Do not assume calling `Skin.SetSkin()` alone means the skin change persisted.

---

# 11. Managed Configuration

Build Manager should classify files/settings into:

### Managed

Build Manager owns these values.

Example:

```text
AF3 menu definitions
specific widget configuration
selected Red Light preferences
common Kodi preferences
```

### Unmanaged

Build Manager should leave these alone.

Example:

```text
runtime caches
Kodi logs
temporary databases
generated thumbnails
device-local state
```

### Partially managed

Build Manager owns selected fields but not the entire file.

This will probably be important for settings XML files.

Prefer structured modifications where practical rather than replacing whole files.

---

# 12. Authentication and Secrets

Secrets must be considered separately from ordinary configuration.

Never commit personal account credentials or authorization tokens to the public `eengert` Kodi repository.

Classify authentication state by service.

Example:

```text
Service          Portable?       Strategy
------------------------------------------------
Red Light config Yes             Deploy
Debrid token     Investigate     Private overlay
Trakt            Investigate     Possibly reauthorize
EasyNews         Investigate     Private overlay
Other OAuth      Investigate     Service-specific
```

## Recommended design

```text
Public Build
    +
Private Personal Overlay
```

The public package contains no secrets.

A separate optional local/private package can contain portable credentials if testing establishes that copying them is safe.

Build Manager should also be capable of displaying:

```text
Authorization Required

✓ Real-Debrid
○ Trakt
✓ EasyNews
```

rather than treating reauthorization as an installation failure.

---

# 13. Security Requirements

Build Manager has permission to alter a Kodi installation and therefore needs explicit safety controls.

Required safeguards:

- No shell execution unless absolutely necessary.
- No arbitrary command execution from manifests.
- Validate all manifest paths.
- Prevent path traversal.
- Restrict writes to approved Kodi directories.
- Never log credentials or tokens.
- Sanitize diagnostic bundles.
- Never overwrite unknown files solely because their directory is managed.
- Validate downloaded artifacts where possible.
- Fail closed on malformed manifests.
- Keep destructive operations explicit.

Potential destructive operations should be represented clearly:

```text
INSTALL
UPDATE
ENABLE
DISABLE
DELETE
REPLACE
```

Deletion should be uncommon in early versions.

---

# 14. Build Installation Workflow

Proposed sequence:

```text
1. Load manifest
2. Validate manifest
3. Detect Kodi/platform/version
4. Resolve device profile
5. Inspect installed state
6. Generate execution plan
7. Show plan
8. Install repositories
9. Install required add-ons
10. Resolve/enable dependencies
11. Apply common configuration
12. Apply platform configuration
13. Apply device configuration
14. Apply portable auth state if configured
15. Activate/configure skin
16. Reload/restart Kodi if required
17. Resume install after restart if needed
18. Validate desired state
19. Store installed build version
20. Display result
```

Long operations should persist sufficient state to survive a Kodi restart.

---

# 15. Reconciliation / Repair Mode

Build Manager should eventually provide:

```text
Install Build
Update Build
Repair Build
View Status
```

Repair should calculate differences without blindly reinstalling everything.

Example:

```text
Build Manager Status

Build: Eric Main
Installed: 1.2.0
Desired: 1.3.0

✓ 23 add-ons correct
✓ AF3 active
~ Red Light configuration differs
+ 1 add-on missing
- 1 add-on should be disabled

Repair?
```

---

# 16. Versioning

Use semantic versioning for Build Manager itself:

```text
0.1.0
0.2.0
1.0.0
```

Build definitions should have their own version independent of the add-on.

Example:

```text
Build Manager: 0.4.2
Eric Build:    1.7.0
```

This distinction is important.

A new build configuration should not require a new Build Manager release unless engine functionality changed.

---

# 17. Testing Strategy

The testing approach should borrow heavily from Backup Pro.

## Unit tests

Cover:

- Manifest parsing
- Merge/override rules
- State comparison
- Operation planning
- Dependency traversal
- Platform detection
- Configuration transforms
- Validation rules
- Security/path handling

Most business logic should be testable without Kodi.

## Integration tests

Use mocked/stubbed Kodi APIs where practical.

Test complete workflows such as:

```text
blank state
→ desired state
→ plan
→ execute
→ validate
```

## Disposable Kodi profile

Reuse the Backup Pro philosophy around `tools/kodi_test.py`.

Desired commands may eventually include:

```text
reset
install
install-dependencies
configure
enable-webserver
launch
restart
stop
prepare-validation
apply-build
validate-build
```

Do not force all of these commands into the first milestone.

## Live platform validation

At minimum test:

### macOS
Primary rapid-development target.

### Apple TV
Important because tvOS behavior differs significantly from desktop Kodi.

### Nvidia Shield Pro
Primary Android target.

### Firestick
Validate after Android behavior stabilizes.

---

# 18. Golden Validation Scenarios

Maintain deterministic scenarios.

## Scenario A — Fresh Kodi

```text
Fresh Kodi
→ Build Manager
→ Install Eric Build
→ Restart
→ Validate
```

Expected:

- desired skin active
- expected add-ons installed
- expected add-ons enabled/disabled
- common configuration present
- no unexpected errors

## Scenario B — Partial installation

Start with:

```text
AF3 installed
Red Light missing
TMDb Helper disabled
old config
```

Run Build Manager.

Expected:

```text
Red Light installed
TMDb Helper enabled
configuration updated
AF3 preserved
```

## Scenario C — Already current

Run on a correctly configured installation.

Expected:

```text
No changes required
```

## Scenario D — Drift

Modify one managed setting manually.

Expected:

```text
Build Manager detects drift.
Repair restores desired value.
```

## Scenario E — Platform overlay

Apply the same base build to Apple TV and Shield.

Verify profile differences.

---

# 19. Volatile / Generated State

Apply one of the biggest Backup Pro lessons early:

Do not validate everything by raw file checksum.

Some Kodi and add-on files are generated or rewritten during normal operation.

Build Manager validation should distinguish:

```text
Semantic state
vs.
Raw byte-for-byte state
```

Where possible validate:

- setting values
- enabled state
- installed version
- selected skin
- existence of managed records

rather than entire generated files.

---

# 20. Restart Orchestration

Restart handling should be designed early rather than bolted on later.

BM-019 establishes a typed operation-result contract for the lifecycle levels
currently needed by the implementation:

```text
NONE
KODI_RESTART
```

Operations declare their requirement locally; orchestration aggregates only
successful operations that actually changed state. The aggregation is
monotonic, so only the strongest required action remains visible. Idempotent
operations report `NONE`, and a later failure cannot erase an earlier
successful restart requirement. The planner remains non-mutating and does not
infer a final restart from an action kind.

No current BM-018D/BM-018E operation requires a restart. The typed framework is
documented in `docs/RESTART_REQUIREMENTS.md`; Kodi restart execution,
transaction persistence, and deterministic resume remain BM-020 scope.

---

# 21. Backup Pro Relationship

Build Manager should be a separate add-on.

Do not turn Backup Pro into Build Manager.

However, reusable concepts or code may be extracted where appropriate.

Potential shared areas:

- Kodi JSON-RPC helpers
- dependency traversal
- add-on enabling
- platform detection
- restart orchestration
- AF3 handling
- validation helpers
- sanitized logging

Avoid directly coupling Build Manager to Backup Pro unless there is a compelling benefit.

Build Manager should be able to operate when Backup Pro is not installed.

---

# 22. Development Workflow

The project should use the same supervisor-driven multi-agent model that worked well for Backup Pro.

Participants:

```text
ChatGPT
    Project supervisor / architect / reviewer

Codex
    Coding agent

Claude Code
    Coding agent
```

Neither coding agent should be treated as the permanent owner of a subsystem.

Tasks should be assigned based on:

- current context
- task complexity
- available quota
- observed model performance
- risk
- required reasoning depth

---

# 23. Supervisor Responsibilities

The ChatGPT supervisor should:

- maintain project architecture
- choose the next highest-value task
- prevent unnecessary scope growth
- review agent results
- compare implementation against requirements
- detect potentially dangerous actions
- assign validation work
- decide when independent second-agent review is warranted
- maintain project handoff context
- track unresolved issues
- prevent Codex and Claude from working on overlapping files without coordination
- decide when to commit/release
- recommend model and reasoning effort

The supervisor should **not** micromanage implementation line-by-line unless necessary.

---

# 24. Agent Task Design

Tasks should be bounded.

Good:

> Implement manifest parsing and profile inheritance. Do not modify execution logic. Add unit tests covering base manifest, platform override, device override, malformed profile, and unknown parent.

Bad:

> Build the manifest system, installer, profiles, and UI.

Each task should define:

```text
Goal
Scope
Out of scope
Relevant files
Acceptance criteria
Required tests
Safety constraints
Expected handoff
```

---

# 25. Codex / Claude Task Prompt Template

```text
PROJECT: Build Manager

TASK:
<single bounded objective>

GOAL:
<desired outcome>

IN SCOPE:
- ...
- ...

OUT OF SCOPE:
- ...
- ...

CONSTRAINTS:
- Do not alter unrelated files.
- Do not perform destructive operations on real Kodi profiles.
- Use disposable test profiles for integration testing.
- Preserve existing behavior.
- Add/update tests.

ACCEPTANCE CRITERIA:
1. ...
2. ...
3. ...

VALIDATION:
Run:
<commands>

HANDOFF:
Report:
- files changed
- implementation summary
- tests run/results
- unresolved concerns
- recommended next step
```

---

# 26. Agent Handoff Format

Each task should end with a compact structured handoff.

```text
## Result

Completed:
- ...

Files changed:
- ...

Tests:
- 48 passed

Validation:
- ...

Risks / unresolved:
- ...

Suggested next task:
- ...
```

Avoid long narrative handoffs unless something unusual occurred.

---

# 27. Cross-Agent Review

Use the second coding agent when:

- security-sensitive behavior changes
- destructive file operations are introduced
- restart/resume logic changes
- manifest semantics change
- credential handling changes
- large refactors occur
- a stubborn bug survives multiple attempts
- the primary agent expresses uncertainty

Typical pattern:

```text
Codex implements
      ↓
Claude reviews

or

Claude implements
      ↓
Codex reviews
```

The reviewer should inspect code rather than simply trust the previous agent's summary.

---

# 28. Model / Effort Strategy

Continue the empirical strategy developed during Backup Pro.

The optimization goal is:

> Lowest total cost to reach a correct result.

Not:

> Lowest model tier or lowest reasoning setting per request.

Track observed performance over time and adjust recommendations separately for Codex and Claude Code.

## 28.1 Codex

### Routine/easy coding

Default:

**Luna — XHigh or Ultra**

Examples:

- adding tests
- straightforward parser changes
- UI labels
- small refactors
- documentation
- clear bugs with known cause

Do not automatically lower reasoning effort simply because the task is easy.

Higher effort can reduce retries and total usage.

### Complex/high-risk work

Prefer:

**Sol or Astra — Ultra / very-high reasoning**

Examples:

- reconciliation architecture
- dependency-resolution design
- restart/resume state machine
- secrets handling
- cross-platform filesystem behavior
- security review
- difficult state bugs
- destructive-operation safeguards

## 28.2 Claude Code

Choose between **Sonnet** and **Opus** based on task complexity, risk, and observed efficiency. Use Claude's available thinking/reasoning settings rather than Codex effort names.

### Routine/easy to moderately complex coding

Prefer:

**Sonnet** with a high or maximum practical thinking/reasoning setting when additional reasoning is likely to reduce retries.

Examples:

- repository/bootstrap work
- straightforward implementation tasks
- tests
- bounded refactors
- documentation
- clear bug fixes

### Complex/high-risk work

Prefer:

**Opus** with an appropriately high thinking/reasoning setting when the task materially benefits from deeper reasoning.

Examples:

- reconciliation architecture
- restart/resume state-machine design
- security-sensitive changes
- authentication/secrets handling
- difficult cross-platform bugs
- large architectural refactors
- independent review of high-risk changes

Do not use Codex model names or effort terminology when recommending Claude Code settings.

---

# 29. Parallel Work Rules

Codex and Claude may work concurrently only when scopes do not overlap.

Good:

```text
Codex:
manifest parser

Claude:
test harness improvements
```

Risky:

```text
Codex:
planner.py

Claude:
planner.py
```

If overlapping work is necessary, serialize the tasks.

One agent should finish, commit/handoff, then the next reviews or extends it.

---

# 30. Source Control Workflow

Established branch structure:

```text
matrix          ← protected integration branch; supervisor-reviewed merges only
agent/codex     ← Codex worktree branch
agent/claude    ← Claude worktree branch
```

Normal implementation work occurs on the appropriate agent branch (`agent/codex`
or `agent/claude`). Completed work is supervisor-reviewed before being merged
into `matrix`. Do not introduce a `main` branch unless the project architecture
is explicitly changed.

Short-lived task branches off an agent branch are optional, not required:

```text
feature/manifest-parser
feature/reconciler
fix/skin-activation
test/android-profile
```

Avoid complex Git-flow-style branching.

Every logical milestone should produce a clean commit.

Commit messages:

```text
feat: add build manifest parser
feat: reconcile addon enabled state
fix: persist install progress across restart
test: add AF3 activation validation
docs: document device profile schema
```

---

# 31. Agent Safety Rules

Codex and Claude should never:

- modify Eric's real Kodi profile unless explicitly authorized
- delete Kodi userdata outside a disposable profile
- publish secrets
- commit credentials
- force-push without explicit instruction
- rewrite Git history casually
- modify unrelated repositories
- install arbitrary system packages without justification
- alter macOS system configuration unnecessarily

Testing should default to disposable Kodi environments.

---

# 32. Project Context Files

Maintain these files from early development.

## `BUILD_MANAGER_PROJECT_PLAN.md`

This document.

Stable architectural/project guidance.

## `BUILD_MANAGER_SUPERVISOR_HANDOFF.md`

Living project state.

Should contain:

```text
Current version
Current architecture
Completed milestones
Current branch/commit
Known issues
Recent discoveries
Next recommended tasks
Important commands
Testing status
Agent/model usage observations
```

This describes the original design. As of 2026-10-03 (D-025) a new ChatGPT supervisor chat starts from `.orchestrator/BOOTSTRAP.md`, living project state is kept in `.orchestrator/HANDOFF.md`, and this file is historical evidence rather than a current instruction source.

## `AGENTS.md`

Instructions intended for Codex and other coding agents.

## `CLAUDE.md`

Claude-specific working instructions if useful.

---

# 33. Supervisor Handoff Discipline

The supervisor handoff should not become a chronological diary.

Keep:

- current truth
- architectural decisions
- unresolved issues
- commands still relevant
- current tests
- next actions

Remove:

- obsolete debugging trails
- abandoned hypotheses
- superseded implementation details

The objective is to minimize context cost while preserving operational knowledge.

---

# 34. Logging

Build Manager logs should be concise but diagnostically useful.

Example:

```text
[BUILD] Loading eric-main 1.2.0
[PROFILE] shield
[PLAN] 4 operations required
[ADDON] Installing plugin.video.redlight
[ADDON] Enabling script.module.example
[CONFIG] Applying AF3 managed settings
[SKIN] Activating skin.arctic.fuse.3
[VERIFY] 17/17 checks passed
[BUILD] Complete
```

Sensitive values must be redacted.

Avoid logging entire configuration files unless sanitized.

---

# 35. Diagnostic Bundle

Later releases may provide:

```text
Export Diagnostic Bundle
```

Include:

- Build Manager version
- build version
- Kodi version
- detected platform
- operation plan
- validation results
- sanitized Build Manager log
- relevant sanitized Kodi log excerpts

Never include authentication secrets.

The sanitization lessons from Backup Pro should be applied from the beginning.

---

# 36. UI Strategy

Keep the UI deliberately simple.

Initial menu:

```text
Build Manager

Install Build
Update / Repair Build
Build Status
Settings
```

Profile selection:

```text
Select Device Profile

Apple TV — Bonus Room
Apple TV — Family Room
Nvidia Shield Pro
Fire TV
MacBook
```

Do not spend early development effort creating a highly graphical interface.

Functionality and reliability come first.

---

# 37. Phase Plan

## Phase 0 — Research / Prototype

Goal:

Prove the important assumptions before building substantial infrastructure.

Tasks:

1. Inspect portable Kodi configuration.
2. Test Red Light `addon_data`.
3. Test account authorization portability.
4. Determine AF3 configuration subset.
5. Identify platform-specific differences.
6. Decide manifest schema.
7. Create disposable Build Manager test environment.

Exit criteria:

We know which state is safe and useful to provision.

---

## Phase 1 — Core Engine

Implement:

- manifest parser
- profile merging
- platform detection
- state inspector
- desired-state representation
- operation planner

No significant Kodi mutation initially.

Example output:

```text
Desired:
AF3 installed
Red Light installed
POV disabled

Current:
AF3 installed
Red Light missing
POV enabled

Plan:
INSTALL Red Light
DISABLE POV
```

Exit criteria:

Planning logic is deterministic and thoroughly unit tested.

---

## Phase 2 — Add-on Provisioning

Implement:

- repository detection
- repository installation
- add-on installation
- add-on enable/disable
- dependency closure
- validation

Exit criteria:

A disposable Kodi profile can be provisioned with the desired add-on set.

---

## Phase 3 — Configuration Deployment

Implement:

- common configuration
- platform overlays
- device overlays
- structured settings merge
- managed-file policy

Exit criteria:

A clean Kodi profile receives the intended configuration without overwriting unrelated state.

---

## Phase 4 — Skin Provisioning

Implement:

- AF3 installation
- activation
- skin confirmation handling
- configuration application
- rebuild/reload
- verification

Reuse Backup Pro knowledge.

Exit criteria:

Fresh Kodi reliably ends in AF3 with the expected managed configuration.

---

## Phase 5 — Restart / Resume

Implement:

- operation restart requirements
- persistent transaction state
- Kodi restart orchestration
- automatic continuation
- failure recovery

Exit criteria:

Installations requiring restart complete reliably without manual state recovery.

---

## Phase 6 — Personal Authentication

Investigate and implement safe portable authentication.

Per service:

```text
Test
Document
Classify
Automate if safe
Prompt if not
```

Exit criteria:

Build Manager automatically restores safe portable credentials and clearly identifies services needing manual authorization.

---

## Phase 7 — Update / Repair

Implement:

- installed build version
- drift detection
- update planning
- repair mode
- changed-setting reconciliation

Exit criteria:

Existing installations can be moved from one build version to another without reinstalling everything.

---

## Phase 8 — Cross-Platform Hardening

Validate:

- macOS
- Apple TV
- Shield
- Firestick

Document differences and add platform abstractions where necessary.

Exit criteria:

The same build definition can produce known-good installations on all supported platforms.

---

## Phase 9 — Release 1.0

Requirements:

- reliable fresh install
- reliable reconciliation
- reliable skin setup
- supported device profiles
- safe auth handling
- useful diagnostics
- clean repository packaging
- complete documentation
- full test suite passing

---

# 38. Initial Development Backlog

Recommended first tasks, in order:

### BM-001
Create project skeleton for `script.build.manager`.

### BM-002
Create manifest schema v1.

### BM-003
Implement manifest validation/parser.

### BM-004
Implement profile inheritance/overrides.

### BM-005
Implement Kodi/platform state inspector.

### BM-006
Create desired-state model.

### BM-007
Implement operation planner.

### BM-008
Add unit tests for reconciliation planning.

### BM-009
Adapt/create disposable Kodi test harness.

### BM-010
Implement repository detection/install.

### BM-011
Implement add-on detection/install.

### BM-012
Implement dependency closure.

### BM-013
Implement enable/disable reconciliation.

### BM-014
Implement post-operation validation.

### BM-015
Prototype configuration deployment.

### BM-016
Research Red Light configuration portability.

### BM-017
Research account/token portability.

### BM-018
Implement AF3 provisioning.

### BM-019
Implement restart requirement aggregation.

### BM-020A1 (current prerequisite)
Complete the executable action-ownership prerequisites for reconciliation:

- managed add-on states are `enabled` and `disabled`; an omitted add-on is
  unmanaged, and `absent` is rejected because unattended add-on removal is not
  supported by Kodi's public API;
- a target install owns its required dependency preflight and reconciliation
  through `DependencyAwareInstaller`, returning one nested aggregate result;
- explicit desired-disabled required dependencies fail before mutation; and
- nested `AddonInstallResult.restart_requirement` values propagate through
  `DependencyAction`, `DependencyResult`, and the enclosing install result.

### BM-020A (production reconciliation executor)
Implement the callable production orchestration boundary in
`resources/lib/build_manager.py`:

- accept only a serializable manifest/device request;
- load, inspect read-only, resolve, preflight, plan, execute through the
  existing owners, and aggregate typed action/restart results;
- fingerprint normalized resolved desired state without current or private
  values; and
- fail closed on unknown actions, preflight errors, and the first failed
  execution action while preserving earlier results.

BM-020A does not restart Kodi, persist transactions, resume after restart,
manage session identity, handle restart loops, or acquire a process-wide lock.
Those remain BM-020B/C scope.

### BM-020
Implement restart/resume state.

That is enough backlog to start development without designing the entire future product prematurely.

---

# 39. Release Strategy

Early versions:

```text
0.1.x architecture/prototype
0.2.x addon provisioning
0.3.x configuration
0.4.x AF3
0.5.x restart/reconciliation
0.6.x device profiles
0.7.x authentication
0.8.x cross-platform hardening
0.9.x release candidate
1.0.0 stable personal release
```

Actual numbering may compress if development progresses cleanly.

---

# 40. eengert Repository Publishing

Build Manager should ultimately be distributed through Eric's Kodi repository like other add-ons.

Typical user flow:

```text
Install eengert repository
      ↓
Program Add-ons
      ↓
Build Manager
      ↓
Install
```

The repository package should contain only the Build Manager add-on itself and public/non-secret assets.

Private credentials must not be distributed through the public repository.

---

# 41. Build Data Location

Keep build-definition location flexible.

Possible sources:

### Embedded

Simple initially.

```text
resources/builds/eric-main.json
```

### Remote

Later:

```text
eengert-hosted manifest
```

Benefits:

Build definitions can change without releasing Build Manager.

Recommended progression:

```text
MVP → embedded manifest
Later → remote versioned manifest
```

Do not introduce network dependency before it provides real value.

---

# 42. Failure Model

Each operation should report one of:

```text
SUCCESS
SKIPPED
WARNING
FAILED
```

A warning should not automatically make the entire build fail.

Example:

```text
✓ 26 operations successful
⚠ Trakt requires manual authorization
✓ AF3 active
✓ Build configuration verified

Build installed successfully with 1 authorization pending.
```

Differentiate configuration incompleteness from actual installation failure.

---

# 43. Transaction Philosophy

Build Manager does not initially need Backup Pro-level rollback.

Instead:

1. Calculate changes before applying.
2. Make small deterministic operations.
3. Validate after operations.
4. Persist progress.
5. Allow Repair to reconcile partial results.

This is safer and simpler than attempting a universal rollback system.

Backup Pro already exists if a user wants to capture their Kodi state before making major changes.

---

# 44. Backup Pro Integration Opportunity

A later optional feature could be:

```text
Create safety backup before Build Manager update
```

If Backup Pro is installed:

```text
Build Manager detects Backup Pro
→ optionally invokes/coordinates backup
→ proceeds with update
```

This should remain optional.

Build Manager must not require Backup Pro.

---

# 45. Definition of Done for Any Task

A development task is complete only when:

- implementation is finished
- existing tests pass
- new relevant tests are added
- disposable profile validation succeeds where appropriate
- no unrelated files changed
- logs contain no secrets
- documentation is updated if behavior changed
- agent provides concise handoff
- supervisor accepts the result

---

# 46. Definition of Done for MVP

The MVP is successful when Eric can:

1. Start with a fresh disposable Kodi installation.
2. Install Build Manager.
3. Select a device profile.
4. Run Install.
5. Have expected repositories installed.
6. Have the desired add-on superset installed.
7. Have dependencies correctly enabled.
8. Have unwanted profile-specific add-ons disabled.
9. Have AF3 installed and activated.
10. Have portable configuration applied.
11. Restart Kodi where required.
12. Run validation.
13. Receive a truthful success/failure result.

Manual authorization of some external services is acceptable for the MVP.

---

# 47. Scope-Control Rule

Before accepting a new feature, ask:

> Does this materially reduce the effort of configuring or maintaining Eric's Kodi devices?

If not, defer it.

Examples likely worth doing:

- device profiles
- repair
- add-on reconciliation
- auth portability
- build updates

Examples probably not worth doing initially:

- theme marketplace
- graphical build designer
- public build hosting
- multi-user support
- fleet web dashboard
- remote Kodi control center
- community manifest ecosystem

This rule is important to keep Build Manager significantly smaller than Backup Pro.

---

# 48. Expected Development Character

Backup Pro required solving:

```text
arbitrary state
+ backup consistency
+ restore consistency
+ rollback
+ verification
+ skin state
+ dependencies
+ remote storage
+ failure recovery
```

Build Manager works from controlled desired state:

```text
known manifest
+ known configuration
+ known profiles
→ deterministic provisioning
```

Therefore the expected development difficulty should be substantially lower than Backup Pro unless scope expands significantly.

The hardest likely areas are:

1. Kodi restart/resume behavior
2. AF3 managed configuration
3. portable authentication
4. platform-specific differences
5. avoiding accidental overwrites of device-local state

---

# 49. Recommended First Milestone

Do **not** begin by trying to install the whole build.

The first engineering milestone should be:

> Given a manifest and a disposable Kodi installation, Build Manager can inspect actual Kodi state and produce a correct, deterministic, non-destructive installation plan.

Example:

```text
BUILD MANAGER

Profile: Shield

Required changes:

INSTALL
  plugin.video.redlight

ENABLE
  script.module.foo

DISABLE
  plugin.video.bar

CONFIGURE
  skin.arctic.fuse.3

No changes have been made.
```

This gives us the architectural foundation before mutation is introduced.

Once the planner is trustworthy, execution becomes much safer.

---

# 50. Recommended Project Startup Sequence

### Step 1
Create the Build Manager repository/source skeleton.

### Step 2
Save this document as:

```text
BUILD_MANAGER_PROJECT_PLAN.md
```

### Step 3
Create:

```text
BUILD_MANAGER_SUPERVISOR_HANDOFF.md
AGENTS.md
CLAUDE.md
```

### Step 4
Have one strong reasoning agent review the architecture before substantial coding.

### Step 5
Assign BM-001 through BM-004 as small bounded implementation tasks.

### Step 6
Use the second agent to review manifest/profile semantics.

### Step 7
Develop the state inspector/planner before allowing Build Manager to modify Kodi.

### Step 8
Begin live Kodi mutation only after the planning layer is stable.

---

# 51. Overall Architectural Target

The desired final system is:

```text
                     eengert Kodi Repository
                              │
                              ▼
                    ┌──────────────────┐
                    │  Build Manager   │
                    │ script.build...  │
                    └────────┬─────────┘
                             │
                   Load desired build
                             │
                             ▼
                 ┌─────────────────────┐
                 │   Build Manifest    │
                 └──────────┬──────────┘
                            │
             ┌──────────────┴──────────────┐
             │                             │
       Common Config                 Device Profile
             │                             │
             └──────────────┬──────────────┘
                            ▼
                     Desired State
                            │
                     Compare against
                            │
                            ▼
                      Actual Kodi
                            │
                            ▼
                     Operation Plan
                            │
                            ▼
                        Execute
                            │
                            ▼
                        Verify
                            │
                            ▼
                  Known-Good Kodi Build
```

Build Manager should ultimately make the specific physical device almost irrelevant.

Eric defines what Kodi should look like.

Build Manager makes the device conform to that definition.
