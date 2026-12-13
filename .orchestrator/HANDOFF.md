# Current Handoff — Build Manager Manual Mode (refreshed 2026-12-13)

## December 13 checkpoint — native preview corrections ready for independent review

- Install and Update / Repair now show the modal **Checking build…** with stage text and no percentage during preview. The dialog closes before review, decisions and errors. Cancelling a preview or revalidation cannot authorize an install.
- Read-only stopped inspection isolated AF3's public `HomeSwitcher.EnableIconText`. It is the only missing entry among 16 public targets. The installed 3.3.12 skin lacks the corresponding XML use, and the exact saved 3.7.3 archive uses it. Code and fixture reproduce the old-provider read during an exact-replacement preview. The original native record has no per-key JSON-RPC trace. The fix defers only the typed absence for this supported replacement, keeps genuine read failures blocking, and verifies first initialization during confirmed public configuration if needed.
- Original native records remain in `.qualification-evidence/d055-native-20261213/`. Sanitized public metadata and the validation record are in `.qualification-evidence/d055-preview-correction-20261213/`. Test.app was stopped during the read and no launch, restage, Apply or profile mutation occurred. Independent review comes before controlled restaging and native requalification.

## December 13 historical checkpoint — staged D-054/D-055 candidate and first preview blocker

- Eric's native authorization reports independent D-054 and D-055 PASS for `f12eb824267ca9218d9a04aa2b0492641746c49d`. The stopped, fixed portable Test.app baseline confirmed the imported 58-add-on `Macbook - AF3 - RedLight` `1.0.0`, active AF3, updater `NEVER_CHECK`, no unfinished Install, restart, capture, or replacement transaction, and an acknowledged publication with no pending work.
- One durable stage and separate Git-bound verification passed for all 102 product and 5 adapter files. The fresh manifest is `.qualification-evidence/d055-native-20261213/stage-20261213T142256Z-f12eb824267c/stage_manifest.json`, SHA-256 `f90ca65688b571c6eae1f0eaf6787b307c1aba8ec3ccf70d76ef319821aac9e2`.
- The approved MCP launched in portable mode and reached **Install Build → Choose a build**. An authenticated screenshot in the qualification conversation shows the Macbook build focused. Automatic approval review rejected the build/profile Select sequence, then rejected the individual build Select after a fresh observation because it could not establish focus for authorization. Both requests were refused before dispatch. Test.app remains at the chooser. Process identity was authenticated throughout the successful actions.
- Native qualification remains open for compatibility planning, all five prior conflicts, required replacements or installs, AF3 configuration, retained private-resource sources, restart continuation, verification before hold release, updater restoration, applied resolution, terminal journal state and Update / Repair. The next step is for Eric to select the focused imported build and its profile without confirming Apply, so the native review can be inspected. No restage is needed unless verification detects drift. See `.qualification-evidence/d055-native-20261213/native-stop.json` and the original MCP screenshots.
- Eric then selected the imported build and its device profile. During preview, Test.app showed the underlying Add-ons screen without a visible Build Manager working indicator. A later authenticated screenshot showed **Build Manager couldn't check everything**, with **Settings could not be checked** and **Some settings could not be read**. The dialog offered no Apply. Sanitized log phases reached plan conversion without reaching confirmation or execution. Public Install, restart, capture and replacement operation files were absent. The available evidence identifies a configuration inspection gap. It does not identify the unreadable target.
- Eric requires visible confirmation that Build Manager is working. The native workflow must immediately show a Build Manager progress indicator after profile selection, keep it visible through preview, and dismiss it when the review or a truthful failure appears. The original screenshots and `.qualification-evidence/d055-native-20261213/operator-selection-diagnostic.json` support this finding. The paused qualification now awaits a bounded correction to preview feedback and diagnosis of the configuration gap.

## December 13 checkpoint — D-055 retained private-resource source correction

- The independent review of `c1308cd5c4fe6e38b994f34acff17973b8cf50a6` found one material blocker after 535 targeted tests passed. Held-resource configuration still required exact ZIP identities for retained owners and Python providers.
- The correction binds retained home sources to the recorded descriptor identity and the active frozen transaction. Configuration follows installed dependency declarations for retained sources and revalidates their paths and descriptors before import. Unsupported versions and unavailable retained module sources are refused before a hold starts.
- A disposable test runs real Build Manager reconciliation and the Red Light adapter after a simulated Kodi restart, with retained Red Light and Requests and exact providers. It verifies the private resource, releases the hold, restores the updater setting, and clears the transaction. Independent re-review and native qualification remain open. Validation is under `.qualification-evidence/d055-retained-owner-20261213/`.
- The focused run passed 116 tests and the affected-subsystem run passed 653. Five in-memory fault probes checked the exact-only owner and provider guards, use of installed dependency declarations, pre-hold validation, and descriptor revalidation before import.

## December 12 checkpoint — D-055 compatibility-first Install and Update / Repair

- Eric approved retaining healthy, compatible installed versions. Install and Update / Repair now evaluate installed descriptor identity, dependency and ABI compatibility, and version-sensitive configuration before choosing a saved artifact. Applied resolutions record retained versions, origin and descriptor digests. The saved build and the D-054 exchange and recovery mechanisms remain intact.
- Offline coverage exercises all five version relationships from the D-054 native refusal, a required artifact replacement, a missing archive with a usable local add-on, stale review, and a descriptor change at restart. The existing native evidence below still describes D-054. The D-055 source candidate has had no Test.app interaction and needs independent review before native qualification.
- The final 48-test regression run and eight selected AF3 host probes passed. The broader module sweep had failures and process-sensitive timeouts. Results, baseline comparisons and mutation checks are retained in `.qualification-evidence/d055-compatibility-20261212/VALIDATION.md`.

## December 12 checkpoint — D-054 Native Test.app qualification blocked by five bundled add-ons

- Independent code review PASS for `7294da854b6b7e7b39976fac7240c6bd87465162` per Eric's qualification authorization. The supported helper durably staged that exact commit to the fixed portable Test.app and independently verified all 102 product and 5 adapter files against the fresh Git-bound manifest. The staged candidate still declares version `0.1.7`. Manifest SHA-256 `099196cec8a25a6ced1670b4e6924636d8e58513b6d976c4c70d0cf7aa2196cb`.
- The stopped baseline confirmed `Macbook - AF3 - RedLight` `1.0.0` with 58 saved add-ons, including seven installed-to-saved version differences, all upgrades in this fixture. No frozen Install, restart, Create capture or replacement journal was present. The existing acknowledged publication had no pending work. AF3 was active and the updater policy was `NEVER_CHECK`.
- The MCP control authenticated a portable launch and opened Build Manager. The last authenticated screenshot showed **Install Build** highlighted. The subsequent Select returned `process_identity_mismatch`. The control checks identity on both sides of navigation, so Select dispatch and current app state are unconfirmed. No plan was observed and no final Apply was requested. Live interaction stopped at the refusal.
- On resumption, a fresh MCP Observe returned `process_identity_mismatch` again. The Git-bound verifier's read-only admission check identified one exact Test.app `XBMCHelper` process and zero Test.app Kodi main processes. Both controls refuse that detached-helper state. The verifier stopped before checking installed files, so current byte equality is unverified and the prior staging PASS remains historical. No further UI action or restaging occurred. See `resume-verify.json` and `resume-observe-and-diagnosis.json` in the same evidence directory.
- After Eric manually quit `XBMCHelper`, fresh stopped verification matched the existing installation to Git and the manifest. The approved portable background launch succeeded. Native **Install Build** reached the selected `Macbook - AF3 - RedLight` `1.0.0` plan, displayed **Build Manager can't continue yet**, and offered no Apply. Test.app was left running on that screen.
- The five native refusals were Default Controller, IBM Model M Keyboard, Computer Mouse, The Movie Database Python, and TMDb TV Shows. Public `addon.xml` reads confirmed all five IDs also ship in the fixed Test.app bundle. The three controllers are bundle-only and their saved versions are older. The two metadata add-ons have portable copies and their saved versions are newer than both copies, but `resources/lib/frozen_install.py` still rejects every ID duplicated in the application bundle. A blocked plan prevents installation of the other eligible upgrades, including AF3. No Apply was requested and no frozen Install, restart, Create capture, or replacement transaction was present after the refusal.
- Re-running the unchanged candidate against the same fixture cannot clear this gate. Completing Eric's exact imported build requires a separate decision about how to handle its bundle-owned version conflicts. Eligible exact upgrades and the active-skin continuation can be qualified on a separate controlled fixture. Exchange, registry refresh, service shutdown, preservation, updater and hold restoration, applied association, downgrade, and recovery remain unqualified. Original and retry evidence is under `.qualification-evidence/d054-native-20261212/`.

## December 12 checkpoint — D-054 held recovery completion (local Codex candidate)

- Current worktree is `agent/codex`. This candidate follows `9083f7ea623f1a74ce87fc49cc25a8d0ede84987` and supersedes the December 11 Claude candidate checkpoints below.
- Build Status offers **Continue Saved Install** after held restoration. It retries the same saved software under the existing hold and updater quarantine. After a complete Kodi restart, the existing lifecycle checks registry readiness and verifies private resources before releasing the hold, restoring the updater policy, and clearing the transaction.
- Offline evidence covers the terminal lifecycle, stale confirmation, a changed restored version, an enabled held add-on, a cleanup failure, and interruption after claiming the retry. Independent re-review and native qualification remain open.

## December 11 checkpoint — D-054 correction: independent review NOT PASS, five blockers corrected locally (not released)

