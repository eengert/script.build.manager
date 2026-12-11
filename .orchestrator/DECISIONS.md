# Build Manager Settled Decisions

These decisions are considered settled unless new contradictory evidence appears. A future ChatGPT supervisor should not reopen them merely because a new chat lacks the original discussion.

## Current execution-mode override

**D-025 (2026-10-03) supersedes D-013 and the ai-supervisor/autonomy execution-mechanism portions of D-016 through D-023.** Those older entries remain below as historical design/decision evidence. Product architecture, safety boundaries, reviewed product facts, Test.app scope, no-push/no-release rules, and truthful-evidence requirements remain in force.

The active Build Manager workflow is manual ChatGPT -> Codex/Claude relay. ai-supervisor and Relay-v1 are retired to cold storage unless Eric explicitly resurrects them.

**D-026 (2026-10-04)** records the current manual endpoint architecture (Codex and Claude Agent Handoff endpoints, Antigravity retired) and the narrow standing authorization for the push that completes an explicitly requested agent switch.

## D-001 — Desired-state product, not backup/restore

Build Manager is declarative desired-state provisioning/reconciliation. It is not Backup Pro and does not clone arbitrary filesystem/profile snapshots.

## D-002 — Protected integration branch

`matrix` is the protected integration branch. Manual implementation happens on an explicitly named task branch/worktree and is reviewed as appropriate before matrix integration.

## D-003 — Exact frozen artifacts

Frozen software uses immutable exact ZIP artifacts identified by SHA-256. Installed add-on directories are not repackaged to manufacture missing frozen artifacts.

## D-004 — Explicit fallback for unavailable exact artifacts

An unavailable exact artifact is handled by explicit per-add-on fallback policy. Optional dependency edges do not imply that an installed managed node is automatically skippable.

The historical YouTube `7.4.4+unofficial.2` gap remains intentional; do not silently substitute another version.

## D-005 — Red Light private state is a structured resource

Red Light 2.6.8 private/auth state is managed through the `redlight.settings` structured private-resource adapter rather than ordinary settings-copy semantics.

Its required lifecycle is configure-before-activation, including hold/restart/initialization/apply/verify/release ordering.

BM-017F proved this lifecycle in a disposable environment and is complete.

## D-006 — Private overlay values never enter public artifacts/logs/chat

Only sanitized metadata/identity/fingerprints may be recorded. Actual private values remain protected outside Git/public manifests and are never printed in diagnostics or chat.

## D-007 — macOS live validation uses only the authorized portable Test.app

The authorized target is `/Applications/Kodi Build Manager Test.app`, launched
in portable mode with the mandatory `-p` flag. The durable default command is
`open -g "/Applications/Kodi Build Manager Test.app" --args -p`, which requests
background launch but does not guarantee unchanged foreground focus. Use the
tracked `tools/bm_test_app_window.swift` utility for foreground PID/window
inspection as specified in `AGENTS.md`. Do not hide/minimize Kodi to restore
focus. A specific validation task may explicitly require foreground activation.

Normal `/Applications/Kodi.app` and the normal profile under `~/Library/Application Support/Kodi` are prohibited for this validation.

## D-008 — Test.app authentication stays host-side

Coding agents and chat never receive the Kodi HTTP remote-control password or other Test.app credentials.

The former ai-supervisor Keychain-backed target/actions are historical implementations of this rule. In manual mode, use only a bounded host-side helper/mechanism that preserves the same credential isolation; if none is available for a required operation, stop and design/verify one rather than exposing credentials.

## D-009 — Kodi `Addons.ExecuteAddon` result `OK` is not product success

For BM-023A adapter runs, success/evidence comes from the fresh sanitized adapter result file and matching `adapter_mode`, not merely Kodi accepting `Addons.ExecuteAddon`.

## D-010 — Supported BM-023A recovery

Recovery uses only:

`FrozenInstallCoordinator.abandon(acknowledge_restore_failure=False)`

Do not manually delete frozen transaction state or lock files to recover.

## D-011 — AF3 activation is not the current BM-023A blocker

The latest meaningful live evidence proved Arctic Fuse 3 activation succeeded and reconciliation reached CONFIGURE. Do not reopen the historical SET_SKIN/Timers.xml theories without new evidence.

## D-012 — One bounded diagnostic attempt before code changes

For a specific reproduced live failure, first capture sanitized current evidence, then allow at most one bounded supported repair/retry that current state justifies. Verify its result and stop on failure or contradiction. Do not repeat the same operation or change code inside a diagnostic attempt.

## D-013 — Historical: ai-supervisor was the execution/control plane

This was the prior operating model and is superseded by D-025. It remains here only as historical context.

## D-014 — Human intervention should be discriminating, not busywork

Ask Eric promptly for a tiny manual observation when it is the fastest safe discriminator. Manual relay is intentional, but do not turn Eric into a shell operator for repetitive steps that a bounded Codex/Claude task can safely perform.

## D-015 — Conversation memory is helpful but not authoritative

Cross-project Kodi memory may inform investigation, but repository `.orchestrator` files and current Git/worktree state are the durable/authoritative Build Manager sources. Archived ai-supervisor state is historical evidence only.

## D-016 — Orchestrator execution is non-blocking and outcome-driven

Each active project has one explicit current outcome and exit evidence. Progress means a material product/candidate change or new acceptance evidence; worker count, planner activity, review/checkpoint count, framework commits, and continuation count are not success measures. The Orchestrator does not keep a ChatGPT response open merely to poll workers, and Eric is not the scheduler for predictable internal steps. Use one bounded outcome-level runway when safe and foreseeable; leave genuine human/safety/quota gates in place.

Ordinary design, implementation, testing, and review continue only while they materially advance the current outcome. At a genuine human/safety/quota gate, milestone completion, or unexpected ambiguity that makes the next safe step unknowable, return control.

## D-017 — Local autonomous continuation is policy-aware and fail-closed

Build Manager uses ai-supervisor's fresh read-only/offline continuation planner. The planner itself has no external authority, but a validated `continue` decision may reuse only the exact capabilities present in the current machine-local autonomy envelope. The Orchestrator must reconcile that live envelope before proposing a step; durable prose cannot add capabilities. A short preconditioned runway advances one outcome and promotes later steps only after exact prior success. Anything outside the envelope, malformed output, a genuine human choice, contradictory evidence, or the configured quota floor stops at a gate rather than expanding authority.

Generic `resume` must not blindly clear an autonomy gate. Quiet internal `review_required` gates are for Orchestrator reconciliation; genuine human/safety gates remain protected.

## D-018 — Quota and provider policy come from fresh runtime state

Quota floors, provider routing, and reset state are machine-local runtime policy. Reconcile their current values from authoritative live state before a control-plane decision; do not copy old percentages, reset dates, or provider overrides from handoff/history into stable guidance. Never switch providers or bypass a floor unless the live policy explicitly authorizes it.

## D-019 — Portable Test.app validation has standing authorization

Eric has explicitly authorized ongoing staging, testing, installation, configuration, JSON-RPC interaction, temporary adapter updates, restart/quit/relaunch, and other Build Manager validation work against `/Applications/Kodi Build Manager Test.app` and its portable data. These routine Test.app interactions are not human authorization gates and may be performed autonomously through the established safe control plane.

The standing authorization does not extend to `/Applications/Kodi.app`, the normal Kodi profile, real Apple TV/Shield devices, push/release, credential disclosure, unrelated network/LAN targets, destructive Git operations, or other production resources. Existing fail-closed state/identity checks remain mandatory.

## D-020 — User notifications mean user action or decision is actually required

Do not notify Eric for internal technical review, `review_required`, deterministic evidence reconciliation, malformed planner output, safety/LAN preflight blocks, reviewed-checkpoint mismatches, or other conditions that the Orchestrator/framework can inspect or resolve without his input. Those states remain fail-closed and visible in status/logs, but are quiet.

User-facing notifications are reserved for genuine interaction/decision boundaries: explicit questions requiring Eric's answer, a new permission/approval not already granted, quota decisions, a manual observation/action that cannot be automated, or an unrecoverable condition whose smallest next intervention must be performed by Eric. Autonomy must resolve deterministically checkable facts (including Git revision abbreviation equality) before considering a human gate.

## D-021 — ChatGPT controller turns are explicitly bounded

Build Manager uses ai-supervisor's controller-turn governor. Each post-onboarding interaction is classified as `direct-side-task` or `supervised-work`. Tiny file-side tasks must pass the exact-path side-task conflict check and return immediately after verification; substantive work is dispatched and launch-verified once. `CONTROLLER_YIELD` is the durable instruction to stop polling/broadening the ChatGPT turn and return control to Eric. Soft turn budgets do not revoke authority during safety-critical operations.

## D-022 — BM-023A host actions use a dedicated pinned action worktree

The fixed BM-023A validation actions execute from `/Users/eengert/Documents/Kodi/tools/ai-supervisor-bm023a-actions`, whose exact Git HEAD is pinned in machine-local action configuration. Framework `main` may advance independently; never weaken exact-HEAD/clean-worktree checks. Advance the trusted action pin only after risk-appropriate review and validation. A staging action must bind to an exact reviewed product candidate and matching expected adapter version; never build from a moving or dirty worker branch. The fixed `bm-test-app-relaunch` action may control only `/Applications/Kodi Build Manager Test.app` in portable `-p` mode, uses graceful termination only, and fails closed on ambiguous process identity.

## D-023 — Outcome-Driven Supervision is the default

Every project task must materially change the target product/candidate, produce missing acceptance evidence, or remove a demonstrated blocker to one. A repeated unchanged blocker is escalated once to the Orchestrator/controller layer; a second probe requires a materially different discriminating hypothesis. Framework work, independent review, and validation are admitted by concrete outcome impact and risk, not ceremony or sunk cost. See `.orchestrator/BOOTSTRAP.md` and `.orchestrator/WORKFLOW.md`.

## D-024 — macOS Beta Qualification is the current Build Manager milestone

The exact eight-item exit checklist and critical-path admission rule are in `BUILD_MANAGER_PROJECT_PLAN.md`. Nonessential orchestration/framework work is outside the Build Manager critical path.

## D-025 — Manual relay is the active execution model

As of 2026-10-03, Eric chose to finish Build Manager with the simpler manual workflow that preceded ai-supervisor:

`ChatGPT plans/supervises -> Eric runs a bounded Codex/Claude prompt -> Eric pastes the report back -> ChatGPT reviews/chooses the next step`.

Consequences:

- ai-supervisor is not a Build Manager prerequisite;
- the autonomous planner, queue/runway, controller-turn, provider-routing, quota-failover, checkpoint/provenance, trusted-action pinning, and Relay-v1 mechanisms are inactive unless Eric explicitly resurrects them;
- unfinished ai-supervisor framework/provenance work must not block Build Manager beta qualification;
- material product changes still receive proportionate independent review;
- ordinary Git identity/diff/review evidence is sufficient for the manual workflow;
- the existing product/device/security safety boundaries remain unchanged;
- normal Kodi and its normal profile remain prohibited;
- portable Test.app standing authorization remains, with each manual task explicitly bounded by its prompt;
- no push/release/destructive history rewrite without Eric's explicit authorization.

The ai-supervisor/Relay-v1 design is preserved in cold storage for possible later reuse rather than completed now.

## D-026 — Manual Codex/Claude Agent Handoff endpoints and switch authorization

As of 2026-10-04, Build Manager's manual working lanes are two Agent Handoff endpoints. This builds on D-025 and does not reopen it.

- **Endpoints.** Codex: worktree `/Users/eengert/Documents/Kodi/worktrees/script.build.manager-codex`, branch `agent/codex`. Claude: worktree `/Users/eengert/Documents/Kodi/worktrees/script.build.manager-claude`, branch `agent/claude`. They are manual working endpoints, not autonomous supervisor workers: nothing runs in them unless Eric launches Codex or Claude with a bounded prompt, and each prompt still names the exact worktree/branch it may use.
- **Agent Handoff is retained** (`/Users/eengert/Documents/Kodi/agent-handoff`, installed as `Agent Handoff.app`) as the supported mechanism for switching ownership between the two endpoints. Which agent is current is recorded by Agent Handoff and determined live with its read-only status check, not assumed from documents or chat memory.
- **Antigravity is retired** from Build Manager Agent Handoff and must not be recreated (worktree, branch endpoint, or configuration entry) unless Eric explicitly changes this decision.
- **ai-supervisor remains retired** and cold-stored (D-025).
- **`matrix` is the canonical guidance and protected integration lane.** Product candidate work continues in the endpoints; integrating that candidate into `matrix` is a separate deliberate decision. Endpoint copies of guidance are synchronized explicitly by path from `matrix` (path-level restore plus a local commit; see `.orchestrator/WORKFLOW.md`), never by merging `matrix` wholesale into the candidate branches, and `matrix` `.agent/**` is never copied.
- **Standing agent-switch publication authorization.** When Eric explicitly tells the Build Manager Supervisor to switch from one configured agent to another, that request also authorizes Agent Handoff to perform the normal publication push of the target (incoming) agent branch that is required to complete that specific handoff. The authorization covers only that push, for only that requested switch. It does not authorize any unrelated push, any push of `matrix`, any release, any force-push, any history rewrite, or any push not required to complete the requested switch. A handoff Eric has not explicitly requested is not covered. This is the only standing exception to D-025's no-push rule.

## D-027 — Complete frontend is required for product beta readiness (2026-10-06)

Eric approved the UI design at `.qualification-evidence/ui-design-20261006T113406Z/UI_DESIGN.md`, subject to the adopted completion/library/help/status/visual-review amendments. The authoritative milestone now has eight exit items. Criteria 1-7 and their accepted backend evidence remain unchanged; item 8 requires complete user-facing workflow implementation and manual qualification in portable Test.app. Backend qualification alone does not satisfy product beta readiness.

Normal/live Mac Kodi and Shield testing begins only after item 8 is accepted. Acceptance of item 8 does not itself authorize live access: a subsequent task must explicitly name the target and permitted actions.

BM-UI-001 must pass focused tests and interactive Test.app validation, then STOP for Eric/ChatGPT visual UX review before the presentation foundation is used for remaining major workflows. Adopt persistent unacknowledged terminal results, one internal Build Library with a separate Build Transfer Folder, contextual navigation-only Help, and consistent success/exception/incomplete/warning/blocked/validation-failure/NEEDS_ATTENTION semantics. These reuse Backup Pro principles without copying its UI.

## D-028 — Kodi application-bundled add-ons are platform-provided requirements (2026-10-09)

Kodi application-bundled add-ons proven through Build Manager's trusted application-root authority are platform-provided requirements. They are not Build Manager-managed software. Capture records their observed identity, version, type, observed enabled/usable condition, and dependency metadata without acquiring, importing, or manufacturing a ZIP artifact. The captured platform version is source observation and fingerprint evidence. It is not an exact target install requirement and is not an implicit minimum. The platform target requirement is the strictest actual minimum carried by the incoming dependency edges of the frozen graph, compared with fail-closed strict version rules.

Target verification must prove, before meaningful mutation and again before successful completion: trusted application origin; presence; supported, enabled, usable and unbroken state; identity and type coherence; dependency-version compatibility; and a compatible required dependency closure read from the target's own trusted metadata. Unsupported, missing, home-shadowed, broken, disabled, unreadable, version-unknown, or otherwise unverifiable required platform components block execution.

Build Manager never downloads, installs, replaces, downgrades, enables, disables, offers repository fallback for, or offers Skip for a platform-provided node. Platform nodes remain real vertices of the frozen dependency graph: their outgoing edges, cycles and missing managed children are validated, and their managed children remain ordinary exact-artifact nodes.

D-003 continues to govern Build Manager-managed exact-artifact software. Platform-provided requirements are not BM-managed payloads. They do not create a source-tree packaging provenance class, and locally packaging official Kodi source into a substitute artifact is not a permitted route.

The frozen manifest carries this meaning as schema version 2, emitted only when a platform-provided node is present. Schema version 1 keeps its exact prior meaning and fingerprints and cannot represent a platform-provided node. Presentation of platform rows is a separate follow-up and does not change this policy.


## D-029 — Advanced interrupted-Create recovery is post-beta (2026-10-13)

Eric removed advanced Create failure recovery from initial macOS beta prerequisites. The beta still requires an ordinary supported Create Build UI workflow, safe failure with no BM-caused loss of existing user data, honest failure/status presentation, and the already-required Install/Update/Repair restart/resume and recovery evidence. No private/Red Light Create path may silently use unproven external-operation exclusion or restart proof.

The post-beta recovery goal can be a **known safe Kodi state** rather than exact restoration of every pre-failure setting. Prefer a truthful diagnostic of the last confirmed operation phase, incomplete or uncertain work, and safe manual steps; do not invent observations, delete held transaction evidence, disclose private values, or present an unknown state as restored. More sophisticated durable failure reporting and automatic Create recovery are not initial-beta gates.

The independently accepted offline BM reservation and synthetic macOS witness are preserved as research, not runtime authority. Production protected Create admission remains NO-GO on supported Kodi mechanisms for external operation exclusion; do not weaken the fail-closed competing_operation() and verify_restart() contracts, P5, D2 Option A, or existing activation holds. This decision does not authorize normal Kodi/device access, a push, release, or integration to matrix. Consult BUILD_MANAGER_PROJECT_PLAN.md for the exact amended eight-item beta exit checklist.

## D-030 — Live restart/resume demonstrations for Install, Update and Repair are post-beta (2026-10-16)

Eric approved deferring live native end-to-end restart/resume demonstrations for supported Install, Update and Repair operations when they require a genuine Kodi process restart. The qualification state for each such lifecycle must be reported exactly as **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA**. These restart-producing demonstrations are not initial-beta exit prerequisites and, while deferred, must never be reported as tested, PASS, complete, operationally qualified, or proven through native Test.app execution. The deferral does not apply to ordinary non-restart Install, Update or Repair operations; their supported native workflows and truthful results and errors remain initial-beta requirements. Offline or synthetic evidence must not be presented as live qualification.

Explicit approval record: On October 16, 2026, in Eric's ChatGPT Supervisor conversation, the Supervisor asked, "Do you explicitly approve deferring live native restart/resume testing for restart-producing Install, Update, and Repair operations until post-beta?" Eric replied verbatim, "Yes, I approve all three operations being deferred". This explicit confirmation authorizes deferring only the live restart/resume demonstrations for restart-producing supported Install, Update and Repair operations described above.

This changes beta acceptance scope only for live native demonstrations of restart-producing Install, Update and Repair operations. The existing restart/resume implementation, automated coverage, offline validation requirements, accepted offline validation evidence, and runtime safety safeguards remain unchanged. Initial beta still requires the existing implementation and accepted offline evidence, plus all existing fail-closed behavior and protections. A broken supported operation or discovered safety defect remains an initial-beta blocker. A restart-required path must not be bypassed to satisfy qualification or falsely marked successful. Only the live native restart/resume demonstrations for those restart-producing operations are deferred.

D-030 supersedes D-029's earlier initial-beta requirement only to the extent that it required live native restart/resume demonstrations for supported Install, Update or Repair operations that require a genuine Kodi process restart. All other required Install/Update/Repair evidence remains in scope. D-029 remains in force for protected Create restrictions, including the prohibition on weakening `competing_operation()`, `verify_restart()`, P5, D2 Option A, or existing activation holds.