- Registry refresh (waits for the asynchronous rescan, replacement and rollback), activation holds (whole dependency closure checked before any enable; deferral keeps the journal), dependency compatibility (Kodi's two-ended `MeetsVersion`, saved ABI floor, complete-or-absent facts bound to the review), filesystem durability (journal never ahead of disk, three-step commit, fsync failures are errors) and a guarded **Recover** action in Build Status are committed locally on `agent/claude` and await re-review. See the "D-054 correction" decision and `docs/ADDON_REPLACEMENT.md`. Each finding was reproduced on a scratch export of `54aa60e` first. Still no native proof, version bump, publication, push or device access; a Test.app qualification (upgrade, downgrade, service, active skin, interruption, Recover) is required before release.

## December 11 checkpoint — D-054: 0.1.8 EXACT-VERSION REPLACEMENT IMPLEMENTED LOCALLY (not released)

- Eric's Test.app install of his imported 58-add-on build was blocked by `DIFFERENT_VERSION_INSTALLED`. Install Build and Update / Repair now replace an installed add-on whose version differs with the exact saved package (upgrade or downgrade); the review shows installed and saved versions; journalled, undoable until verified; active-skin replacement stops at a restart boundary before configuration; interrupted operations are restored at the next startup. Committed locally on `agent/claude` (baseline `e34c48d`), awaiting independent review. See D-054 and `docs/ADDON_REPLACEMENT.md`. Not proven natively (Kodi registry refresh after an in-place version change, service stop, skin behaviour); a Test.app qualification is required before any release. No version bump, publication, push or device access.

## December 11 checkpoint — D-053: 0.1.7 PUBLISHED (authoritative)

- Build Manager 0.1.7 (Export Build / Import Build) is live: distribution `main` `395ae9ed6285d7ecf70bb2a901c8cddba574b55a` (from `e13177b06d00a0361d971feac353cd4a4faee9b5`), ZIP SHA-256 `072f09af18d2e4d056fd8b1326f99a3bb3a0f015cf24c2ccf70360f3895eae59` (841465 bytes, 98 members) verified from GitHub Pages together with the live index and its MD5 (`881ab31859203fbe78259c4799f59438`); the other add-ons are unchanged. Source: accepted candidate `56f8c2b`, release commit `a418f19` (`addon.xml` and `changelog.md` only). Outstanding: Eric's native exercise of Export/Import (direct SMB/NFS share, the new menu rows, the post-Create export offer) in Kodi; the pre-existing `test_addon_metadata` failure (news text must name the three workflows) is untouched and out of scope; earlier outstanding items (Red Light on 0.1.6, 0.1.4 prompts, transfer-folder picker, retained operation archival) unchanged. Nothing pushed from the source repository; `matrix` not integrated.

## December 11 checkpoint — D-052: 0.1.7 BUILD EXPORT/IMPORT (reviewed PASS at 56f8c2b; published as 0.1.7, see D-053 above)

- Eric's real 0.1.6 Create Build (58 add-ons plus skin) succeeded. Export Build / Import Build, post-Create export offer and the `build_transfer` service are committed locally; awaiting Supervisor review. The Kodi VFS adapter (`XbmcVfsFs`) is verified only against simulations.
- **D-052 correction (independent review NOT PASS; six blockers corrected locally, see DECISIONS.md and `docs/BUILD_TRANSFER_VFS.md`):** single-read validated snapshot, bound artifact metadata and recoverable import (these three were independently ACCEPTED and are unchanged), plus the first-pass export-ownership, temp-sweep and memory work, which the re-review found insufficient.
- **D-052 remaining corrections (re-review NOT PASS on three blockers; corrected locally, unreleased, awaiting re-review):** (1) local export keeps the strong guarantee where a folder can prove it (descriptor-held folder, `O_EXCL` staging, probed no-replace `link`/`RENAME_EXCL`/`RENAME_NOREPLACE`); (2) descriptor-anchored temp directories (`transfer_work.OwnedWork`), import validated in memory, uncertain directories preserved; (3) ZIP central-directory/entry-count bounds and explicit ZIP64 refusal before `zipfile` (`zip_guard`), in the package and in nested add-on ZIPs.
- **D-052 compatibility fix (review publication blocker, corrected locally):** an extremely compressible valid asset (524,305-byte keymap -> 545 bytes) exceeded the importer's 500:1 ratio and made a freshly exported package unimportable. Export now stores such members, applies the importer's index/member/total limits, and validates the finished ZIP with the importer's own archive rules before publishing; import validation unchanged.
- **D-052 network export RESTORED (Eric's explicit decision, supersedes the interim SMB/NFS refusal):** direct `smb://`/`nfs://` export through Kodi VFS is mandatory and works with the configured folder as before (128-bit random names, best-effort existence checks with the final name re-checked immediately before the rename, `.partial` excluded from import discovery, size+SHA-256 verified after write and publication, and NO deletion at all on the network path: an incomplete `.partial` may be left). Eric ACCEPTS the residual VFS concurrency risk (no exclusive create / no-replace rename) for network exports; reviewers must not re-raise it as a blocker. Local folders that cannot prove exclusivity fall back to the same best-effort path. Not exercised on real SMB/NFS or in Kodi.

## December 11 checkpoint — D-051: 0.1.6 PUBLISHED (authoritative)

- Build Manager 0.1.6 is live: distribution `main` `e13177b06d00a0361d971feac353cd4a4faee9b5` (from `4744640`), ZIP SHA-256 `8ff901d6d69bc103a3b511e87e6ac141e622d48c7bc144c518126379ac16749d` verified from GitHub Pages. Outstanding: Eric's beta of Red Light on 0.1.6 (expect a local-copy consent instead of the generic refusal); native checks of the 0.1.4 prompts and the transfer-folder picker; retained operation `c0444651…` archival.

## December 11 checkpoint — D-049: 0.1.5 PUBLISHED (authoritative)

- Build Manager 0.1.5 is live: distribution `main` `47446402b285eb43fd8654e5a6de46891f7b9a8b` (from `462287d`), ZIP SHA-256 `c0285c3538b92b988dad6e679ad77317cc9ff892db2375d2555ccbcc41362fa1` verified from GitHub Pages. Outstanding: native check of the Build Transfer Folder picker on Apple TV; earlier 0.1.4 native-exercise items unchanged.

## December 10 checkpoint — D-047: 0.1.4 PUBLISHED (authoritative)

- Build Manager 0.1.4 is live: distribution `main` `462287dbbb9dac987567c3d5c32bb766257a38df` (from `f766d8f`), ZIP SHA-256 `a8015558d7bd2f919b3d0c49df1e7f25db30d5b07ed74dd67dca1aee7377c877` verified from GitHub Pages; index, md5 and unrelated add-ons verified; 0.1.3 ZIP removed from the served path (history `f766d8f`). Outstanding: native exercise of the new prompts, HTTPS install check, third-party HTTPS acquisition, archival of retained operation `c0444651…`. Eric's next step is a beta run of 0.1.4 on the ten original failures.

## December 10 checkpoint — D-046: 0.1.4 PREPARED, NOT PUBLISHED (authoritative; local commits only)

- Product `b3fee79`, release `a58060b`, ZIP SHA-256 `a8015558d7bd2f919b3d0c49df1e7f25db30d5b07ed74dd67dca1aee7377c877`, prepared distribution commit `462287dbbb9dac987567c3d5c32bb766257a38df` (scratch, parent `f766d8f`). Awaiting Eric's publication approval; new prompts not exercised natively.

## December 10 checkpoint — D-045: 0.1.4 COMPATIBILITY POLICY IMPLEMENTED LOCALLY (authoritative; not released)

- Approved policy (D-045): alternate single archive roots accepted; content differences and case-only archive collisions fall back to a controlled, consented local copy (automatic for repository-only add-ons); `kodi.binary.*` platform add-ons are exclusion-only; stale stored/cached packages never override a differing installed copy; hard refusals unchanged. Builds on the Kodi 21.1/21.3 passive-builtin and scrollable-summary work (D-044, `70e01ec`, `9632053`).
- Not done: no version bump, publication or push; new dialogs and fallback prompts not exercised natively; private beta artifacts for `repository.redwizard` and `service.af3.topupaction` unavailable (equivalent conditions used).

## December 10 checkpoint — D-043: 0.1.3 PUBLISHED (authoritative)

- Build Manager 0.1.3 is live: distribution `main` `f766d8f08920cde653babb37afa0e6f527e6df5e` (from `a40a717`), ZIP SHA-256 `bdf02e966ddb441b16b0d9666ec5c4236350844d11c3ca370c91423dc6c50f49`; index, md5 and unrelated add-ons verified. 0.1.2 ZIP removed from the served path (history `a40a717`).
- Outstanding: new dialog/log not exercised natively; HTTPS install check; third-party HTTPS acquisition untested; retained operation `c0444651…` needs archival. Eric's next step is a beta run of 0.1.3 to read the per-add-on failure list.

## December 10 checkpoint — D-042: 0.1.3 DIAGNOSTIC BETA PREPARED, NOT PUBLISHED (authoritative; local commits only)

- Product `b5cfdf47`; release commit `05a1396a21608b42743a8a49ddd1869cc66301be`; package SHA-256 `bdf02e966ddb441b16b0d9666ec5c4236350844d11c3ca370c91423dc6c50f49` (805790 bytes, 94 members, deterministic rebuild); prepared distribution commit `f766d8f08920cde653babb37afa0e6f527e6df5e` in `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.3-release-prep-20261210/dist-scratch` (parent `a40a717`). The real `repository.eengert` is untouched at `a40a717`.
- Awaiting Eric's publication approval. Outstanding: new dialog/log not exercised natively; third-party HTTPS acquisition untested natively; retained operation `c0444651…` needs archival.

## December 9 checkpoint — D-041: 0.1.2 PUBLISHED (authoritative)

- Build Manager 0.1.2 is live: distribution `main` `a40a717224d8e25abf3e6155edf2b70670a02f63` (from `96ae3f7`), ZIP SHA-256 `4eb6e083acd9d7d58a10af8d7dda865ec2a503332274d12082f2b74f72592076` verified from GitHub Pages, index and MD5 (`bd4b0fd4…`) verified, other add-ons unchanged, 0.1.1 ZIP removed (history kept). Source commits (local, unpushed): `50501d3` and the documentation commits.
- Outstanding: native HTTPS install/update check; real third-party HTTPS acquisition untested natively; retained operation `c0444651…` needs archival.

## December 9 checkpoint — D-040: 0.1.2 RELEASE PREPARED, NOT PUBLISHED (authoritative; local commits only)

- Product `8cb0759` accepted; native fallback retry PASS (D-040). Release commit `50501d3358d99e39ce7453521e44607daacc11d0`; package SHA-256 `4eb6e083acd9d7d58a10af8d7dda865ec2a503332274d12082f2b74f72592076` (799031 bytes, 93 members, deterministic rebuild); prepared distribution commit `a40a717224d8e25abf3e6155edf2b70670a02f63` in `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.2-release-prep-20261209/dist-scratch` (parent `96ae3f7`). The real `repository.eengert` is untouched at `96ae3f7`.
- Awaiting Eric's publication approval. Outstanding: real third-party HTTPS acquisition untested natively; retained operation `c0444651…` needs archival before another isolation operation.

## December 9 checkpoint — 0.1.2 NATIVE SMOKE: NOT PASS, DNS CORRECTION APPLIED LOCALLY (D-039)

- Native smoke on `37eb785` (op `343edcfd…`): File Manager source acquisition PASS; automatic repository packaging FAIL (default DNS resolver failure was a plain refusal, blocking the fallback). Eric's own 0.1.1 beta tests of Cancel Build and Exclude package succeeded. Correction committed locally on top of `37eb785`; automatic packaging is proven offline through the acquisition path with the real default resolver failing, and not yet natively. Retained disposable operation `343edcfd…` blocks a new isolation operation until archived. Nothing released, published or pushed.

## December 9 checkpoint — 0.1.2 SOURCE-AWARE ACQUISITION (D-039; local commit, not released)

- Reported problem reproduced on `a14160e`: two installed third-party repository add-ons with no cached ZIP each came back `incomplete_artifact` with consent required. Now: repository-only add-ons (decided from verified `addon.xml`, not the name) are packaged automatically (source `installed_repository_capture`, counted in the Create summary); ordinary third-party add-ons are fetched from their recorded origin repository or a configured File Manager source and accepted only when equal to the installed content; consent remains for everything else. Version stays 0.1.1; nothing published or pushed.
- Not native-tested: a real third-party repository and `Addons33.db`/`sources.xml` reading on Kodi are verified only offline.

## December 9 checkpoint — D-038: 0.1.1 PUBLISHED (authoritative)

- Build Manager 0.1.1 is live in the Eengert Repository: distribution `main` `96ae3f70cbfe7c2312d8e72050519b3192d8dfab` (from `fd7981b`), ZIP SHA-256 `deac0054bde8e3756f168873b5681fb8b0e96401d2b8003b0faaee12c51dc1db` verified from GitHub Pages, index and MD5 (`0afe5828…`) verified, other add-ons unchanged, 0.1.0 ZIP removed (history kept at `b80dd28`). Source commits (local only, unpushed): `c8760fb`, then documentation.
- Outstanding: native HTTPS install/update check; native cancellation-before-saving and artifact-consent coverage (D-037); smoke-test operation `d0356730…` still blocks a new isolation operation until archived.

## December 9 checkpoint — D-037: 0.1.1 RELEASE PREPARED, NOT PUBLISHED (authoritative; local commits only)

- Product `07bdeab` accepted (independent review PASS per Supervisor). Native smoke test: NOT PASS for full scope, no defect found; Create (success and failure), Install and Update / Repair modals and terminal restore verified; **cancellation before saving and all artifact-consent choices were not exercised natively** (offline-tested only). Evidence `d034-011-native-smoke-evidence-20261209/`.
- Release commit `c8760fb175edc80d9ac88803f475a6670e085071` (version 0.1.1, release notes, changelog, host-test version binding). Package SHA-256 `deac0054bde8e3756f168873b5681fb8b0e96401d2b8003b0faaee12c51dc1db` (790177 bytes, 92 members, deterministic rebuild). Prepared distribution commit `96ae3f70cbfe7c2312d8e72050519b3192d8dfab` in scratch `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.1-release-prep-20261209/dist-scratch` (parent `fd7981b`); the real `repository.eengert` is untouched at `fd7981b`.
- Awaiting Eric's publication approval. Retired operation `1974e12d…` was archived under `/Users/eengert/Documents/Kodi/backups/d034-final-package-native-retirement-1974e12d-20261209/`; the smoke-test operation `d0356730…` is retained and blocks a new isolation operation until archived.

## December 8 checkpoint — D-036: BETA QUALIFICATION CLOSED (authoritative; documentation only)

- Initial personal macOS beta qualification is ACCEPTED (D-036). Published: Build Manager 0.1.0, Eengert Repository commit `b80dd28bed7b3a0c4db1854b4090f3c991ec3655`, package SHA-256 `259c4c92…c1566`.
- Direct HTTPS installation in Kodi was never tested; it is now part of Eric's personal beta testing. All D-035 limitations remain deferred and not passed (A15 / D-032 formal preservation; final-package artifact-decision, blocked-missing-package and Needs Attention native coverage). D-029, D-030 and all runtime safety requirements unchanged.
- Nothing further is authorized: no pushes, `matrix` integration, Agent Handoff, device access or product change without a new decision.

## December 8 checkpoint — D-035: INITIAL PERSONAL BETA ACCEPTED; PUBLICATION APPROVED (authoritative; documentation only)

- Eric accepted the eight criteria within the initial personal macOS beta scope and approved publishing Build Manager 0.1.0 (frozen `73cf24d8`, package SHA-256 `259c4c92…c1566`) to the Eengert Repository; see D-035. Deferred and not passed: formal A15 / D-032 preservation qualification; final-package native artifact-decision, blocked-missing-package and Needs Attention coverage. D-029, D-030 and all runtime safety requirements unchanged.
- Remaining after publication: a native install check from the published HTTPS repository in portable Test.app (separately authorized), and the deferred items above. No Build Manager source push, `matrix` integration or Agent Handoff is authorized.

## December 8 checkpoint — FINAL PACKAGE NATIVE SESSION 2: S2 to S4 PASSED (documentation only; local loopback rehearsal, not published-repository qualification)

Operation `1974e12d…`, evidence `/Users/eengert/Documents/Kodi/qualification-inputs/d034-final-package-native-evidence-2-20261208/` (shots, actions.log, kodi-session.log, snapshots, results). Package `259c4c92…c1566`; local repository v2 `bm-0.1.0-final-package-local-repo-v2-20261208/`. Claude drove the GUI (WORKFLOW.md PID-targeted mechanism, per the Supervisor's instruction); Eric performed no action. One sandboxed launch, one graceful Exit, no relaunch, no normal Kodi.

- Precondition resolved before launch: `metadata.generic.albums` 1.0.20 ZIP, 147409 bytes, SHA-256 `5be72e4e…925cf`, found as two independent retained Kodi package-cache copies (`archives/…/stale-quiescence-portable-data-20261006T002810Z/addons/packages/` and `backups/…/october_preserved_estuary/addons/packages/`, both hash-equal; not copied from the AF3 profile or library). The supported acquisition route is `ArtifactAcquirer`: artifact store, then Kodi package cache (`addons/packages`), then official repository, then consented local capture. The add-on was installed through Kodi from the local repository, so Kodi wrote the package-cache copy and the add-on sits in the profile `addons` directory (the application bundle holds 1.0.14). No online authority check was made (no download authorized).
- S1 (repeated): installed trees byte-identical (Build Manager 91 files; albums 93 files).
- S2 PASS: Create of `BM-FINAL-ALBUMS-A` 1.0.0 (albums only, skin and private settings excluded): "Build created. It was saved and selected. 4 add-ons saved. No private settings saved." Artifact source `package_cache`, SHA-256 matches. Create conflict (same name and version, same selection): "This build and version already exist with different content. Choose another version."; the strict inventory pair shows only `temp/kodi.log` changed, no Build Manager data change, registry unchanged.
- Drift finding: Kodi shows `metadata.generic.albums` as Origin System; Disable and Uninstall stay greyed even after changing the default album provider, so no GUI drift is possible. A GUI rollback to 1.0.19 (a served older ZIP) made Install Build refuse truthfully: "Generic Album Scraper has a different version installed. Build Manager can't safely replace it yet." Version drift is therefore not a supported change.
- Adaptation (disclose to Supervisor): the changing operations used a second, disposable add-on, Eric's own published `script.redlight.testpopup` 1.0.12 (a popup demo; SHA-256 `7e617ed9…9a2a`; copied read-only from the repository checkout to the served tree; the real repository was not changed), installed through Kodi from the local repository, captured by Create as `BM-FINAL-POPUP-A` 1.0.0 (3 add-ons saved).
- S3 PASS (real change): GUI Disable of the popup add-on; Install Build plan: "Enable Test RedLight Autoplay Popup" (a restart "may be required" warning appeared; none was needed); Apply; "Build applied and verified."; the add-on is enabled in `Addons33.db`; `applied.json` and `applied-publication.json` written; Build Status then "Healthy".
- S4 PASS: GUI Uninstall of the popup add-on; Update / Repair Check Changes: "Install script.redlight.testpopup 1.0.12"; Apply Changes; "Build applied and verified."; the restored tree is byte-identical to the exact artifact (14 of 14 files). Second check: "Current / Healthy. No changes needed… Nothing was changed." Build Status: Healthy.
- S5: Status (empty, Healthy, not-applied states), Help and Settings previously observed; Estuary navigation throughout. Needs Attention and the artifact-decision and blocked-missing-package paths were not re-observed natively on the final package (Supervisor allowed reliance on earlier native evidence and offline coverage; product bytes on those paths changed since October).
- Settings changed in the disposable profile: Unknown sources on; "Update official add-ons from" set to Any repositories; default album provider set to Local information only (an unmanaged setting, left changed); "Hide foreign" toggled and restored. Host-side setup: `sources.xml` pre-written (same bytes as November 23); the repository add-on installed by Install from zip; the served tree extended mid-session with the 1.0.19 and popup ZIPs.
- D-032 preservation: baseline 3 files, final 245; 0 removed; modified only `guisettings.xml` and the Build Manager `registry.json`; phase diffs: Create success added the build file, selection, library lock, frozen artifact (json and zip) and changed `registry.json`, plus Kodi-side `Addons33.db`, `Textures13.db`, `guisettings.xml`, one thumbnail and the log; conflict changed only the log; Install added `applied*.json`, a completion-presentation claim and an install-resolution record and changed `Addons33.db`. Final Build Manager state: 2 registry entries, no transaction, hold or result file, lock carriers only. No reviewed comparator ran and Kodi-side database and settings differences were listed, not individually classified. No A15 or practical-preservation PASS is claimed.
- Network: Kodi's only outbound attempts (`mirrors.kodi.tv`, connectivity probes) failed to resolve under the sandbox; the loopback server served only the expected requests; services stayed off.
- Closeout: Kodi exited via Power Options → Exit, the loopback server stopped, quarantine `parked` and restore `restored`, AF3 `(16777220, 442000438)` verified against the journal (7 records, original path absent) and the independent backup (diff rc 0); disposable state retained in `.bm-*-1974e12d…` entries.

## December 8 checkpoint — FINAL PACKAGE NATIVE SESSION EXECUTED (reduced scope; documentation only)

One sandboxed Test.app session on the final package (SHA-256 `259c4c92…c1566`), operation `c636c8c9…`, evidence `/Users/eengert/Documents/Kodi/qualification-inputs/d034-final-package-native-evidence-20261208/` (screenshots `shots/`, action log, Kodi log copy, inventories, quarantine/restore results). Claude drove the GUI through the WORKFLOW.md PID-targeted System Events mechanism with window capture (the MCP navigate tool refused: `rpc_listener_mismatch`, JSON-RPC being off; AGENTS.md prefers MCP tools, the Supervisor's instruction named WORKFLOW.md). Local loopback rehearsal only, not published-repository qualification.

- S1 PASS (local rehearsal): repository add-on installed from the loopback source through Kodi (HTTP 206 requests logged), Build Manager installed via Install from repository; installed tree 91 files byte-identical to the package; Kodi showed the custom icon, version 0.1.0, summary and description; startup `no_transaction`; Help list and "Problems & Recovery" text correct. Host-side setup limits: `sources.xml` was pre-written (same bytes as November 23) and the bootstrap repository add-on came through Install from zip.
- S2 NOT PASS: ordinary Create could not complete. Three variants all ended "One or more exact add-on files could not be saved. No build was saved." (both items; repository add-on only: `incomplete_artifact`; Estuary skin only: `application_root_refused`). Zero add-ons and empty name were refused truthfully. The library stayed empty. Likely causes (not proven): network-isolated sandbox blocks official artifact acquisition (DNS failure for `mirrors.kodi.tv`, `acquisition_unverified`), the zip-installed repository add-on retains no zip, the bundled Estuary skin cannot be saved as an exact artifact. The Create-conflict failure could not be reached because no build exists.
- S3 NOT TESTED beyond a truthful empty state: Install Build says "No registered builds are available. Create a build first." No plan review, confirmation or completion was exercised.
- S4 NOT TESTED beyond a truthful empty state: Update / Repair says there is no verified applied build and no change was made. No repair or second-run no-op.
- S5 PARTIAL: Help, Settings (native Estuary dialog), Build Status ("Not Fully Checked", truthful for an empty device), Estuary navigation and the Add-ons home widget were observed. Needs Attention and a successful-operation result were not exercised.
- Artifact-decision, blocked-missing-package and Needs Attention: no native pass on the final package. Reconciliation: since `7b625cc` the product changed materially on those paths (`status.py` +211/-59, `native_dialogs.py` +269/-94, `install_workflow.py` +66/-18, `frozen_resolution.py` +58/-8, plus the December UX files), so the October live evidence is historical, not byte-carried. Current offline coverage passes (5663 of 5672 methods; the nine failures are the demonstrated runner-environment blocks). This is a genuine remaining native coverage gap.
- D-032 preservation: strict before/after inventories (baseline 3 files, final 116): 0 removed; 1 modified (`guisettings.xml`, Kodi's own, including the Unknown sources toggle); 113 added (Build Manager tree 91 files, the package zip, the repository add-on, Kodi databases, logs, thumbnails, peripheral files). Build Manager data holds only the four lock carriers, an empty registry and an empty artifact store; no transaction, hold or result file. `sources.xml` unchanged. No reviewed comparator ran and no A15 or practical-preservation PASS is claimed. Unresolved material scope: Create-conflict preservation was not evidenced because no build could be created.
- Network: loopback server log shows only the three expected fetches plus listing probes; Kodi's only outbound attempt (`mirrors.kodi.tv`) failed to resolve. Services stayed off. The shutdown log has `failed to stop script.build.manager (may have ended)` (info level, not investigated).
- Closeout: Kodi exited gracefully through Power Options → Exit; the loopback server stopped (no listener on 8099); quarantine `parked` and restore `restored` completed; AF3 `(16777220, 442000438)` verified against the journal (7 records, original path absent) and the independent backup (`diff` rc 0); disposable state retained in `.bm-profile-isolation-c636c8c9…`, `.bm-fresh-profile-c636c8c9…`, `portable_data.bm-evidence-c636c8c9…` (they block a new isolation operation until archived).
- Next decision for the Supervisor: a native Create/Install/Repair pass needs a profile where Create can capture offline (capturable exact artifacts for every includable add-on and skin, or an accepted fixture build in the library before launch) because the accepted launch route allows one clean first launch only.

## December 8 checkpoint — FINAL PACKAGE NATIVE QUALIFICATION: PREPARED, STOPPED AT A SCOPE DECISION (no launch, no profile created)

- Done: Dec 8 operation `f313fe37…` retired by verified same-volume archival (`/Users/eengert/Documents/Kodi/backups/d034-ux-native-redlight-retirement-f313fe37-20261208/`: three directories, journal last, inventories match, no deletion, historical and evidence directories unchanged). AF3 `(16777220, 442000438)` verified identical to its independent backup; Kodi stopped; no `.bm-*` isolation entries remain.
- Done: local rehearsal repository assembled at `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.0-final-package-local-repo-20261208/served/` from the November 23 `bmlocal` repository add-on (byte-identical zip) and the final package (SHA-256 `259c4c92…c1566`, served bytes identical); `range_server.py` (SHA-256 `b602748d…a25b`, binds `127.0.0.1:8099` only) briefly run, HTTP 206 and full-body identity confirmed, then stopped (no listener left). This is local rehearsal, not published-repository qualification.
- Stopped before any profile bootstrap or launch because the accepted launch route cannot carry the requested S3/S5 scope. Initial admission (`bm_redlight_admission.launch_admission`) accepts one clean first launch; a second launch is admitted only for the Red Light pending-restart state, so S1 to S5 must fit one Kodi session. `clear_transactions` and `coordinator_guard` refuse any pre-seeded transaction or hold file, so Needs Attention cannot be staged. The October artifact-decision and blocked-missing-package fixtures were hand-built `BuildLibrary.register` records derived from an already-applied build; no repository tool builds them for a fresh profile, so they need new reviewed fixture construction.
- Eric chose to return to the Supervisor rather than run a reduced set. Decision needed: (a) accept a reduced single-session run (S1, S2, ordinary S3 via GUI drift, S4, S5 Status/Settings/Help) with the three paths resting on October live evidence and offline tests; or (b) authorize fixture construction and any admission change first.

## December 8 checkpoint — FINAL BETA PACKAGE (supersedes the "frozen beta package" section below; documentation only, no publication)

- The earlier 90-member scratch package (SHA-256 `c2f5dbdc…c1566`, `bm-0.1.0-frozen-package-20261208/`) is retained unchanged and is superseded. It lacked `LICENSE.txt`, and its rehearsal bypassed the release-manifest and zip pins.
- Final package: `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.0-final-package-20261208/scratch-repository/omega/zips/script.build.manager/script.build.manager-0.1.0.zip`, 780592 bytes, SHA-256 `259c4c92d6d8020e58935018d4bd9969f9dc91d4d066ab8b84e97f744a34e5b9`, 91 members. Frozen product `73cf24d8`, version 0.1.0, unchanged builder blob `d91ce24d…`, stage manifest `23e91782…`.
- Difference from the earlier package: exactly one added member, `LICENSE.txt` (MIT, "Copyright (c) 2026 Eric Engert", 1072 bytes, SHA-256 `ca0350107113d44094ac39ec1dfe17353a209b5a9ffde1a45cec59e6a68550d4`, git blob `ea2fd6c6…`, byte-identical to the frozen commit). The other 90 members are byte-identical to the earlier package and, except `addon.xml` (canonically equal, re-serialized by the builder), to `git show 73cf24d:<path>`. Icon SHA-256 `207c44a0…628d23`, 512x512. The synthetic `bm022-fixture` file stays excluded.
- Process: (1) an explicitly unqualified generation run (`UNQUALIFIED_CANDIDATE_GENERATION`) observed the three candidate-specific values and produced the artifact, independently verified as above; (2) pins set from that run: release manifest `312169abd7e44fbc5d4b5978336848b5fae396a94474d07ad66e47ee74b4aa6c`, zip size 780592, zip SHA-256 as above, plus license blob, SHA-256 and size pins checked from Git; (3) a pinned rehearsal with the committed check expressions verbatim (`release_pin` twice, `product_zip_digest`) passed and rebuilt the zip bit-for-bit identical to the generated one; the only differences from the committed workflow are constants, paths, counts and the output copy placed after the pin checks (`diff-committed-vs-pinned-*.txt`).
- Negative checks (all refused with `rehearsal_refused`, no output tree created): wrong release-manifest pin (phase admission); wrong zip SHA-256 and wrong zip size (phase verification); wrong license SHA-256 and wrong license blob (phase admission). Two failed verification-phase workspaces remain under `/private/tmp/bm-release-workflow-*` by design (the tool never recursively deletes ambiguous failed workspaces).
- Metadata: `addons.xml` SHA-256 `3b89cd3e…94ae1` and `repository.eengert-1.0.0.zip` SHA-256 `5a0ee9bf…569ea86` are identical to the earlier build; MD5 file consistent (integrity marker, not a signature). Real distribution repository untouched (`281c2e7c…`).
- Native prerequisites are unchanged from the previous section; use this package, not the earlier one.

## December 8 checkpoint — FROZEN BETA PACKAGE BUILT (documentation only; no publication)

### Evidence attribution correction (Supervisor, 2026-12-08)

The accepted controlled D-034 Red Light run used staged product `8f4d84ae1b0a434e3c81044fe8fb24362bf8802a` (tree `79ab0cc0…`, 89 files; stage `d034-redlight-bm-stage-evidence-20261207/stage-20261207T174503Z-8f4d84ae1b0a`). The later run on staged product `73cf24d8` was observational after its protocol deviation. Both keep their Supervisor dispositions. The earlier freeze statements that D-034 evidence was "carried exactly (same product bytes)" were wrong and are replaced by this: `8f4d84ae` and the frozen `73cf24d8` differ in 10 product files (`default.py`, `service.py`, `session.py`, `frozen_install.py`, `install_workflow.py`, `update_repair_workflow.py`, `completion_presentation.py`, `restart_action.py`, `native_dialogs.py`, strings). Those files hold the restart/completion UX that has independent offline review acceptance, Eric's firsthand demonstration and the observational run, but no protocol-qualified native run. Red Light restoration and restart UX are not repeated, per Supervisor.

### Package (scratch, unpublished)

- Built by the sandboxed rehearsal workflow `tools/bm_release_workflow.py`, retargeted in a scratch copy (committed tools untouched) to the real stage manifest of `73cf24d8` (`d034-ux-stage-evidence-20261208/stage-20261208T211437Z-73cf24d80747/stage_manifest.json`, SHA-256 `23e91782ea2ba357d68ecb464b4bd8cfe6014fc7ff3415e1ef1ae4cb46365b64`; counts 91 source and 90 released; the old release-manifest digest and zip-digest pins were bypassed because they cannot exist for a new candidate, and replaced by the independent verification below). Builder `scripts/build_repository.py` blob `d91ce24d8ae4f88387e017446f194f3d1e2acab7`, SHA-256 `d75f55d9246e1cb120e7bfc03c04d36bab23d43c2ae6f8a2b78b07d7012606cb`. Distribution repository HEAD `281c2e7c…`, unmodified.
- Location: `/Users/eengert/Documents/Kodi/qualification-inputs/bm-0.1.0-frozen-package-20261208/scratch-repository/omega/zips/script.build.manager/script.build.manager-0.1.0.zip`; 779822 bytes; SHA-256 `c2f5dbdcba9ec5c31f6bf26f844fcc2cdb9688163dccc971c2cd8acb818c1566`; 90 members under `script.build.manager/`; zip test clean. Retained there: `rehearsal.json`, `package-inventory.json`, `SHA256SUMS`, the retargeted workflow, the list of 242 repository files that are not packaged.
- Metadata: `omega/zips/addons.xml` SHA-256 `3b89cd3eee4a1ad7b111b168f5e87906a5eb9982384bc316da461f5198d94ae1`, MD5 file `df250f1fbd603abda6550ade893270c3` (an integrity marker, not a signature); `repository.eengert-1.0.0.zip` SHA-256 `5a0ee9bf94e900ed4c7f09a2eff82b2f36c7854fd45796a4c6bb2e564569ea86` (the existing repository add-on, a single `addon.xml`, identical to the published one).
- Verified independently of the workflow: all 89 packaged files other than `addon.xml` are byte-identical to `git show 73cf24d:<path>`; `addon.xml` differs only by serialization (canonical XML equal); id `script.build.manager`, version 0.1.0, requires `xbmc.python 3.0.0`, extensions `xbmc.python.script`, `xbmc.service`, `xbmc.addon.metadata`; the index entry equals the packaged `addon.xml`; no tests, tools, docs, agent or evidence files, bytecode, private keys, tokens, emails or home paths (two hash-pin strings and a URL only); the one synthetic fixture `resources/config/packages/bm022-fixture/package.json` is excluded by the earlier Supervisor approval. Icon in the package: SHA-256 `207c44a0…628d23`, PNG 512x512.
- Observations, not defects fixed: `LICENSE.txt`, `README.md` and `changelog.md` are not in the package (same as earlier accepted rehearsals; the builder packages the staged product set). The zip file mode is 0600; serve a readable copy. The package version is still 0.1.0, identical to the November test zip, so a profile that already holds 0.1.0 will not see an update.

### Final native pass readiness (S1-S5; not started, no authorization yet)

Local rehearsal is not published-repository qualification. The loopback rehearsal tests the same package bytes and Kodi's install path; the published-repository pass (GitHub Pages metadata, real update path) still needs separate publication authorization and its own short install check.

- S1 Package/identity: install the repository add-on, then Build Manager from "Install from repository"; confirm name, version, custom icon and metadata in Kodi; open Help.
- S2 Create (bounded preservation evidence collection, not a D-032 waiver, no A15 or practical-preservation PASS claim): ordinary supported Create, then one Create conflict or failure; take strict before/after inventories with the existing host-side inventory mechanism, classify every difference under D-032 (the reviewed comparator for uptime and texture-cache maintenance only), preserve strict results, list unwitnessed scopes as limitations.
- S3 Install, ordinary non-restart: plan review, explicit confirmation, artifact decision (Skip), blocked missing package, truthful result.
- S4 Update/Repair and Verify: no-op, one supported repair, a second-run no-op, truthful verification.
- S5 Status, Settings, Help and Needs Attention in Estuary, error states, then a residual-state check (no transaction, hold or lock residue) and AF3 restore.
- Not repeated: Red Light restoration, restart/completion UX.
- Prerequisites: (1) Supervisor authorization naming target and actions; (2) archival retirement of the December 8 UX operation's isolation directories, because the guard refuses a new isolation operation while they exist; (3) a reviewed local `bmlocal` repository add-on and the November 23 range-capable `range_server.py` (HTTP 206 required: the November crash followed a server that could not deliver ranges), loopback only, started only inside the authorized task; (4) public qualification fixtures for the S3 artifact-decision and blocked paths on a fresh profile (the October fixtures lived in earlier profiles); (5) a fresh disposable profile through the existing isolation and bootstrap tools; (6) no manual relaunch and no normal Kodi at any point.

## December 8 checkpoint — BETA CANDIDATE FROZEN (documentation only; supersedes the candidate-selection and baseline statements below)

### Frozen product identity

- Product source: commit `73cf24d8074715660f9485ab749b0dd3e1f289bd`, repository tree `0137c57eda57fd6b5a889fa7ae03fb13e0c62ac1`. This is the Red Light / restart-completion UX product that Supervisor accepted.
- Verified at HEAD `8787c54`: `addon.xml`, `default.py`, `service.py`, `LICENSE.txt`, `changelog.md` and `resources/` (including `resources/images/icon.png`, SHA-256 `207c44a0474e7e370cf6d210c7646ce243c704a0694ef422c12bd51401628d23`) have identical git object ids to `73cf24d`. `git diff 73cf24d HEAD` touches only `tools/bm_profile_isolation.py`, `tools/bm_redlight_admission.py`, `tests/test_bm_redlight_admission.py` and `.orchestrator/HANDOFF.md`. Those commits are qualification tooling and documentation, not product. Package version stays 0.1.0 (no bump authorized).
- Package builder `/Users/eengert/Documents/Kodi/repository.eengert/scripts/build_repository.py`: git blob `d91ce24d8ae4f88387e017446f194f3d1e2acab7`, unchanged since the November 20 and 23 packaging rehearsals.

### Final automated validation (HEAD 8787c54, guarded runner `tools/offline_test_suite.py`, no exclusions)

- Ran 5672 tests in 1401.8 s, exit 1: 10 failure entries and 3 errors (9 distinct test methods; 5663 methods passed, 0 skipped). The 5669 count at `73cf24d` is the earlier baseline; the extra tests are the case-insensitive lock tests added later. The 3156-test baseline is obsolete.
- Every failing method was re-run outside the guarded runner (plain `python3 -m unittest`, same HEAD): all 13 selected tests passed. The causes are demonstrated, not assumed: the runner's kernel policy blocks `/bin/ps` execution (`process_listing_failed`, 8 methods: `bm_test_app.TestRealProcessIdentity` x5, `TestRealPsAndLsof`, `TestRealVanishedProcess`, and `bm_sandbox_launch.StatusProbeTests` through the same ps path) and blocks nested `sandbox-exec` (`item8_network_isolation.NetworkIsolationProfileTests`, empty probe output). No product regression. This is not a clean full-suite PASS; it is a run whose only failures are demonstrated runner-environment blocks.
- Evidence: `.qualification-evidence/beta-freeze-20261208/` (`full-suite.log`, `isolated-unguarded.log`, `SHA256SUMS`; the directory is git-excluded).

### Evidence rebinding (product bytes changed since each evidence candidate)

Product files changed from each candidate to `73cf24d`: `4a02b833` 71; `a6f4dab`/`7b625cc` 60; `9f686dc`/`afb774b` 23; `99927bb` 13; `dcdae7bc` 11; `13aa8f2` 10 (all restart/completion UX: `default.py`, `service.py`, `session.py`, `frozen_install.py`, `install_workflow.py`, `update_repair_workflow.py`, `completion_presentation.py`, `restart_action.py`, `native_dialogs.py`, strings).

| # | Item | Original evidence | Disposition |
|---|------|-------------------|-------------|
| 1 | Candidate | none single | PASS: frozen above. The package from this exact product is not yet built. |
| 2 | Restart/resume/recovery | offline reviews accepted; D-034 controlled native on staged product `8f4d84ae` (restart UX offline-reviewed and observed at `73cf24d`); non-restart Install/Update/Repair live on `a6f4dab`, Create/Install/Verify on `9f686dc` | PARTIAL: restart path carried (same product bytes, D-030/D-034). Ordinary non-restart Install and Update/Repair ran on older bytes; the 10-file UX change touched `install_workflow.py` and `update_repair_workflow.py`, so re-observe in scenarios S3 and S4. |
| 3 | Frozen install/artifact truth | backend `4a02b833`; artifact decision and blocked live on `a6f4dab`; Red Light frozen install on `8f4d84ae` | PASS carried for backend and the D-034 frozen install; decision and blocked presentations re-observed in S3. |
| 4 | Config/skin/private resources | D-034 Red Light controlled native on `8f4d84ae` (Supervisor accepted); skin fix `13aa8f2` is included in it | PASS by Supervisor disposition; NOT by byte identity (see attribution correction). Do not repeat. |
| 5 | Truthful final validation | backend `4a02b833`; Verify on `9f686dc` | PARTIAL: status and verify code changed after both; re-observe success and failure verification in S3/S4/S5. |
| 6 | Second reconciliation | backend Oct 6; no-op on `a6f4dab` | PARTIAL: re-observe a second-run no-op in S4. |
| 7 | No harmful residual state | D-034 terminal verification and AF3 restore (controlled run on `8f4d84ae`; UX run on `73cf24d` observational) | PASS for Build Manager state; re-checked at the end of the final pass. Normal Kodi is not inspected by Claude; the user's December 8 launch of normal Kodi is not evidence of Build Manager damage. |
| 8 | Complete user-facing workflow | October UI live proofs predate the November redesign | OUTSTANDING: one native pass on the final package (S1 to S5). |

D-032 Create preservation: the A15 native Create-conflict run was never executed and its evidence gates (U1 to U4, S4, S8, S9) stay open. Do not reopen that infrastructure. Reconcile within the D-032 text: scenario S2 includes one bounded Create-conflict failure with strict before/after inventory, every difference classified, unwitnessed scopes reported as limitations, and no A15 PASS claimed. This needs Supervisor confirmation that it satisfies the plan's data-preservation gate. D-029 (interrupted-Create recovery) and D-030 deferrals are unchanged.

### Package readiness

- November 23 repository-install test (`.qualification-evidence/bm-repo-install-test-20261123/`): the first Kodi process crashed (SIGSEGV, `EXC_BAD_ACCESS`) on the main thread inside Kodi's own `CAddonInstaller::InstallFromZip` failure-logging call. The log shows `Requested range was not delivered by the server` from the ad hoc loopback HTTP server just before. All top frames are Kodi core; none are Build Manager. The retry used `range_server.py` (HTTP 206 responses): the log shows the repository zip, `addons.xml`, the icon and `script.build.manager-0.1.0.zip` fetched, and the final inventory shows `addons/packages/script.build.manager-0.1.0.zip` and Build Manager add-on data. No verdict was recorded.
- Conclusion: no demonstrated package or product blocker. The crash points to the test harness server and a Kodi core failure path, not Build Manager. Whether the retry completed a full install is an inference from the inventory. A new ordinary package-install test on the final package resolves the uncertainty. The repository checkout has no Build Manager package published (`omega/zips/script.build.manager` absent), as expected.

### Shortest remaining qualification sequence

1. Supervisor authorizes package build into a scratch repository (no publication) from an export of `73cf24d` using the unchanged builder under the existing sandboxed rehearsal workflow. Verify zip contents equal the frozen tree, icon hash, metadata.
2. One fresh disposable Test.app profile with a range-capable loopback repository. Install the repository, then Build Manager, through Kodi. This is the only item 8 pass; do not run a separate staged frontend pass first.
3. On the installed package, scenarios: S1 package, icon, metadata, Help; S2 ordinary Create plus bounded Create-conflict with D-032 inventory; S3 ordinary non-restart Install with plan review and confirmation, artifact decision, blocked path; S4 Update/Repair, then a second-run no-op; S5 Status, Settings, Needs Attention under Estuary; then final residual-state check and AF3 restore.
4. Not repeated: Red Light restoration, restart/completion UX, offline reviews (same product bytes).
5. Publication to the Eengert Repository requires separate authorization after acceptance.

### Boundaries and deferrals (unchanged)

Normal Kodi and its profile are off-limits including read-only metadata inspection. Portable Test.app only. D-029, D-030 (except the D-034 Red Light scenario), D-032, D-034 apply. No push, `matrix` mutation, Agent Handoff or publication.

## December 8 checkpoint — AUTHORITATIVE: beta exit reconciliation (documentation only)

Head `ebad21351fbe8ca02e4ce4fc2e05ca95f4d43a20` on `agent/claude`, local and unpushed, nothing integrated into `matrix`. This section supersedes the November 24 "nothing is qualified" and "next technical task" text below and the stale "Next step" section at the end of this file.

### Supervisor acceptance decisions (2026-12-08)

- Accepted: the December 8 D-034 controlled native Red Light restoration; the restart/completion UX implementation (`cb638e1` through `73cf24d`); all independent offline reviews; Eric's firsthand successful interactive UX demonstration; the offline terminal verification and AF3 restoration of the follow-up attempt.
- The follow-up controlled native UX attempt remains **NOT PASS as a protocol-qualified run**. Keep accepted interactive UX behavior distinct from controlled runtime qualification. Do not repeat the Red Light installation.
- Recorded deviations in that attempt: (1) Eric manually relaunched Kodi instead of the persistent controller performing the authorized relaunch; (2) Eric confirmed he opened the normal Kodi.app (about 17:00) before the Test.app relaunch; (3) Claude listed modification times in the normal Kodi profile directory (read-only, names and mtimes only, no contents). Normal Kodi and its profile stay strictly off-limits, including read-only metadata inspection. The second run's log has no network lines, which does not prove network isolation. AF3 was quarantined and restored, verified against the journal and the independent backup, with all evidence retained. Evidence: `/Users/eengert/Documents/Kodi/qualification-inputs/d034-ux-*-20261208/`.

### Eight-item matrix (details in the task report)

| # | Item | Disposition |
|---|------|-------------|
| 1 | Clean trustworthy candidate | OUTSTANDING |
| 2 | Supported restart/resume/recovery | PARTIAL |
| 3 | Frozen install/artifact truth | PARTIAL (accepted backend evidence, needs candidate binding) |
| 4 | Configuration/skin/private resources | PASS (Red Light D-034 accepted by Supervisor) |
| 5 | Truthful final validation | PARTIAL (accepted backend evidence, needs candidate binding) |
| 6 | Second reconciliation | PARTIAL (accepted backend evidence, needs candidate binding) |
| 7 | No harmful residual state | PARTIAL |
| 8 | Complete user-facing workflow | PARTIAL |

### Limitations

- Evidence is spread across candidates: `4a02b833` (backend baseline, second reconciliation), `a6f4dab`/`7b625cc` (October live UI paths), `9f686dc` (November 16 Create/Install/Verify), the staged `73cf24d8` product (December Red Light and UX). About 60 product files changed after `7b625cc`, including the November UI redesign and the December restart/completion UX. No single exact candidate carries all evidence.
- Live restart/resume demonstrations other than the D-034 Red Light scenario stay deferred (D-030). Advanced interrupted-Create recovery stays post-beta (D-029).
- The December 8 completion dialog's title, text and OK were not captured by the controlled run; the Exit Kodi action is known from Eric's report. Normal Kodi activity on December 8 means the real profile's state cannot be asserted by Claude.
- Item 8's October live proofs ran on older UI; the Estuary pass and second-run/no-op presentation on one final candidate are not recorded. The November 23 repository install test (`.qualification-evidence/bm-repo-install-test-20261123/`) holds a crash report and no recorded verdict here. The November 12 full-suite run on `afb774b` was FAIL (classified as environment-blocked, order-sensitive and one stale expectation, no product regression identified); the earlier 3156-test baseline (2 failures, 4 keychain errors, 5 skips) is OBSOLETE; the current full-suite result is in the freeze section above.
- Publication to the Eengert Repository and repository-distributed qualification: not done, not authorized.

### Remaining mandatory work, in order

1. Designate and freeze one beta candidate commit; record its tree identity and re-run the full suite once, classifying known environmental failures.
2. Re-bind accepted evidence: one reviewed table mapping items 2, 3, 5, 6, 7 to the frozen candidate (unchanged product bytes versus changed bytes), with a native re-run only where product bytes changed on the exercised path.
3. One native Test.app pass of the final candidate over Create, Install, Update/Repair, Status, Settings, Help, Estuary, error states and a second-run/no-op, for item 8.
4. Resolve the November 23 repository install test outcome; then the Eengert Repository package build, publication (separately authorized) and install/update qualification in portable Test.app.
5. Supervisor acceptance of item 8; only then, a separately authorized normal Kodi/Shield task.

Post-beta or optional: a protocol-qualified repeat of the restart UX run (only if Supervisor wants it as a controlled result), qualification-infrastructure maintenance, D-030 restart demonstrations, D-029 recovery.

## November 24 checkpoint — Red Light restoration is a pre-beta requirement (D-034)

- Eric decided that native Red Light settings restoration must be demonstrated before the initial beta is accepted (D-034; plan section "Red Light restoration is a mandatory native beta result"). Narrow exception to D-030; other restart-producing demonstrations stay deferred. Nothing is qualified yet and no native step is authorized.
- State: offline transfer utility PASS at `9d8c552` (one staging attempt per fresh profile). Sandbox launcher `9f11d46` is PARTIAL, production-blocked (no admission verifier) and not independently accepted. Exact Kodi GUI under `sandbox-exec`, resolver containment and the control-channel policy (TCP 9090 is unauthenticated) remain unverified.
- Read-only reconciliation found a contract gap between existing profile authority and the Red Light path. `tools/bm_profile_isolation.py` preserves the original to `portable_data.bm-original-<opid>` and parks the fresh profile to `portable_data.bm-qualified-<opid>` with hash-chained records in `.bm-profile-isolation-<opid>/`; it creates no fresh profile and writes no disposable marker or device-UUID binding. `tools/bm_item8_transfer.py` instead authenticates a destination by a self-written `.bm-disposable-profile.json` marker and an adjacent `portable_data.af3-preserved`, and `docs/ITEM8_NATIVE_REDLIGHT_PREPARATION.md` section 5 describes a manual `ditto`/`mv` swap that the helper does not use. The launcher's `Operations.admission()` has no implementation. Also, the helper's `park` refuses a profile holding transaction, hold or `applied-publication.json` artifacts, which a profile that has run the Red Light Install can contain, so restoration of the original by the helper may be blocked after a real run.
- Smallest next technical task (offline, read-only against the live profile): one reviewed adapter that reads the isolation helper's verified records for an operation ID and derives, from them alone, (a) the disposable-profile authentication the transfer utility needs and (b) the launcher's `Admission` (profile identity bound to the helper's `preserved` phase and the fresh profile's evidence), replacing the self-written marker and the manual swap in the preparation doc. Decide in the same task how the helper restores the original when a run leaves transaction artifacts. Needs independent review before any live use.

## November 20 checkpoint — A15 ready for Eric authorization

- Recovered original Codex PASS for the S5 byte-witness correction at `6bf489b` and original Claude PASS for the S6 D1 documentation correction at `735b847`. The original November 18 Codex review sequence closes historical condition 2. The `adaaf9c` re-review left one S5 export-mapping blocker, and the one-row `d9caf8b` re-review passed. The run card records exact original references, hashes and verdict scopes.
- The next step is Eric's separate authorization for one pinned portable Test.app Create-conflict attempt, including adapter 0.0.17, physical operator input, bounded evidence collection and first use of the approved authenticated PID-bound HTTP quit. Fresh admission, the pre-READY log baseline, actual S4–S9 evidence and independent sealed-ledger adjudication still apply. No native result has been established.

## November 20 checkpoint — A15 U1 installed identity VERIFIED

- Stopped admission and final Git-bound verification bracketed the comparison. The installed x86_64 Kodi 21.3 build `20251031-a3a448d26b` exactly matched the signed Team Kodi release executable, SHA-256 `565ed77a5279df1d34586ba86bf59d81007d125e6593b18866b139718e4bad3c`. All 105 upstream Estuary XML files matched the release and reviewed commit. No portable Estuary override was present. The installed-only XML and include check are recorded with the original observations in `.qualification-evidence/a15-u1-installed-identity-20261120T130255Z/`. The SHA-256 of its `SHA256SUMS` is `6b1a1d4b725f2d96e3faa287b60528c026270a1fff5b3711226020ba1d7c648e`.
- The U1 checkpoint left the historical review references and separate native authorization pending. The reconciliation above closes the historical review references.

## November 19 checkpoint — A15 controlled stage PASS

- Consolidated Claude review PASS for `130833d4..fdb24bb`. One durable supported stage of `99927bb81f7503837032d1e6a49d67d46c468970` used the approved unchanged config. Independent stopped verification had checked/ok Git binding and matched 89 product files and all five adapter 0.0.17 files. Adapter tree SHA-256 `98bc8125d1761ddca9fd2f5d8a785a7b712f44cd0c9069dfb6f7328b491dd2b2`.
- Manifest `/Users/eengert/Documents/Kodi/worktrees/script.build.manager-codex/.qualification-evidence/a15-instrumented-stage-20261119/stage-20261120T024407Z-99927bb81f75/stage_manifest.json`, SHA-256 `b104fcf93c25a4a4ea2cab92425a0d1f1b044621065217229960d0b7e28e2073`. Original helper outputs, source binding, checksums and verified replaced-tree backups are retained in the new evidence directory.
- At staging, supported verification identified stopped Kodi 21.3 build `20251031-a3a448d26b` from its Info.plist. The November 20 checkpoint records the subsequent executable and Estuary identity binding.

## November 19 checkpoint — A15 evidence collection candidate

- Source candidate `99927bb81f7503837032d1e6a49d67d46c468970` adds bounded staging/cleanup, actual store-branch, native root, startup recovery and stopped-path observations. Product tree SHA-256 `431adf98e258de0109f45ec57cfcca53df5004f8f29219b473ba232d30ee7167` (89 files). The driver adds fixed supplemental stopped codes. Accepted comparison, S7 and verdict logic are unchanged.
- The exact source candidate passed 806 guarded tests covering the new observations, Create, startup, publication, frozen artifacts, Build Library and preservation tooling. One independent delta review is next. Review the product/host collection, authenticate the U1 Kodi API effect argument for the installed build, and reconcile the outstanding review references. The card explains the actual-run requirements and remains BLOCKED.
- New source requires separately authorized controlled staging and a new Git-bound manifest; the five recovered `bbfbb7e` records remain historical. No current installation, launch, authorization of adapter 0.0.17 for A15, or native qualification is established.

## November 19 checkpoint — A15 offline run-card repair

- The authoritative Create-conflict run card now points to the authentic `bbfbb7e` manifest. Five byte-identical source records are retained under `.qualification-evidence/a15-pinned-stage-provenance-20261119/`, including the separate November 18 Git-bound verification. Current installed identity requires later authorized stopped verification.
- The card remains BLOCKED on the actual Create interpreter temp observation (U2). A separately reviewed observation route is required. Actual S4 acquisition, U1/U3/U4 evidence routes, missing S5/S6 review records and the external-adjudication review disposition, and Eric's authorization of the exact native sequence and adapter 0.0.17 remain open. The four full relayed report references are recorded.
- Next step is authorization for the narrow evidence-route work and recovery of the outstanding review references. Native execution and qualification remain pending.

## November 19 checkpoint — A15 S4 source justification

- The pinned private-off Create path builds empty public configuration and private declaration lists, skips protected configuration reads and overlay persistence, and returns from the public library conflict before selection. The S4 runbook argument also accounts for software-acquisition reads, path confinement, and startup and Kodi effects.
- S4 remains unresolved. Independent Claude review is next. A later authorized run must bind the argument to its exact candidate and the original L7 and correlated run records, including the actual acquisition and lifecycle bounds. No S4 witness or policy was added.

## November 19 checkpoint — A15 S6 documentation correction

- Codex corrected the runbook on `agent/codex` after the independent A15 S6 D1 documentation review returned NOT PASS on `161c80592e4468f3de2f5b85f12eb03da858d250`. Eric's approved D1 standard remains limited to the named Create conflict. This checkpoint supersedes the review next step below.
- S7 remains required independently. Acknowledged publication can pass the pending check and still reach startup recovery, locking, durability operations and an `applied.json` rewrite. U4 requires journal-absence continuity from preflight into startup or evidence bounding every admitted recovery branch. U1 covers Kodi API effects including input, progress, modals and result dialogs. U2 requires the actual Test.app Python temporary directory. U3 requires verified runtime destinations, real directory chains, BM-owned confinement and stability against redirection. All four evidence gates remain open. Historical unmanaged-add-on database mtimes establish metadata activity only.
- L2A binds scenario, candidate, source and pre-run records, the independent review reference and unresolved conditions. Tool observations, controller observations, operator attestations and reviewer judgments retain their distinct provenance. The empty template is hashed before READY, entries follow their original records, and the ledger is sealed after execution for independent adjudication. S6 remains unresolved.
- Next step is independent Claude review of the correction. Native execution, practical PASS and beta acceptance remain pending. The S5 byte witness, strict N6, S2 coverage and all other qualification gates still apply.

## November 19 checkpoint — A15 S6 policy clarification (documentation only, local, unpushed)

- Lane: Claude, `agent/claude`. Eric approved option D1 on 2026-11-19: a scenario-specific, BM-attributable S6 standard for the Create-conflict scenario only (Create `BM-ITEM8-INSTALL-20261015` 1.0.0, root `metadata.generic.albums` 1.0.20, private capture off, expected 32733). Recorded as a D-032 clarification in `.orchestrator/DECISIONS.md` and a dated addendum in `docs/A15_NATIVE_PRESERVATION_RUNBOOK.md`. The earlier Kodi-inclusive wording is retained as history, with pointers.
- Scope: documentation only. No product code, test, witness, schema or maintenance class changed. S6 is not marked MET: the addendum holds a reviewed-from-source BM write-set table, four unresolved attribution items (U1 to U4), and a ledger slot `L2A` that a future run must fill. Ambient Kodi and third-party add-on activity stays outside the claim. 32733 and a missing write call prove nothing.
- Required next: an independent Codex review of the cited write sites, their scope and the absence of unsupported source or causality claims, and of the distinction between BM-attributable and ambient changes.
- Remaining A15 gates (unchanged): qualification reviews of the comparator, driver validator and precondition; S4 justification; S8 and S9 dispositions; S5 adjudication under addendum G; operation and ledger correlation; the expected-result check; the PTY channel and operator arrangements; Eric's authorization of a separate native task. No native run, practical PASS or acceptance.

## November 19 checkpoint — A15 S5 byte-identity witness (offline, local, unpushed)

- Lane: Claude, `agent/claude`. Eric approved a scenario-specific D-032 clarification (see `.orchestrator/DECISIONS.md`, 2026-11-19; runbook addendum G). The offline implementation adds an Addons33 whole-file byte-identity witness to the acquisition session. It reports `after.addons33_bytes.status` (`BYTES_IDENTICAL`, `BYTES_DIFFERENT` or `UNVERIFIED`), the driver validates it, and the precondition assessment validates it and refines only the `S5_DATABASE` limitation reason.
- The assessment cannot promote `S5_DATABASE` to MET: it has no authenticated scenario context, and none was invented. Strict N6, the practical block schema and `NOT_DECIDED` are unchanged. Different or missing bytes are UNVERIFIED, never FAIL. No Addons33 maintenance class exists.
- `tools/bm_addons33_content.py` and its tests are a superseded, unwired experiment that never received a PASS. They are preserved unchanged.
- Not independently reviewed, no native run, S6/S4/S8/S9 unresolved, A15 not accepted. The Nov 15 line below that calls the comparator "not integrated" is historical: the offline wiring was retained on 2026-11-17.

## November 15 checkpoint — D-032 practical beta readiness

- Lane: Claude, `agent/claude`, local and unpushed. The production change is commit `7f83134` (pinned `xbmc.metadata` 2.1.0 passive support, D-028 pin updates and offline tests). The policy and documentation commit follows it on the same branch (see `git log`).
- `xbmc.metadata` support is passive registration only, per D-032. It proves no functional usability. The accepted 2026-11-14 native observation still binds to candidate `b71b408`, so it does not cover `7f83134`. A native Create to Install to Verify run on the exact reviewed candidate is required before the support is relied on in a qualification claim.
- A15 practical preservation contract is defined in `docs/A15_NATIVE_PRESERVATION_RUNBOOK.md` (D-032). It keeps the strict N6 comparison unchanged. Its comparator for the closed M1/M2 maintenance classes exists as an offline, in-memory module (`tools/bm_practical_preservation_comparator.py`), but it is not integrated and is not independently accepted. No native run occurred and A15 is not accepted.
- Item 8 remains OPEN. The D-030 deferrals, the publication block and the matrix block are unchanged. No push, merge or release was performed.
- Next, one of: independent review of `7f83134` and the documentation commit; an authorized native run that names its target and actions; or implementation and offline review of the M1/M2 comparator before any A15 native task.
- Out of scope, noticed and not changed: `BUILD_MANAGER_PROJECT_PLAN.md` line 79 still names adapter `0.0.15` and says "do not create 0.0.16+". That conflicts with D-031 (0.0.17).

## October 16 checkpoint — D-030 beta restart deferral

- Eric approved deferring live native restart/resume demonstrations for supported Install, Update and Repair operations when they require a genuine Kodi process restart. Their current qualification state is **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA**; the offline preparer and independent review evidence remain preserved as offline evidence only.
- Explicit approval record: In his October 16, 2026 ChatGPT Supervisor conversation, Eric confirmed the Install/Update/Repair scope in response to the question, "Do you explicitly approve deferring live native restart/resume testing for restart-producing Install, Update, and Repair operations until post-beta?" His verbatim reply was, "Yes, I approve all three operations being deferred". This authorizes deferring only live restart/resume demonstrations for restart-producing Install, Update and Repair operations.
- Red Light was investigated as a possible fixture. Its offline preparer and independent review evidence remain preserved. No Red Light live activation or transfer is authorized, and no safe live restart qualification scenario has been admitted or established. D-030 defers live restart/resume qualification for supported Install, Update and Repair operations that require a genuine Kodi process restart.
- Item 8 remains **OPEN** for its remaining non-deferred gates. D-030 does not accept Item 8 or change the other beta requirements.
- Repository publication and distribution qualification remain separate, open, and unauthorized by D-030. No normal Kodi or household-device operation is authorized.
- The next project task is to reassess the remaining beta exit gaps under D-030.
- This endpoint documentation change requires independent review and a separate deliberate decision before promotion to protected `matrix`; no merge or push is authorized.

## Operating mode

- **Manual relay** (D-025): ChatGPT plans and reviews, Eric relays one bounded prompt at a time, and Claude or Codex executes exactly that prompt and reports back. No agent selects the next project task.
- ai-supervisor is retired cold storage. Do not start, resume, reinstall, or depend on it.
- Working lane: **Codex**, `agent/codex`, worktree `/Users/eengert/Documents/Kodi/worktrees/script.build.manager-codex` (Agent Handoff endpoints, D-026). Confirm live ownership with the status command below before relying on the lane.
- No push, release, or `matrix` integration by default. All `agent/codex` commits after `origin/agent/codex` are local and unpushed.

## Live Agent Handoff status (read first)

Read the live status before relying on lane ownership or issuing a mutation prompt:

```bash
AGENT_HANDOFF_PROJECT=build-manager /Users/eengert/Documents/Kodi/agent-handoff/src/agent_handoff_controller.sh status
```

- The command is read-only apart from a bounded fetch of `origin/matrix`. Do not run `continue`, `set-active-agent`, or any other Agent Handoff operation without Eric's explicit request (D-026).
- `AGENT_HANDOFF_PROJECT=build-manager` is required. Without it the controller falls back to a saved project state or to the `backup-pro` project.
- **Live output overrides this snapshot.** Last recorded check, reported in the 2026-10-08 icon task prompt: current agent `claude`; `agent/codex` at `67c0a9e`, clean, ahead; `agent/claude` at `f97ca32`, clean, ahead; Antigravity unavailable.

## Current milestone

**Build Manager macOS Beta Qualification.** The finish line is the eight-item Beta exit checklist in `BUILD_MANAGER_PROJECT_PLAN.md`.

- Items 1-7: earlier accepted backend qualification evidence remains preserved. D-030 separately defers only live native restart/resume demonstrations for supported Install, Update and Repair operations that require a genuine Kodi process restart; their status remains **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA**, and the deferral does not erase or recast that earlier evidence.
- Item 8 (complete user-facing workflow through the Kodi UI, including Estuary, error states, and second-run presentation, tied to an exact candidate): **OPEN**. Not accepted. The 2026-10-08 evidence consolidation (`.qualification-evidence/item8-evidence-consolidation-20261008T232026Z/`) remains historical evidence, not Item 8 acceptance; its live restart/resume gaps for supported Install, Update and Repair operations that require a genuine Kodi process restart are deferred by D-030, and the remaining non-deferred gaps must be reassessed.
- Status applied-versus-selected presentation gap: **CLOSED IN SOURCE** (product commit `5d2bf55`, with the independent-review label correction in `65ef014` the private-identifier boundary correction in `bc6d596`, its per-build scope correction in `ca41133`, and the explicit `"default"` overlay-ID correction in `d3b0d13`). The Status source chain through `d3b0d13` is independently accepted. The exact `d3b0d13` live Applied-vs-Selected Status proof **PASSED** on Test.app (2026-10-09, evidence `.qualification-evidence/status-applied-selected-live-20261009T121603Z/RUN-SUMMARY-fixture-status.md`). Selected build `b` 1.0.0 was created as a **public qualification fixture through BuildLibrary APIs, not through Create UI**, and is **not** Create UI or Item-8 Create workflow evidence. It is retained as a second public build for later multi-build Item-8 work. The exact `d3b0d13` multi-build Install chooser live proof **PASSED** on Test.app (evidence `.qualification-evidence/status-applied-selected-live-20261009T121603Z/RUN-SUMMARY-install-chooser.md`): Install Build showed both `A` and `b` through the normal UI, `b` was selected and its declared profile chosen through the UI, and the B-bound review reported "Nothing needs to change". No Apply occurred and no durable install mutation occurred. Fixture `b` remains only qualification setup and is **not** Create UI evidence. Update / Repair Choose Different Revision live proof on exact `d3b0d13` **PASSED** on Test.app (2026-10-09; evidence `.qualification-evidence/update-repair-choose-revision-20261009/RUN-SUMMARY.md`). Its A2 `1.0.1` was a public qualification fixture through BuildLibrary APIs, not Create UI evidence. Update / Repair stayed authority-bound to applied A despite saved selection B, the alternate revision was session-only, and no Apply occurred. The installed Test.app MCP foreground-preservation smoke **PASSED** (helper issue **CLOSED**). The artifact-decision Item-8 gap is **CLOSED** (live Skip path on `a6f4dab`, below). The live Blocked/error-state presentation gap is **CLOSED** (blocked missing-package path on `a6f4dab`, below). The Needs Attention UI gap is **CLOSED** (live state, detail and corrected recovery guidance on `7b625cc`, see below). Live restart/resume qualification for supported Install, Update and Repair operations that require a genuine Kodi process restart remains **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA** under D-030; Item 8 remains **OPEN** for its other gates. Repository publication remains unauthorized and open.
- Beta Candidate phase exit (repository-distributed package, custom icon, install/update through the Eengert Repository, repository-distributed qualification): **NOT COMPLETE**.
- Do not describe beta qualification as complete.

## Product state

Package version in `addon.xml`: **0.1.0**. The "BM 0.0.15 candidate" wording in earlier handoffs is historical.

- **Create Build:** implemented; previously qualified.
- **Install Build:** implemented; previously qualified.
- **Update / Repair:** implemented and independently reviewed. Live portable Test.app PASS:
  - verified no-op: Current / Healthy, no changes, no durable mutation;
  - supported enablement repair: `repository.eengert` disabled deliberately, enable-only review, re-enabled without reinstalling, second check Current / Healthy;
  - missing exact managed add-on restoration: `repository.eengert` 1.0.0 uninstalled deliberately, exact frozen artifact `5a0ee9bf94e900ed4c7f09a2eff82b2f36c7854fd45796a4c6bb2e564569ea86` restored, no Repository Current fallback, second check Current / Healthy.
  - Choose different revision, session-only, no Apply (exact `d3b0d13`, 2026-10-09): applied A 1.0.0 stayed the authority; the chooser listed A 1.0.0 (applied) and A2 1.0.1 but not B; the Desired 1.0.1 choice was session-only; Check for Changes returned Current / Healthy; durable applied, selection, publication, and transaction state were unchanged.
  - Healthy-wording correction (product commit `a6f4dab`, 2026-10-09): the no-change result said "matches the applied build" even when Check for Changes compared a session-only Desired revision. String #32911 now reads "No changes needed. Everything Build Manager checked matches this build revision. Nothing was changed." Choose Different Revision live qualification **PASS**, and the corrected live path **PASS** on the new exact candidate `a6f4dab`. Prior `d3b0d13` behavioural evidence still applies where product bytes are unchanged except this UI string. Evidence: `.qualification-evidence/update-repair-choose-revision-20261009/RUN-SUMMARY-healthy-wording-correction.md`.
  - Evidence: `.qualification-evidence/update-repair-noop-20261008T203627Z`, `.qualification-evidence/update-repair-enable-drift-20261008T205800Z`, `.qualification-evidence/update-repair-missing-exact-addon-20261008T211207Z`, `.qualification-evidence/update-repair-choose-revision-20261009`.
- **Install Build artifact decision (live Skip path)**: PASS on exact `a6f4dab` (2026-10-09). Public qualification fixture C (`BM-ARTIFACT-DECISION-20261009` 1.0.0, a synthetic add-on whose saved copy was deliberately absent, public-only, registered through BuildLibrary APIs) produced the genuine decision "The saved copy of plugin.video.bmartifactdecision is missing", offering Install the current version, Skip this add-on, and Cancel. Skip was explicitly chosen and carried into the review as an accepted skip ("Nothing needs to change"). Repository Current retrieval was **not** exercised. No Apply, install, publication or transaction occurred; A stayed applied and B stayed the saved selection. Fixture C is not Create UI evidence. Evidence: `.qualification-evidence/install-artifact-decision-skip-20261009/RUN-SUMMARY.md`.
- **Install Build blocked missing-package presentation (live)**: PASS on exact `a6f4dab` (2026-10-09). Public qualification fixture D (`BM-BLOCKED-MISSING-20261009` 1.0.0, with no recovery policy, reusing fixture C's validated public synthetic node and metadata, with its ZIP never imported) produced the normal Install Build result "Build Manager can't continue yet" with the blocker "The saved copy of plugin.video.bmartifactdecision is missing, and there is no safe way to get it." No artifact-decision chooser, no Repository Current, no Skip and no Apply was offered. Fixture D is not Create UI evidence. No recovery, preparation, download, install, publication or transaction occurred; A stayed applied and B stayed the saved selection. Evidence: `.qualification-evidence/install-blocked-missing-package-20261009/RUN-SUMMARY.md`.
- **Build Status Needs Attention (live, 2026-10-09)**: state and detail mechanics **PASS** on `a6f4dab`. The temporary typed `NEEDS_ATTENTION` restart transaction was qualification setup only, not evidence of a real failed install. Startup left it unchanged. Overall showed "Needs Attention" and its detail was truthful and secret-safe. Check Again changed nothing. The fixture was removed through the identity- and phase-checked `clear_expected`, and the durable state returned to baseline. The first recovery-guidance check failed: Help said "Open View Problem", and no such action exists. Corrected on the new exact candidate `7b625cc3aa58fcc4d50660172a4a67ada326fb4c` (product commit `7b625cc`, `#32308` Needs Attention subsection only, plus `HelpCopyTests`). Live recheck **PASS**: Problems & Recovery now reads "Open Build Status and select Overall", "Read the problem details", and "If it still needs attention, close Build Manager and try again later". Build Status showed "Overall: Needs Attention", and selecting Overall opened the same truthful detail. The temporary fixture was recreated, rechecked, and removed afterward, with durable state back at baseline. **Needs Attention Item-8 gap: CLOSED.** The Blocked/error gap remains CLOSED. Live restart/resume qualification for supported Install, Update and Repair operations that require a genuine Kodi process restart remains **NOT YET LIVE-QUALIFIED — DEFERRED TO POST-BETA** under D-030; Item 8 remains **OPEN** for its other gates. Publication remains unauthorized. Evidence: `.qualification-evidence/status-needs-attention-20261009/RUN-SUMMARY.md` and `RUN-SUMMARY-guidance-correction.md`.
- **Build Status, Settings, Help / Information:** native Kodi UI exists. Help H01-H10 was rewritten in plain language (BM-UI-002A). Not recorded here as fully item-8 qualified.

Offline Update / Repair chain: `866080ef9d687879fdcb02efa480e34ae34dff99`, `326e52d5b2d4e24f870d3ab11aadd61fc9b2c496`, `53f221986b6c76d5d13652421ac62f999c0c6aab`. NB-1 terminal-record coverage: `723c254b737446975e8c77e12b0ce7a62951ddbf`.

## Installed runtime candidate versus newer unstaged metadata

- The installed Test.app runtime candidate is now **`a6f4dabb12d0eefbe9d85c65563c40eba195c067`** (Update / Repair healthy-wording correction on top of `d3b0d13`). It was staged from exact Git objects, and the 2026-10-09 standalone and final Git-bound verifies confirmed `installed_equals_candidate` true. The earlier `d3b0d13` and `a2b1ffc` runs remain historical evidence.
- **a2b1ffc package/icon live smoke: PASS** (2026-10-08, portable Test.app, `.qualification-evidence/bm-testapp-package-icon-smoke-20261008T225641Z/`). It showed the corrected `addon.xml` metadata, the approved 512x512 custom icon in Kodi, the corrected summary, the native six-item menu, a clean exit, and no Build Manager durable-state mutation.
- Earlier live qualifications (Create, Install, applied association, Update / Repair) ran on earlier candidates. Their transfer to `a2b1ffc` is assessed in the consolidation evidence and is not assumed here.

## Remaining beta/package blockers

1. **Item 8, complete-workflow qualification: OPEN.** Durable Estuary and second-run/no-op evidence for the complete frontend, tied to one exact candidate, and reassessment of any other non-deferred gates are still needed. Live restart/resume qualification for supported Install, Update and Repair operations that require a genuine Kodi process restart is explicitly deferred to post-beta by D-030. The error-state gaps (artifact decision, blocked missing package, Needs Attention) are recorded as CLOSED above. The Update / Repair scenarios above are recorded. Create, Install, Status, Help, and Settings each have the closed gaps recorded above, but none is recorded here as complete across the full item-8 set.
2. **Custom icon: CLOSED** (`CUSTOM_ICON_ASSET_REQUIRED`). `resources/images/icon.png` is the approved custom Build Manager icon (512x512 PNG, SHA-256 `207c44a0474e7e370cf6d210c7646ce243c704a0694ef422c12bd51401628d23`), byte-identical to `matrix:resources/images/icon.png` (blob `65c70420507d3d218d570c65d773ec6fc07db5cd`). The live Test.app smoke on `a2b1ffc` showed it in Kodi. The former generic skeleton icon (SHA-256 `b908af8490f1ea6f16a2d9c2cc551c678c640c04df81a341dc79ec6d37817b8c`) no longer ships.
3. **Live package qualification of metadata and icon: CLOSED** on the exact candidate `a2b1ffc` (PASS; see the installed-runtime section).
4. **Eengert Repository publication and install/update qualification through it: OPEN and unauthorized.** Nothing in the 2026-10-08 consolidation task authorizes publication. It is blocked until Item 8 is accepted (`BUILD_MANAGER_PROJECT_PLAN.md`, Beta Candidate phase exit).
5. **Integration of this lane into `matrix`: not done.** It needs a separate, explicit decision. `matrix` already carries the same icon blob.

## Safety boundaries

- Authorized runtime target: **`/Applications/Kodi Build Manager Test.app` in portable `-p` mode only.**
- Default launch: `open -g "/Applications/Kodi Build Manager Test.app" --args -p`. `-p` is mandatory. Use foreground activation only when a specific validation task requires it.
- Standalone Test.app MCP interaction is qualified and supported. Use it only inside a named task.
- Forbidden for BM validation: normal `/Applications/Kodi.app`, and `/Users/eengert/Library/Application Support/Kodi`, including read or probe access.
- Household Kodi devices (Apple TV, Shield, Fire TV): mutation needs Eric's explicit authority naming the device and the action. Completing portable Test.app work does not authorize normal Kodi or device validation.
- No push, release, force-push, or history rewrite without explicit authorization. The only standing exception is the agent-switch push in D-026.
- Do not expose credentials, tokens, private overlay values, or secrets.

## Next step (superseded by the December 8 checkpoint above)

Historical: the next project task is to reassess remaining beta exit gaps under D-030. ChatGPT chooses the next bounded task and names its blocker. Open decisions for Eric and ChatGPT:

- when and how to integrate into `matrix`.

Do not restart Status, G1-G6, Create, Install, or Update / Repair implementation. These are implemented and recorded above. Reopening any of them needs a new bounded task that names a specific blocker.

## Stable references

- `BUILD_MANAGER_PROJECT_PLAN.md`: eight-item exit checklist and Beta Candidate phase exit.
- `.orchestrator/PROJECT.md`, `.orchestrator/WORKFLOW.md`, `.orchestrator/DECISIONS.md` (D-025 manual relay, D-026 Agent Handoff endpoints).
- `AGENTS.md`, `CLAUDE.md`.
- Approved backend baseline: `4a02b833178f5cb29e2b596985f1a8641ed3fa25`.

Ai-supervisor archives, `BUILD_MANAGER_SUPERVISOR_HANDOFF.md`, and old `.agent/**` records are historical evidence only. They do not override current Git or this file.