After beta, the deferred obligation is to validate each applicable genuine product-supported restart-producing lifecycle through its native Install, Update or Repair path, as applicable, including a durable transaction, complete Kodi process exit, portable relaunch, startup continuation, private verification and activation safeguards, hold release, truthful validation, final association/status, and finalization. Do not invent successful completion or restored state. No synthetic restart evidence may substitute for that lifecycle. The prospective runtime preconditions and STOP conditions in `docs/ITEM8_AUTHORED_FIXTURE.md` remain mandatory for any separately authorized future live use; they do not reinstate these deferred demonstrations as initial-beta prerequisites. This decision authorizes no Test.app/runtime operation, normal Kodi or household-device access, repository publication, push, release, or integration to protected `matrix`. The documentation change requires independent review and a separate deliberate integration decision before promotion to `matrix`.

## D-031 — Narrow BM-023A adapter version 0.0.17 exception for the xbmc.metadata diagnostic (2026-11-14)

The 2026-11-14 manual relay task authorized one bounded exception to the BM-023A diagnostic-version freeze in `BUILD_MANAGER_PROJECT_PLAN.md` (the freeze sentence at line 79). The BM-023A adapter version advances from `0.0.16` to `0.0.17` in authoritative source (`tools/bm023a_adapter_support.py`) and packaging metadata (`tools/bm023a_adapter/addon.xml.in`).

Justification: on 2026-11-13 the A15 native Create returned 32730. The selected public root requires `xbmc.metadata`. Current production verification refuses it. The existing `0.0.16` adapter cannot collect the native evidence needed to evaluate safe support. The fixed `xbmc_metadata_observe` diagnostic (commit `1f025cf`) has independent source-security review PASS. That review did not establish native functionality or production support for `xbmc.metadata`.

Scope: this exception covers only the version advance for this diagnostic-only beta blocker, the version-dependent source and packaging metadata, and the active tests and helper gates that must match the current version. The helper's exact-version branches in `tools/bm_test_app.py` (candidate build argument, `PLATFORM_SOURCE_BINDING` expectation and driver version checks) now match `0.0.17`, so the platform source binding stays required for the new adapter. Historical `0.0.16` evidence and `.agent` histories are preserved unchanged.

It does not authorize general observability work, new diagnostic modes, production `xbmc.metadata` support, allowlist changes or production trust changes. The general version freeze remains in force for every other diagnostic, cleanup, ergonomics or theory change. No staging, adapter installation, Test.app launch, GUI/RPC, Create, Install, Update or Repair was performed under this decision.

## D-032 — Pinned xbmc.metadata passive support and practical A15 preservation criteria (2026-11-15)

Eric approved two bounded changes for practical personal beta readiness. This decision accepts neither Item 8, A15 nor any native lifecycle, and it changes no accepted safety mechanism.

**1. Pinned xbmc.metadata passive support.** Commit `7f83134` adds `xbmc.metadata` 2.1.0, ABI 1.0, descriptor SHA-256 `95082198599c695a91d2aefb072f0457e9ffd5eb3f2dc1587fa58159750db1b6`, build `20251031-a3a448d26b`, to the existing trusted passive-builtin mechanism (`_PASSIVE_BUILTINS`) beside `xbmc.core`, `xbmc.gui` and `kodi.resource`. The pin keeps the exact build, descriptor, version and ABI checks, home-shadow exclusion, enabled-state and constructor verification, freshness rechecks, source binding and fail-closed refusal on every mismatch. A mandatory `xbmc.core` dependency is required in capture and admission. No general scraper allowlist is created, and no other provider is weakened. The diagnostic adapter, its platform identities and the D-031 version freeze are unchanged.

**Limited passive compatibility standard.** Passive registration proves registration, enabled state, identity, origin, build, descriptor bytes and the declared dependency closure. It does not prove independent functional usability of any scraper extension point or any Python API. The observed type `unknown` and the JSON-RPC omission are expected. Excerpts of Kodi source at revision `a3a448d26b`, fetched for this review and not byte-verified, show three things. `CAddonInfoBuilder::ParseXML` derives a type only from `<extension point=...>` children and never reads `<extension-point>`, and xbmc.metadata declares only extension points, so its type falls back to UNKNOWN. `CAddonsOperations` removes UNKNOWN-typed add-ons from listings and rejects them in `GetAddonDetails`. `CAddonMgr::GetAddon` returns enabled UNKNOWN-typed installs, which is the path the pinned read uses. The descriptor fixture was copied read-only from the bundled Test.app add-on and matches the pinned digest. No application was launched.

**2. Practical A15 preservation criteria.** Beta acceptance of preservation is judged by the practical contract in `docs/A15_NATIVE_PRESERVATION_RUNBOOK.md` ("Practical beta preservation contract (D-032)"), not by whole-session byte equality. The contract covers nine scopes: saved builds and library; artifacts and associations; configuration and meaningful settings; supported add-on resources and private settings; relevant databases; unmanaged add-ons and unrelated configuration; transaction and recovery safety; source installation during capture; and receiving installation during application. It accepts only two closed ordinary-maintenance classes, the uptime counter and texture cache metadata, and only through a reviewed in-memory comparator. That comparator is defined but not implemented. The contract defines PASS, FAIL and INCONCLUSIVE with their evidence requirements. The N6 strict comparison and its results are retained unchanged and are never rewritten. Unwitnessed scopes are reported as limitations and are not silently excluded.

**Retained strict requirements.** Transaction, recovery, activation-hold, `competing_operation()`, `verify_restart()`, P5, D2 Option A, the D-028 platform-authority rules, D-029, D-030 and D-031 are unchanged. Exact identity, credential isolation, private-value protection and truthful failure reporting remain required.

**Personal beta versus public-product qualification.** D-032 supports Eric's personal beta readiness. It does not establish broad public-product qualification. Whole-profile preservation, complete Addons33 and unmanaged add-on verification, full writer attribution, the D-030 deferred lifecycles, Eengert Repository publication and macOS beta acceptance remain separate and open.

**Independent review and native evidence.** The production change `7f83134` and this documentation change require independent review before any promotion to `matrix`. The accepted 2026-11-14 native observation binds to candidate `b71b408` and does not cover `7f83134`. A representative native Create to Install to Verify run on the exact reviewed candidate is therefore required before xbmc.metadata support is relied on in any qualification claim. A practical A15 verdict requires the reviewed comparator, a separate authorized scenario, sealed native evidence and independent review of that evidence.

This decision authorizes no Test.app launch or staging, no native workflow, no normal Kodi or household-device access, no push, merge, release or integration to `matrix`, and no change to accepted evidence.

**D-032 clarification (2026-11-17): M2 sizes-row lifecycle authorization (additive; the D-032 text above is unchanged).** The M2 wording of D-032 names texture and sizes values and "cache row creation and eviction", but it does not explicitly name sizes-row creation or eviction. Eric has now explicitly approved the two maintenance classes `M2_CACHE_SIZES_CREATE` and `M2_CACHE_SIZES_EVICT`, subject to this restriction: sizes-row creation or eviction is ordinary M2 cache maintenance **only when its parent texture row is created or evicted in the same comparison**. Sizes rows added or removed beneath a retained texture row remain MEANINGFUL. M2 is not extended to any other rows, fields, relationships or lifecycle behavior. This clarification authorizes no native run, no comparator integration into a driver and no qualification-gate change.

**D-032 clarification (2026-11-17): retention of offline evidence wiring (additive; the D-032 text and the M2 clarification above are unchanged).** Eric explicitly approved retaining the offline wiring implemented in commit `a4509a5`, subject to the corrections recorded here. Approved scope: the same-session, in-memory comparison of the five projections by `AcquisitionSession.finish()`; sanitized per-file classifications with closed class names and integer counts; validation of that block in A15 evidence by the driver, with the strict gate, `state`, `reason` and per-file statuses unchanged; and the practical verdict remaining `NOT_DECIDED`. Correction approved with this retention: the driver's practical validator accepts a maintenance class only on the file it belongs to. `M1_UPTIME` is valid on guisettings only, the approved M2 classes on Textures13 only, and no maintenance class on Addons33, the Estuary settings or the keyboard settings. A cross-file or otherwise malformed block refuses the finish. This explicitly supersedes only the restriction against comparator integration into a driver stated in the M2 clarification above. It does not authorize native execution, any practical PASS, any weakening of the strict N6 gates, publication, or integration to `matrix`. The M2 sizes-row authorization above is preserved unchanged.

**D-032 clarification (2026-11-19): Addons33 byte-identity witness for the Create-conflict scenario (additive; the D-032 text and the 2026-11-17 clarifications above are unchanged).** Eric explicitly approved a scenario-specific S5 database witness for the single scenario of the 2026-11-18 runbook addendum (Create `BM-ITEM8-INSTALL-20261015` 1.0.0, root `metadata.generic.albums` 1.0.20, private capture off, expected terminal 32733). Approved rules: (1) matching SHA-256 digests and equal lengths of the validated Addons33 snapshots at the begin and after boundaries are strong evidence of byte identity at those two boundaries; (2) different bytes are UNVERIFIED, not FAIL, and are not assumed to mean lost content; (3) missing, unstable or uncertain snapshots are UNVERIFIED; (4) there is no Addons33 maintenance class; (5) strict N6 comparisons are unchanged; (6) nothing is assumed about writes between the boundaries; (7) no practical PASS and no native acceptance follow. The offline implementation fingerprints the bytes the acquisition session has already admitted, keeps only a private in-memory fingerprint, and exports only the closed status `BYTES_IDENTICAL`, `BYTES_DIFFERENT` or `UNVERIFIED` as `after.addons33_bytes`, with no digest, length or content. The driver validates that block; the precondition assessment validates it and refines only the reason of the `S5_DATABASE` limitation, which stays `UNVERIFIED` because the assessment has no authenticated scenario context. The independent adjudication for the approved scenario, not the assessment, may rely on `BYTES_IDENTICAL` as the S5 other-Addons33 witness. S4, S6, S8, S9 and the other open scopes stay unresolved. This authorizes no native execution, no practical PASS, no qualification, no beta acceptance, no publication and no integration to `matrix`. The earlier standalone logical Addons33 witness (`tools/bm_addons33_content.py`, commits `551da1f` and `1a06320`) never received a PASS, is not wired and is kept unchanged as history. Details are in section G of the A15 runbook's dated addenda.

**D-032 clarification (2026-11-19): S6 BM-attributable disposition for the Create-conflict scenario (additive; the D-032 text and every earlier clarification above are unchanged).** Eric explicitly approved option D1 on 2026-11-19: a scenario-specific, BM-attributable S6 standard for the single scenario of the 2026-11-18 runbook addendum (Create `BM-ITEM8-INSTALL-20261015` 1.0.0, root `metadata.generic.albums` 1.0.20, private capture off, expected terminal 32733). This is an explicit, narrow relaxation of the Kodi-inclusive S6 PASS requirement recorded in that addendum (its S6 row, P8 and condition 5). It is not proof of complete S6 preservation. Approved terms: (1) for this scenario only, the S6 practical PASS basis concerns changes attributable to the authorized Build Manager operation, including its reasonably traceable direct and indirect effects; (2) reviewed evidence must establish that the reachable operation cannot modify unmanaged add-on directories, their data or settings, or unrelated configuration; (3) ambient Kodi and third-party add-on activity is not verified for preservation and is explicitly outside this narrow S6 PASS claim; (4) an established BM-caused unrelated mutation remains subject to the existing FAIL rules; (5) ambiguous attribution that could conceal a BM-caused modification remains INCONCLUSIVE; (6) neither rejection code 32733 nor the absence of a direct BM write call proves preservation; (7) no S6 maintenance class is created, and no broad S6 exclusion or general relaxation applies to Install, Update, Repair or any other scenario. Nothing else is relaxed: S1 to S5, S7 to S9, strict N6, the practical classification, the closed maintenance classes and the FAIL criteria are unchanged. S6 is not marked MET by this decision: no native result exists, and the disposition applies to a future run only after an independent review accepts the reachable write-set proof and the run's ledger entry described in the runbook's 2026-11-19 addendum. This authorizes no native execution, no practical PASS, no qualification, no beta acceptance, no publication and no integration to `matrix`. The earlier Kodi-inclusive wording is retained as history. Details are in the runbook's dated addendum of 2026-11-19.

## D-033 — Controlled local capture as the last-resort artifact acquisition step (2026-11-16)

Eric approved a narrowly controlled exception to the last sentence of D-003 ("Installed add-on directories are not repackaged to manufacture missing frozen artifacts"). The D-003 text above is preserved as history. **D-033 supersedes only that sentence, and only for the case defined here.** D-003's immutable SHA-256 artifacts, D-004's explicit per-add-on fallback principle, the "no silent version substitution" rule and the D-028 platform-provided rule (no ZIP is ever manufactured for a Kodi-bundled add-on, and local packaging of official Kodi source stays forbidden) are unchanged.

**Acquisition order (final).** (1) A verified ArtifactStore ZIP for the exact ID and version. (2) An exact original package-cache ZIP. (3) The exact original ZIP from the official repository, via the accepted provider. (4) Only when step 3 has proven the exact original is unavailable, and only for an add-on the user has approved individually, a controlled package of the installed add-on's own files. Step 4 is a fallback, not a normal method.

**Trigger.** Step 4 is reachable only through `RepositoryArtifactUnlisted`: the checksum-verified official index was read and does not list the exact ID and version. Checksum or size mismatch, changed installed content, an unsafe or unreadable installed tree, TLS or network failure, DNS or address refusal, a malformed or ambiguous index, a listed archive that cannot be fetched, and every other integrity refusal never fall back. The user must approve each add-on separately in Create; nothing is captured locally without that approval, and an add-on the user declines leaves the build incomplete.

**Package rules.** Exact installed ID and version only; never a platform-provided add-on. The scan reuses the trusted add-ons root, no-follow traversal, bounded reads, per-file identity and the freshness stamps; the packaged bytes are read once and the whole tree must be identical on a second scan. The ZIP is deterministic, bounded to 64 MiB and written through the existing SHA-256 ArtifactStore. Included: every distributable file, including Python source. Dropped and counted: regenerable `__pycache__` bytecode whose source ships, `.DS_Store`, `Thumbs.db`, `*.log`. Refused: any symlink or special file, unsafe names, sourceless or loose bytecode, native binaries or libraries and any add-on that declares a platform other than `all` or `library_*` entries (compatibility cannot be established), private or local-state content (`addon_data`/`userdata`/VCS directories, a root `settings.xml`, databases, keys, credential-like data files). `userdata` and `addon_data` are never put in a software ZIP; configuration and private-resource capture remain separate.

**Provenance.** The artifact is stored with source `installed_local_capture` and is never described as an original or repository-verified archive. Create shows a per-add-on consent dialog and reports how many saved add-ons are local copies. Local copies are claimed to be neither original nor portable beyond their checked content.

D-033 authorises no Test.app launch, Kodi or device access, push, merge or release. Native qualification of this step is a separate task after independent review.

## D-034 — Native Red Light settings restoration is a mandatory initial-beta qualification result (2026-11-24)

Eric explicitly decided on November 24, 2026 that Red Light 2.6.8 settings restoration (the structured private resource `redlight.settings`, adapter `redlight.sqlite.settings.v1`) must be tested and demonstrated natively before the initial macOS beta is accepted.

**Scope.** This is a narrow, additive exception to D-030 for this one scenario only. D-030's deferral of live native restart/resume demonstrations for restart-producing Install, Update and Repair operations is unchanged and still applies to every other such path; it is not widened and not removed. D-029, D-032 and D-033 are unchanged.

**Requirement.** Complete Red Light restoration must be shown by a native Test.app result. A successful offline fixture transfer, a synthetic or unit-level restart, or an isolated dummy-setting check does not by itself establish it. The result is reported only as PASS, FAIL or INCONCLUSIVE, truthfully, and never inferred from offline evidence.

**Required native evidence.** (1) The exact reviewed Red Light package and the exact reviewed Build Manager candidate, by identity. (2) A fresh isolated disposable Test.app profile, with the original AF3 portable profile preserved. (3) The supported native Install/restore workflow, not a harness or hand-written substitute. (4) The intended Red Light settings applied correctly. (5) The real Kodi restart and relaunch the supported lifecycle requires, with correct continuation. (6) Private settings verified without disclosure of any private value. (7) Correct activation, hold and final state. (8) No unrelated configuration damage. (9) The original AF3 profile restored and independently verified against its pre-run identity and an independent backup. (10) Retention of uncertain or failed evidence.

**Preserved safety requirements.** Exact-candidate and source admission, the no-network and sandbox requirements, the router and LAN exposure controls, fake or non-functional values only (no real Red Light credentials or account data), no normal Kodi or household-device access, and the protected-state rules (P5, D2 Option A, activation holds, `competing_operation()`, `verify_restart()`) all remain. Offline staging, the sandbox launcher and any profile tooling are preparation, not qualification.

**Status.** Nothing is qualified by this decision. The offline transfer utility passed independent review at `9d8c552`; the sandbox launcher at `9f11d46` is PARTIAL, production-blocked and not independently accepted. This decision authorizes no Test.app launch, profile change, fixture staging, network change, real-device access, push, merge, release or Agent Handoff; each native step needs its own explicit authorization.

## D-035 — Initial personal macOS beta accepted; publication to the Eengert Repository approved (2026-12-08)

Eric explicitly approved, on December 8, 2026, (1) acceptance of the eight beta exit criteria within the **initial personal macOS beta scope**, with the named limitations below, and (2) publication of Build Manager 0.1.0 to the public Eengert Repository (distribution push only).

**Accepted candidate.** Frozen product `73cf24d8074715660f9485ab749b0dd3e1f289bd` (tree `0137c57eda57fd6b5a889fa7ae03fb13e0c62ac1`), version 0.1.0, package SHA-256 `259c4c92d6d8020e58935018d4bd9969f9dc91d4d066ab8b84e97f744a34e5b9` (91 members, with `LICENSE.txt`).

**Deferred, not passed.** (a) Formal A15 / D-032 practical preservation qualification: strict inventories and phase differences were recorded, no reviewed comparator ran and no A15 or practical-preservation PASS is claimed. (b) Native artifact-decision and blocked-missing-package coverage on the final package. (c) Native Needs Attention coverage on the final package. These rest on earlier native evidence (older candidates) and offline coverage only. D-029 and D-030 are unchanged: advanced interrupted-Create recovery and live restart/resume demonstrations other than the D-034 Red Light scenario remain post-beta.

**Unchanged.** All runtime safety requirements (admission, sandbox, no-network, P5 / D2 Option A, activation holds, `competing_operation()`, `verify_restart()`) remain. This decision authorizes the Eengert Repository distribution push only: no Build Manager source-repository push, Agent Handoff, `matrix` integration, normal Kodi or household-device access, or other publication. A native install check from the published repository remains outstanding.

## D-036 — Initial personal macOS beta qualification closed (2026-12-08)

Eric approved acceptance of the combined distribution evidence in place of a separate native HTTPS install test. **Initial personal macOS beta qualification: ACCEPTED.**

**Published.** Build Manager 0.1.0 (frozen product `73cf24d8074715660f9485ab749b0dd3e1f289bd`, package SHA-256 `259c4c92d6d8020e58935018d4bd9969f9dc91d4d066ab8b84e97f744a34e5b9`) is live in the Eengert Repository at distribution commit `b80dd28bed7b3a0c4db1854b4090f3c991ec3655`. GitHub Pages built that commit and the downloaded ZIP matched the approved SHA-256.

**Not tested.** Direct HTTPS installation of Build Manager in Kodi from the published repository was never run; it moves to Eric's personal beta testing.

**Preserved.** Every D-035 limitation stays: formal A15 / D-032 preservation qualification, and final-package native artifact-decision, blocked-missing-package and Needs Attention coverage, are deferred and not passed. D-029 and D-030 deferrals and all runtime safety requirements are unchanged. No other publication, `matrix` integration, Build Manager source-repository push or Agent Handoff is authorized by this decision.


## D-037 — Build Manager 0.1.1 release prepared; publication not yet approved (2026-12-09)

**Accepted product.** `07bdeab627ed50a54046d64dc1d899a61232ff50` (Create modal progress, three-way artifact consent with Exclude package, atomic cancel-to-saving transition, operation ownership, single-use suspension tokens, fail-closed cancellation reads, exception-safe modal acquisition and keeper startup; commits `f29d513`, `b13dec7`, `618791a`, `07bdeab`). Independent review: PASS, as reported by the Supervisor on 2026-12-09, after two rounds of reproduced blockers that were corrected and re-reviewed.

**Native smoke test (2026-12-09, portable Test.app, one session, candidate `07bdeab`; evidence `/Users/eengert/Documents/Kodi/qualification-inputs/d034-011-native-smoke-evidence-20261209/`).** Result: **NOT PASS for the full requested scope; no defect observed in what was exercised.** Exercised natively: Create Build (modal title, real activity lines and progress, success, and a failure that saved nothing and returned to the menu), Install Build and Update / Repair Build (their own titled non-cancellable modal, "Build applied and verified."), terminal verification (graceful Exit, AF3 restored and identical to its backup). **Not exercised natively, so offline-tested only:** (1) cancellation before saving: a 2-add-on Create finishes in under a second and four automated Escape attempts lost the race; (2) all artifact-consent behavior (Package local copy / Exclude package / Cancel Build, Escape/Back handling, progress suspension and restoration): the dialog appears only when the official repository reports the exact version unlisted, which the no-network sandbox cannot reach, and network isolation and provenance were not weakened. These two limitations are carried forward and are not passed.

**Release.** Version 0.1.1 (release commit `c8760fb175edc80d9ac88803f475a6670e085071`: `addon.xml` version and release notes, `changelog.md`, and host-helper tests bound to the tracked add-on version; no functional product change). Package `script.build.manager-0.1.1.zip`, SHA-256 `deac0054bde8e3756f168873b5681fb8b0e96401d2b8003b0faaee12c51dc1db`, 790177 bytes, 92 members. Built by the unchanged distribution builder (blob `d91ce24d8ae4f88387e017446f194f3d1e2acab7`) in a scratch checkout of distribution HEAD `fd7981b866a69a6364a0386a26e388961a1f9bdf`; rebuilt twice with identical bytes. All members are byte-identical to the accepted product except `addon.xml` (version and release notes only). Prepared distribution commit (scratch, local, unpublished): `96ae3f70cbfe7c2312d8e72050519b3192d8dfab`; package, diff and verification under `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.1-release-prep-20261209/`.

**Not authorized.** Publication, any push, Agent Handoff, `matrix` integration, normal Kodi or household-device access. Publication needs Eric's explicit approval. All D-035/D-036 deferrals and runtime safety requirements are unchanged.

## D-038 — Build Manager 0.1.1 published to the Eengert Repository (2026-12-09)

Eric explicitly approved publication of 0.1.1. Distribution `main` fast-forwarded from `fd7981b866a69a6364a0386a26e388961a1f9bdf` to `96ae3f70cbfe7c2312d8e72050519b3192d8dfab` (the exact prepared commit) and pushed to `origin/main`; no force-push, no rebuild. GitHub Pages serves the package at `https://eengert.github.io/repository.eengert/omega/zips/script.build.manager/script.build.manager-0.1.1.zip` with SHA-256 `deac0054bde8e3756f168873b5681fb8b0e96401d2b8003b0faaee12c51dc1db`; the live `addons.xml` equals the committed file, `addons.xml.md5` is `0afe5828a9d170d4e635ec6283c5f049`, and the 0.1.0 ZIP now returns 404 (replacement approved; it remains in distribution history at `b80dd28`). Only the Build Manager index entry, its `addon.xml`, the checksum and the ZIP changed; every other add-on and `repository.eengert-1.0.0.zip` are byte-identical.

**Not done / limitations.** Direct HTTPS install and update of 0.1.1 in Kodi from the published repository has not been tested. Native cancellation before saving and all artifact-consent choices remain unexercised natively (D-037). All D-035/D-036 deferrals and runtime safety requirements are unchanged. No Build Manager source-repository push, `matrix` integration or Agent Handoff was performed or authorized.

## D-039 — Source-aware package acquisition; repository add-ons are packaged automatically (2026-12-09)

Eric's personal beta testing showed that every installed third-party repository add-on asked for individual local-package consent, because acquisition consulted only the official Kodi repository. **D-039 supersedes only the acquisition order and the trigger of D-033; D-033's package rules, the D-003 immutable-artifact rule, the "no silent version substitution" rule and the D-028 platform-provided rule are unchanged.**

**Acquisition order (final).** (1) A verified ArtifactStore ZIP for the exact ID and version. (2) An exact original ZIP in Kodi's package cache. (3) The exact original ZIP from its known source: for an add-on whose recorded origin is an installed third-party repository, that repository first (its installed `addon.xml` descriptor and the origin Kodi recorded in `Addons33.db`), then the official Kodi repository (first, where the origin is official or unknown), then configured File Manager sources. (4) Controlled local packaging, as a fallback.

**What counts as a source.** The origin is evidence that names which installed repository's metadata to read; it is not proof. A configured File Manager source is only a place to look for the exact file name `<id>-<version>.zip` (in the source directory and one directory below it): no listing, no crawl, HTTPS or an absolute local directory only. Every archive from every source must pass exact ID, version, archive and content validation and must equal the installed content before it is accepted, so no source can supply a substitute. Third-party repository transport reuses the bounded HTTPS client (HTTPS, public addresses, size, time and redirect limits, one index read per repository per Create operation, a failed host is not contacted again in the same operation). A third-party repository that publishes no per-archive digest is accepted on installed-content equality; a published digest that is wrong is a refusal.

**Repository add-ons.** An installed add-on whose verified `addon.xml` declares only repository metadata (`xbmc.addon.repository` plus metadata extension points, no other extension and no `library`), at its exact installed version, home root, is packaged automatically from its installed copy when no source supplies the original and nothing wrong was seen. No per-add-on question is asked. The classification rests on verified metadata, never the `repository.` name. The package is the same D-033 local capture (same refusals, same bounds) and is recorded under its own source `installed_repository_capture`; it is never described as an original. Create reports how many were packaged this way.

**What still needs consent.** Every other add-on keeps the D-033 per-add-on approval, still only after the official index proved the exact original absent. An integrity or security failure (checksum, size, validation, TLS, content that differs from the installed copy, an ambiguous or malformed index, a changed installed tree) never falls back for any add-on, repository add-ons included. A source that is merely unavailable (timeout, refused connection, unresolved or unsuitable host, 404, plain HTTP) proves nothing and leaves the add-on on its previous path.

D-039 authorises no Test.app launch, Kodi or device access, version bump, publication or push. Native qualification of source-aware acquisition against a real third-party repository is a separate task.

**D-039 corrections (2026-12-09, after independent review).** (1) Automatic repository packaging is authorised only by the `addon.xml` bytes inside the packaging snapshot itself; a hint taken earlier can never authorise it, and replaced metadata falls to the per-add-on consent path. (2) Local File Manager directories are read descriptor-relative with no-follow opens for every component; a link in the source directory's own path makes that source unusable (skipped), while a link, FIFO or other special file at a candidate is refused (no fallback); candidates are opened non-blocking, must be regular files, and are read within the size bound. (3) Only `sources/files/source/path` is read; media sources are never contacted. (4) The order is exactly: artifact store, package cache, recorded origin repository, official repository, configured File Manager sources, then local packaging.

**D-039 native smoke findings and DNS correction (2026-12-09).** Eric's own beta testing of 0.1.1 succeeded for **Cancel Build** and **Exclude package** in the artifact-consent dialog (reported to the Supervisor; not a Test.app qualification). The targeted native smoke test of candidate `37eb785` (portable Test.app, evidence `d034-012-native-acq-smoke-evidence-20261209/`) was **NOT PASS**: acquisition of original ZIPs from a configured local File Manager source **passed** (provenance `file_source`, bytes equal to the original ZIPs and the installed files), but automatic repository packaging **failed** in the network-isolated app. Cause: the default DNS resolver raised a plain refusal for a failed lookup, which the acquirer treats as a blocking integrity/security refusal; offline tests had injected resolvers and missed it. Correction: a genuine lookup failure (`OSError` from `socket.getaddrinfo`) is `RepositoryArtifactUnavailable` (nothing was received, nothing proven); an invalid host name (`UnicodeError`), TLS, non-public addresses, checksum, size, archive validation and every other refusal are unchanged, and consent is unchanged (an ordinary add-on is still offered consent only after the official index proved the exact original absent). Regression tests drive the real default resolver with only `socket.getaddrinfo` failing. Not yet native-tested after the correction: automatic repository packaging, its summary line and `installed_repository_capture` provenance; the recorded-origin repository lookup over real HTTPS.

## D-040 — Build Manager 0.1.2 release prepared; publication not yet approved (2026-12-09)

**Accepted product.** `8cb0759ccf26865096954bf6794c243ddb0f2bc7`: source-aware package acquisition and automatic repository add-on packaging (D-039; commits `23f27a1`, `37eb785`, `8cb0759`). Independent review PASS after one NOT PASS round (four blockers, corrected) and a second review of the DNS correction (PASS; five new regression tests independently passed).

**Native evidence.** (1) Smoke test of `37eb785` (evidence `d034-012-native-acq-smoke-evidence-20261209/`): acquisition of original ZIPs from a configured local File Manager source PASS; automatic repository packaging FAIL (a failed DNS lookup from the default resolver was a blocking refusal). (2) DNS correction `8cb0759`: a failed lookup (`OSError` from `getaddrinfo`) is `RepositoryArtifactUnavailable`; regression tests drive the real default resolver. (3) Native fallback retry of `8cb0759` (evidence `d034-013-native-fallback-retry-evidence-20261209/`) PASS: two repository-only add-ons installed from ZIP with originals absent from cache and every source were captured with no consent prompt, build created, summary "2 add-ons are local copies" and "Repository add-ons packaged automatically from their installed copies: 2", artifacts `installed_repository_capture` with exact ID, version and package content equal to the installed files, terminal state clean, AF3 restored and verified. Eric's own 0.1.1 beta tests of Cancel Build and Exclude package also succeeded (D-039 amendment).

**Release.** Version 0.1.2 (release commit `50501d3358d99e39ce7453521e44607daacc11d0`: `addon.xml` version and release notes, `changelog.md`; no functional change). Package `script.build.manager-0.1.2.zip`, SHA-256 `4eb6e083acd9d7d58a10af8d7dda865ec2a503332274d12082f2b74f72592076`, 799031 bytes, 93 members, built by the unchanged distribution builder (blob `d91ce24d8ae4f88387e017446f194f3d1e2acab7`) in a scratch checkout of distribution HEAD `96ae3f70cbfe7c2312d8e72050519b3192d8dfab`; rebuilt in a second clone with identical bytes. All 93 members are byte-identical to the accepted product except `addon.xml` (version and release notes only). Prepared distribution commit (scratch, local, unpublished): `a40a717224d8e25abf3e6155edf2b70670a02f63`; package, diff and verification under `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.2-release-prep-20261209/`.

**Preserved limitations.** Real third-party HTTPS acquisition (recorded-origin repository lookup, online behavior) is untested natively. Ordinary add-on consent safeguards are unchanged and were not re-exercised natively. The native fallback fixtures were tiny single-file repository add-ons. Retained disposable operation `c0444651…` requires verified archival before another isolation operation. All D-035/D-036/D-037 deferrals and runtime safety requirements are unchanged.

**Not authorized.** Publication, any push, Agent Handoff, `matrix` integration, normal Kodi or household-device access. Publication needs Eric's explicit approval.

## D-041 — Build Manager 0.1.2 published to the Eengert Repository (2026-12-09)

Eric explicitly approved publication of 0.1.2, replacing the 0.1.1 ZIP. Distribution `main` fast-forwarded from `96ae3f70cbfe7c2312d8e72050519b3192d8dfab` to `a40a717224d8e25abf3e6155edf2b70670a02f63` (the exact prepared commit) and pushed to `origin/main`; no force-push, no rebuild. GitHub Pages serves the package at `https://eengert.github.io/repository.eengert/omega/zips/script.build.manager/script.build.manager-0.1.2.zip` with SHA-256 `4eb6e083acd9d7d58a10af8d7dda865ec2a503332274d12082f2b74f72592076`; the live `addons.xml` equals the committed file, `addons.xml.md5` is `bd4b0fd4bbad70ca7ce545784994e70c`, and the 0.1.1 ZIP now returns 404 (replacement approved; it remains in distribution history at `96ae3f7`). Only the Build Manager index entry, its `addon.xml`, the checksum and the ZIP changed; every other add-on and `repository.eengert-1.0.0.zip` are byte-identical.

**Not done / limitations.** Direct HTTPS install and update of 0.1.2 from the published repository has not been tested. Real third-party HTTPS acquisition (recorded-origin repository lookup, online behavior) is untested natively; ordinary add-on consent safeguards are unchanged and were not re-exercised natively; the native fallback fixtures were small repository add-ons. Retained operation `c0444651…` needs verified archival before another isolation operation. All earlier deferrals and runtime safety requirements are unchanged. No Build Manager source-repository push, `matrix` integration or Agent Handoff was performed or authorized.

## D-042 — Build Manager 0.1.3 (diagnostic beta) prepared; publication not yet approved (2026-12-10)

**Why.** Eric's beta test of published 0.1.2 ended with "One or more exact add-on files could not be saved. No build was saved." without naming the add-ons. 0.1.3 is a diagnostic beta: acquisition, consent and fallback policy are unchanged (D-039 preserved).

**Product.** Diagnostics `dcb3476` (per-add-on failure rows), corrections `05691c9` (fixed-catalog details, normalized identifiers, graph failure rows, overflow total), `692d22f` (exclusion offer tracked per operation from actual consent presentation), and `b5cfdf47e3d2188bf3963b6107014be8aa93f368` (display placeholders are never identity keys; unreliable identity reports exclusion status as unknown). Independent reviews closed all blockers; focused tests only, no full-suite rerun.

**Release.** Release commit `05a1396a21608b42743a8a49ddd1869cc66301be` (`addon.xml` 0.1.3 and release notes, `changelog.md`; no functional change). Package `script.build.manager-0.1.3.zip`, SHA-256 `bdf02e966ddb441b16b0d9666ec5c4236350844d11c3ca370c91423dc6c50f49`, 805790 bytes, 94 members, built by the unchanged builder (blob `d91ce24d8ae4f88387e017446f194f3d1e2acab7`) from a stage of the release commit's shipped set (the synthetic `bm022-fixture` file stays excluded, as before). Rebuilt in a second clone with identical bytes. Only `addon.xml` differs from the release commit (serialization); against 0.1.2 one member is added (`resources/lib/failure_catalog.py`) and seven changed. Prepared distribution commit (scratch, local, unpublished): `f766d8f08920cde653babb37afa0e6f527e6df5e` on parent `a40a717`; it changes only `addons.xml`, `addons.xml.md5`, the Build Manager `addon.xml` and replaces the 0.1.2 ZIP (publication would remove it from the served path, as with 0.1.1). The other seven index entries, the icon and `repository.eengert-1.0.0.zip` are unchanged. Evidence under `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.3-release-prep-20261210/`.

**Preserved limitations.** Not exercised natively: the new failure dialog and log lines. Real third-party HTTPS acquisition and direct HTTPS install of 0.1.2 and 0.1.3 are untested natively. Retained operation `c0444651…` needs verified archival before another isolation operation. Exclusion is still offered only for add-ons whose original is proven absent from the official index.

**Not authorized.** Publication, any push, Agent Handoff, `matrix` integration, Test.app launch, normal Kodi or household-device access. Publication needs Eric's explicit approval. The real `repository.eengert` is untouched at `a40a717`.

## D-043 — Build Manager 0.1.3 published to the Eengert Repository (2026-12-10)

Eric explicitly approved publication of 0.1.3, replacing the 0.1.2 ZIP, after independent Supervisor review PASS. Distribution `main` fast-forwarded from `a40a717224d8e25abf3e6155edf2b70670a02f63` to `f766d8f08920cde653babb37afa0e6f527e6df5e` (the exact prepared commit) and pushed to `origin/main`; no force-push, no rebuild. GitHub Pages serves `https://eengert.github.io/repository.eengert/omega/zips/script.build.manager/script.build.manager-0.1.3.zip` with SHA-256 `bdf02e966ddb441b16b0d9666ec5c4236350844d11c3ca370c91423dc6c50f49`; the live `addons.xml` equals the committed file (one Build Manager entry, 0.1.3), `addons.xml.md5` is `c474151104521b5487a81eadd411340f`, and the 0.1.2 ZIP now returns 404 (replacement approved; it remains in distribution history at `a40a717`). Only the Build Manager index entry, its `addon.xml`, the checksum and the ZIP changed; the other seven add-on entries and `repository.eengert-1.0.0.zip` (SHA-256 `5a0ee9bf…`) are unchanged.

**Not done / limitations.** The failure dialog and log lines were not exercised natively. Direct HTTPS install/update of 0.1.3 and real third-party HTTPS acquisition are untested natively. Retained operation `c0444651…` needs verified archival before another isolation operation. No Build Manager source-repository push, `matrix` integration or Agent Handoff was performed or authorized.

## D-044 — Real-world beta compatibility investigation (2026-12-10)

Findings from Eric's Kodi 21.1 installation (published 0.1.3 diagnostics). Corrected locally (unreleased): passive builtins accept reviewed Kodi 21.1 and 21.3 macOS builds on x86_64 and arm64 (digests from the public release images); failure details now name case-colliding or root-mismatched archives, the kinds of content difference (changed, extra, missing) and the unsupported builtin `minversion`; the failure summary is a scrollable page. Not changed (policy needed): case-colliding archives, platform binary add-ons (`peripheral.joystick`), and legitimate content mismatches stay refused. Evidence and per-failure status: `/Users/eengert/Documents/Kodi/qualification-inputs/bm-compat-investigation-20261210/FINDINGS.md`. No version bump, publication or push.

## D-045 — Approved compatibility policy for 0.1.4 (2026-12-10; additive)

Eric explicitly approved this acquisition and fallback policy after the real-world beta findings (D-044). It is additive; it **supersedes only the portions named here** of D-028, D-033 and D-039. Implemented locally (unreleased; no version bump, publication or push).

**Superseded portions.**
- **D-033** (trigger and "never fall back"): local capture is no longer reachable only through `RepositoryArtifactUnlisted`. It is now also reachable when a valid, exactly identified original **differs from the installed copy**, or when an original **cannot be unpacked exactly** because its entry names differ only by letter case. The D-033 safety checks (trusted root, no-follow traversal, bounded reads, twice-scanned snapshot, per-add-on exact-pair approval, deterministic ZIP, accurate provenance) are unchanged and still gate every capture.
- **D-039** (the sentence that content differing from the installed copy never falls back): a content difference is now fallback-eligible. The acquisition order is unchanged (store, package cache, recorded origin repository, official repository, File Manager sources, then local packaging); repository-only add-ons are still captured automatically, ordinary add-ons still need the per-add-on approval (Package local copy / Exclude package / Cancel Build).
- **D-028 and the earlier exact-archive gate** (the archive's top folder must equal the add-on ID): the folder name is metadata. A single-root archive with another folder name is accepted when `addon.xml` identity, exact version, complete content equality and installation compatibility hold; path, collision, extraction and size checks are unchanged. Installation already extracts under the verified ID (`publish_package`).
- **D-028 platform add-ons** are unchanged for application-provided requirements (verified, never acquired, never packaged). New: an add-on that imports a `kodi.binary.*` interface (native platform code, e.g. `peripheral.joystick`) is reported as `METADATA_INVALID` with a platform-binary detail and may only be **left out** of the build, through an Exclude / Cancel Build question that offers no packaging; dependents and the active skin keep the existing exclusion safeguards and confirmation.

**Retained hard refusals.** Checksum or size failures, unsafe trees, unstable snapshots, ambiguous identity or index listing, untrusted origins, TLS/network integrity problems, wrong identity inside an archive, exact repeated or look-alike entry names, unsafe paths and every other validation failure. When any hard refusal is seen for an add-on, no fallback is offered, even if a fallback-eligible condition was also seen.

**Representation versus hostile structure.** `addon_zip.case_collision_only` runs the full package validation with only letter-case collisions tolerated; it is true only when case is the sole defect. The original archive stays rejected and is never stored or unpacked; its conflicting members are never discarded.

**Stale packages.** A stored or cached package is no longer accepted over an installed copy that differs from it (`installed_content_matches`). *(Corrected, see the review corrections below: a comparison that cannot be completed safely is a hard refusal, not a fallback to the old behavior.)* The store may now hold a local copy and an original of the same version; callers look at all matches (`ArtifactStore.find_all`) and take one that equals the installed files.

**Wording.** Diagnostics and consent text never claim the cause of a difference (customization or corruption); they state only what was observed. New fixed detail sentences: platform binary, case-only collision. Removed: the "top folder is not named after the add-on" detail.

**Evidence.** `tests/test_d045_compat_policy.py` (alternate root incl. install, collision classifier, customized and repository-only add-ons, stale store/cache, platform binary capture, complete Create workflow with mixed captures, consent, exclusions, cancellation and second-pass answers, dialog wiring) plus updates to the tests that encoded the superseded rules. Not exercised natively: the new exclusion dialog, the fallback prompts for the beta's add-ons, and third-party HTTPS acquisition. Private beta artifacts (`repository.redwizard`, `service.af3.topupaction`) were not available; representative equivalent conditions were used.

**D-045 review corrections (2026-12-10; additive, supersede the matching sentences above).** An independent review found six defects; all are corrected and covered by `tests/test_d045_corrections.py` (reproduced on `e77855d` first).
1. *Installed-content verification.* `installed_content_matches` returns True/False only after a complete, stable, no-follow scan through the trusted root. An untrusted or replaced root, link, unreadable entry, unstable snapshot or platform-provided add-on raises a hard refusal; `None`/exception is never permission to reuse a stored or cached package. Selection among several same-version artifacts is unchanged (the one equal to the installed files).
2. *Hard-refusal precedence.* In the official branch an acceptance or import failure is recorded as a hard refusal even when an earlier source produced a fallback-eligible mismatch; tested with mixed sources in both orders.
3. *Platform binaries.* Any `kodi.binary.*` import (with or without `minversion`) is recognised before acquisition; the add-on never reaches the store, package cache or local packaging. Before a second pass, every excluded id/version pair is re-checked against fresh inventory; a changed or missing identity invalidates the whole exclusion answer.
4. *Consent privacy.* Only plain identifiers/versions (never display placeholders) can be offered as consent candidates or serve as authorization keys; both prompts show normalized text.
5. *Collision classification.* Fallback eligibility needs genuine letter-case differences (`lower()` equality); Unicode case-fold expansions (ligature vs letters, sharp s vs ss) remain hard refusals.
6. *Stale package fallback.* Stored and cached packages are validated for exact identity and integrity before they are compared; a verified content mismatch is carried forward as fallback-eligible even if later sources are unavailable (ordinary add-ons: consent; repository-only: automatic capture); any hard refusal still takes precedence.

**D-045 final corrections (2026-12-10; additive).** (1) Excluded id/version pairs are re-validated against fresh inventory at the boundary that consumes them, after the dependent confirmation and every other callback; a changed, missing or ambiguous (duplicate) identity voids the exclusion, no second pass runs and nothing is saved. (2) Case-only collision eligibility requires a one-to-one letter-case mapping (equal length, each character equal or a single-character case counterpart); length-changing mappings such as U+0130 versus `i` + combining dot stay hard refusals, ordinary ASCII case collisions stay eligible and the original archive stays rejected. Tests: `tests/test_d045_corrections.py` (56).

**D-045 snapshot correction (2026-12-10; additive).** The authorised exclusion pairs now travel through the capture engine into `capture_frozen_build` (`excluded_pairs`) and are validated against the same inventory snapshot capture uses, before any graph traversal or acquisition; a changed, missing or ambiguous (duplicate) identity raises `ExclusionAuthorizationVoid`, which voids the whole second pass (terminal failure, nothing saved). This closes the window in which a `second_pass` or `discover` progress callback could change the inventory after the workflow-level check. Earlier tests that mutated an immutable inventory tuple inside swallowed callbacks passed vacuously; they now assert the mutation really happened.

## D-046 — Build Manager 0.1.4 prepared; publication not yet approved (2026-12-10)

Product `b3fee7962f193314e1610b2add40d5d5cf6fcacb` (D-045 policy, review corrections and snapshot correction); release commit `a58060b249bc279da5642ee3e65caf8a4e60d0f9` (`addon.xml` 0.1.4 and release notes, `changelog.md`; no functional change). Package `script.build.manager-0.1.4.zip`, SHA-256 `a8015558d7bd2f919b3d0c49df1e7f25db30d5b07ed74dd67dca1aee7377c877`, 812086 bytes, 94 members, built by the unchanged builder from a stage of the release commit (synthetic `bm022-fixture` file excluded as before); a second clone gave identical bytes. Only `addon.xml` differs from the release commit (serialization); no members added or removed against 0.1.3 (11 changed). Prepared distribution commit (scratch, local, unpublished) `462287dbbb9dac987567c3d5c32bb766257a38df` on parent `f766d8f`; it changes only `addons.xml`, `addons.xml.md5`, the Build Manager `addon.xml` and replaces the 0.1.3 ZIP; the seven other index entries, the icon and `repository.eengert-1.0.0.zip` are unchanged. Evidence: `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.4-release-prep-20261210/`. The real `repository.eengert` is untouched at `f766d8f`. Not exercised natively: the new prompts and fallbacks. Publication, push, Agent Handoff and `matrix` integration need Eric's explicit approval.

## D-047 — Build Manager 0.1.4 published to the Eengert Repository (2026-12-10)

Eric explicitly approved publication of 0.1.4, replacing the 0.1.3 ZIP, after independent Supervisor review PASS. Distribution `main` fast-forwarded from `f766d8f08920cde653babb37afa0e6f527e6df5e` to `462287dbbb9dac987567c3d5c32bb766257a38df` (the exact prepared commit, fetched from the scratch repository) and pushed to `origin/main`; no force-push, no rebuild. GitHub Pages serves `https://eengert.github.io/repository.eengert/omega/zips/script.build.manager/script.build.manager-0.1.4.zip` with SHA-256 `a8015558d7bd2f919b3d0c49df1e7f25db30d5b07ed74dd67dca1aee7377c877`; the live `addons.xml` equals the committed file (one Build Manager entry, 0.1.4), `addons.xml.md5` is `21ef829e6874508c3776b29fe2b3adb7`, and the 0.1.3 ZIP now returns 404 (replacement approved; it remains in distribution history at `f766d8f`). Only the Build Manager index entry, its `addon.xml`, the checksum and the ZIP changed; the seven other add-on entries and `repository.eengert-1.0.0.zip` are unchanged.

**Not done / limitations.** The new exclusion dialog, the local-copy fallback prompts and direct HTTPS install/update of 0.1.4 are not exercised natively; third-party HTTPS acquisition is untested natively; private beta artifacts (`repository.redwizard`, `service.af3.topupaction`) were never available. Retained operation `c0444651…` needs verified archival before another isolation operation. No Build Manager source-repository push, `matrix` integration or Agent Handoff was performed or authorized.

## D-048 — Build Manager 0.1.5 prepared; publication not yet approved (2026-12-11)

Candidate `7824343f927c69dd51fe7c2527c642676d06a1b4` (Build Transfer Folder uses Kodi's native `files` source constraint; Supervisor review PASS). Release commit `686766cae1474a4a059022dc21935fc029db32ec` (`addon.xml` 0.1.5 and notes, `changelog.md`; no functional change). Package SHA-256 `c0285c3538b92b988dad6e679ad77317cc9ff892db2375d2555ccbcc41362fa1`, 811837 bytes, 94 members, deterministic (second clone identical); against 0.1.4 only `addon.xml` and `resources/settings.xml` differ. Prepared distribution commit (scratch, unpublished) `47446402b285eb43fd8654e5a6de46891f7b9a8b` on parent `462287d`; other seven index entries, icon and `repository.eengert-1.0.0.zip` unchanged. Evidence: `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.5-release-prep-20261211/`. Picker behavior on Apple TV not verified natively. Publication needs Eric's explicit approval.

## D-049 — Build Manager 0.1.5 published to the Eengert Repository (2026-12-11)

Eric explicitly approved publication of 0.1.5, replacing the 0.1.4 ZIP, after independent Supervisor review PASS. Distribution `main` fast-forwarded from `462287dbbb9dac987567c3d5c32bb766257a38df` to `47446402b285eb43fd8654e5a6de46891f7b9a8b` (the exact prepared commit) and pushed to `origin/main`; no force-push, no rebuild. GitHub Pages serves `https://eengert.github.io/repository.eengert/omega/zips/script.build.manager/script.build.manager-0.1.5.zip` with SHA-256 `c0285c3538b92b988dad6e679ad77317cc9ff892db2375d2555ccbcc41362fa1`; the live `addons.xml` equals the committed file (one Build Manager entry, 0.1.5), `addons.xml.md5` is `85b7740ed5c66b04f254c6c9a2749b10`, and the 0.1.4 ZIP now returns 404 (replacement approved; it remains in history at `462287d`). Only the Build Manager index entry, its `addon.xml`, the checksum and the ZIP changed; the other seven entries and `repository.eengert-1.0.0.zip` are unchanged. Not verified natively: the transfer-folder picker on Apple TV. No source-repository push, `matrix` integration or Agent Handoff.

## D-050 — Source availability correction (2026-12-10; unreleased; additive)

Investigation of Eric's 0.1.5 failure on `plugin.video.redlight` 3.3.2: its repository host answers index requests from Build Manager's client with a redirect to a website root, which the getter refused as an unsafe URL path, a hard refusal with no consent offered. Correction: a redirect whose target delivers no file (website root, unrelated file, directory-style path) is now `RepositoryArtifactUnavailable`; it is never followed or consumed, and acquisition proceeds exactly as for any unreachable source (next sources; verified official-index absence still required before an ordinary add-on is offered a local copy; repository-only add-ons are still captured automatically). Unchanged hard refusals: non-HTTPS, credentials, query/fragment, ports, address literals, traversal and encoded or double-encoded paths, malformed locations, redirect loops, TLS, checksums, archive and installed-tree failures; HTTP statuses (including 401/403) are not reclassified; no User-Agent change, no host-specific rule. Diagnostics: the generic "a source was refused for safety" is now reserved for unknown refusals; known groups (repository description, source address, index, installed-copy inspection, identity, platform-provided add-on, unrelated redirect) have fixed catalog sentences. Tests: `tests/test_source_availability.py` (14). Not exercised natively; whether Kodi's own client receives the redirect was not established.

**D-050 review correction (2026-12-10).** Independent review found that `Location: //` and `///login` were downgraded to "unavailable" and could then authorise a consented fallback. Network-path references without a real authority are now refused (hard) before joining and before any availability decision, for every source type; reproduced through both the recorded origin and a File Manager source and covered by `tests/test_source_availability.py` (15).

**D-050 final correction (2026-12-10).** The raw `Location` value is now judged before any parsing: any control, format, line-separator or space character (including tab, newline and carriage return, which `urlsplit` silently strips) is a hard refusal, for every source type, even with an exact-pair local-copy approval. Covered through the getter and through production acquisition from the recorded origin and a File Manager source.

## Standing authorization — publishing reviewed Build Manager updates (2026-12-10)

Eric stated, in his message of this date, that he gives standing authorization to publish reviewed Build Manager updates without repeated approval. Interpretation recorded for future tasks: it covers publishing an update that has passed independent Supervisor review, through the established procedure (prepared deterministic scratch distribution commit, fast-forward only, push to `origin/main`, verification of the served ZIP, index, checksum and unrelated add-ons, documentation). It does not cover unreviewed work, force-pushes, rebuilds, functional changes after review, pushing the source repository, `matrix` integration, Agent Handoff, or any access to Kodi profiles or devices; each publication still requires a review PASS and an exact prepared commit and ZIP SHA-256.

## D-051 — Build Manager 0.1.6 published to the Eengert Repository (2026-12-11)

Published under Eric's standing authorization (see above) after independent Supervisor review PASS of candidate `d468e1eb341f9513c8e523cff0a3c907195ddbc8` (D-050: unavailable-source redirects, malformed-redirect hard refusals, specific refusal diagnostics). Release commit `61a915b4ac2282671935a6604b57f975efb62c84` (`addon.xml` 0.1.6 and notes, `changelog.md`; no functional change). Package `script.build.manager-0.1.6.zip`, SHA-256 `8ff901d6d69bc103a3b511e87e6ac141e622d48c7bc144c518126379ac16749d`, 812850 bytes, 94 members, deterministic (second clone identical); against 0.1.5 only `addon.xml`, `failure_catalog.py`, `frozen.py` and `official_repository.py` differ. Distribution `main` fast-forwarded from `47446402b285eb43fd8654e5a6de46891f7b9a8b` to `e13177b06d00a0361d971feac353cd4a4faee9b5` (the exact prepared commit) and pushed to `origin/main`; no force-push, no rebuild. GitHub Pages serves `https://eengert.github.io/repository.eengert/omega/zips/script.build.manager/script.build.manager-0.1.6.zip` with the SHA-256 above; the live `addons.xml` equals the committed file (one Build Manager entry, 0.1.6), `addons.xml.md5` is `f6396dff1e1abeb24a7ed8249a1a41bf`, and the 0.1.5 ZIP returns 404 (history `4744640`). Only the Build Manager entry, its `addon.xml`, the checksum and the ZIP changed; the seven other entries and `repository.eengert-1.0.0.zip` are unchanged. Evidence: `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.6-release-prep-20261211/`. Not verified natively: Red Light acquisition through this redirect path, and whether Kodi's own client receives the repository's redirect. No source-repository push, `matrix` integration or Agent Handoff.

## D-052 — Build transfer (export/import) for 0.1.7 (2026-12-11; unreleased)

**Native result recorded.** Eric successfully ran Create Build on published 0.1.6 and saved a real build of 58 add-ons plus the current skin (reported to the Supervisor; not a Test.app qualification).

**Feature.** Export Build and Import Build (main menu rows after Help, so existing positions are unchanged) and an optional export offer after a successful Create. A package is one deterministic ZIP, `<build name> <version>.buildmanager.zip`, holding `bm-package.json` (identity plus size and SHA-256 of every member), `build/` (the validated PUBLIC manifest, frozen manifest, configuration packages and skin assets, in the layout `BuildLibrary.register` takes) and `artifacts/<sha256>.zip` (every exact add-on package). Built only from the validated public bundle (`BuildLibrary.public_bundle`) and the content-addressed artifact store; the private overlay store, settings and credentials are never read. Internal storage is unchanged.

**Safety.** Destination: the configured Build Transfer Folder through Kodi VFS (local, SMB, NFS) behind an injected `TransferFs`; written under `.partial`, read back and compared, then renamed; never replaces a file (identical earlier export is reported, a different file gets " (n)"); a foreign `.partial` blocks. Import: copied to a local temp file (bounded; a short read is a failed transfer), every member bounded and hash-checked against the index, strict name/location allowlist (no traversal, links, duplicates, controls, unlisted or unreferenced files, bombs), extraction only into a fresh owned staging directory, the whole build validated in a scratch library, artifacts verified against the frozen manifest, conflicts refused before anything is stored, then artifacts stored and the build registered last. Import never installs, selects or applies. Exports disclose how many add-ons are local copies.

**Tests.** `tests/test_build_transfer.py` (37: round trips through SMB/NFS/local-style folders, determinism, privacy, corruption at every member, structural attacks, interrupted writes, conflicts) and `tests/test_build_transfer_ui.py` (15). Not exercised natively: the VFS adapter against real SMB/NFS shares and the new menu rows. Publication needs Supervisor review.

### D-052 correction (2026-12-11; independent review NOT PASS; unreleased)

Six confirmed blockers corrected; each has a regression in `tests/test_build_transfer_d052_correction.py` that fails against baseline 8fa6487 (18 of its 28 tests fail there, 25 failure or error reports counting sub-cases), plus `tests/test_build_transfer_d052_adversarial.py` (faults injected at every filesystem call, kills at every import step, real threads, a disk-backed `xbmcvfs` double).

1. **Export ownership.** Kodi VFS has no exclusive create and no no-replace rename (`docs/BUILD_TRANSFER_VFS.md`, from Kodi 21.3 and master sources; NFS `File(.., "w")` even differs by version), so check-then-write and check-then-rename cannot be made safe. Every name an export writes (`<name> <version> (<12 hex>).buildmanager.zip[.partial]`) carries a fresh random token and is therefore owned by construction; only such names are created, renamed onto or deleted. Nothing foreign is ever replaced or deleted, including after a failed post-rename verification (left alone, reported). Identical earlier exports are found by a read-only scan. Supersedes the " (n)" naming of the first D-052 text.
2. **Temporary storage.** Startup sweep removed. Per-operation directory with recorded identity, cleaned only while it is still that directory; `transfer-tmp` must be a real directory.
3. **Validated snapshot.** `BuildLibrary.public_bundle` reads the build once and returns the object whose key was verified and which passed validation (it previously re-read the file after validating). Export uses only that object and re-checks its key. Import registers the validated scratch bundle through the new `BuildLibrary.register_bundle` instead of re-reading staged files.
4. **Artifact metadata.** Every index record (all six fields, exact key set, types, bounds), member size, header size and frozen node are bound before any destination write; duplicates, unreferenced digests, missing records, a digest claimed by two nodes, a needed add-on without an artifact and a filename other than `<id>-<version>.zip` are refused (`invalid_package`).
5. **Import recovery.** `ArtifactStore.import_zip` finishes an artifact published without its metadata (a kill or a racing importer) instead of failing forever, and no longer deletes a published artifact/metadata that another importer may rely on (only bytes that fail their own digest). An ambiguous registration is settled against `registered_bundle`; a failure that provably wrote nothing is retried briefly (the library writer lock is fail-fast), then reported. Retrying an interrupted import is idempotent at every step.
6. **Memory.** Aggregate and per-artifact (100 MiB, the add-on package ceiling) limits are enforced from declared sizes before any artifact is buffered; export streams artifacts one at a time into the package, import validates then stores one at a time (peak 9 MiB / 10 MiB for 24 MiB of artifacts, baseline 25 / 32); artifact store read-backs are chunked.

Residual limits: not exercised against real SMB/NFS or in a Kodi session; a killed operation leaves its own temp directory (and, on export, one invisible `.partial`); a failed import can leave valid immutable artifacts stored (no GC, harmless). No version bump, no publication.

