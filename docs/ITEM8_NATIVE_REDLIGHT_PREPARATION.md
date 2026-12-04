# Native Red Light restart/restore: preparation (PENDING INDEPENDENT REVIEW)

Status: preparation only. No Kodi launch, no Test.app change, no network use.
Everything marked *proposed* is pending independent review and is **not admitted
for live use**. The sentinel-only fixture (`tools/bm_item8_fixture.py`) and all
lifecycle code are unchanged.

## 1. Offline transfer utility (`tools/bm_item8_transfer.py`)

Qualification tooling for a *disposable* profile only. It stages one reviewed fixture
and nothing else; it never selects a build, never touches applied, publication or
transaction state, and never prints a value.

* **Source is untrusted.** The source is snapshotted once and must equal, byte for
  byte, material regenerated from the pinned public archive for exactly one policy
  (sentinel-only, or the pending-review `mdblist.user` variant with `admit_variant`).
  Only the snapshot is published.
* **Destination is authenticated and re-verified before every write** through the trusted
  admission bridge (section 5): the descriptor being written is the helper-verified disposable tree
  (identity, journal head, original still verified), with an idle Kodi (a conclusive "not running"
  only) and no frozen/restart transaction. The public `stage(source, journal, *, operation,
  expected_device_uuid, admit_variant)` takes no root, marker, probe or admission argument and always
  verifies the real authorized Test.app profile itself. Self-written markers are not authority; the
  offline marker path exists only in the private `_stage` used by fabricated-profile tests, and it
  refuses the real profile path.
* **Writes are descriptor-anchored.** All destination I/O uses no-follow directory
  descriptors. The entry and registry bytes are those production
  `BuildLibrary.register` produced in an isolated scratch library during admission and
  are published only through the pinned library descriptor (production `_atomic`
  writer, under the library lock, registry re-checked immediately before replacement).
  A pathname substituted after authentication never receives a write.
* **Artifacts are exact ZIP+metadata pairs;** collisions and any lone/different file
  refuse before writing; identical pre-existing pairs are never rewritten.
* **Journal.** An append-only, bounded journal outside the destination records the
  destination identity, the intended write set and BEGIN/DONE per write; `complete`
  only after final verification. A BEGIN without DONE is evidence of an uncertain
  partial write. A permanent, single-use attempt marker `.bm-transfer-attempted` is created
  durably in the destination before the first write and is never removed by the tool.
  It means "attempted", not "incomplete": any later stage into that profile (any fixture,
  after success, failure or interruption) is refused with `DEST_STAGE_ALREADY_ATTEMPTED`,
  including for a malformed or symlinked marker entry. Only the journal's `complete`
  record establishes success; the marker alone proves nothing. One staging attempt per
  fresh disposable profile.

**Recovery is whole-profile restoration only.** No file-level rollback or unstage is
supported. An interrupted or uncertain disposable profile is preserved as evidence;
the original AF3 profile is restored by the swap procedure in section 5, with
independent identity and full-inventory verification of the restored original. This
document authorizes no live profile operation.

Limitation: a hostile same-user process swapping a verified directory between a check
and the next call is detected at the next write and at completion, not prevented.
Demonstrated only in isolated temporary directories: `tests/test_item8_transfer.py`
(24 tests).

## 2. Fake-value decision (proposed variant, `tools/bm_item8_fixture_variant.py`)

Candidate: `mdblist.user` = `BM_FAKE_NONFUNCTIONAL_USER`; no token, no refresh.
Evidence (pinned 2.6.8 source, read only, never executed):

* `modules/settings.py::mdblist_user_active()` requires `mdblist.user`,
  `mdblist.token` **and** `mdblist.refresh` all to differ from their defaults
  (`empty_setting`, `0`, `0`). The service `MdblistMonitor`
  (`service.py:207-227`) and every indexer/watched-status path gate on it.
* `mdblist.user` is written only by the OAuth flow (`apis/mdblist_api.py:558,581`),
  listed in preservation sets (`caches/settings_cache.py:35,1259`) and shown by
  the settings skin. It is never placed in a URL, header or request.
* Default `empty_setting` (`settings_cache.py:1665`), so applying it is a real,
  observable change; `pm.*` and tokens are untouched.

Conclusion: inert **while tokens remain at default** (source review, not runtime
proof). The variant has distinct build/overlay IDs, exact-equality admission (one
value only), and `inspect_source`/`stage` refuse it unless `admit_variant=True`.
It needs independent review and an explicit admission before any live use.

## 3. Router reachability and enforceable controls

`resources/lib/modules/router.py::routing` uses `exec('Navigator(params).%s()' ...)`
on the `mode` parameter. It is entered only through the add-on's
`xbmc.python.pluginsource` (`redlight.py`), i.e. a `plugin://plugin.video.redlight/?mode=...`
request. Callers: Kodi GUI navigation, JSON-RPC (`Files.GetDirectory`,
`Addons.ExecuteAddon`, `GUI.ActivateWindow`), builtins (`RunPlugin`) from other
add-ons or skins, and web-interface requests. The Red Light service
(`service.py`) does not route through it.

Controls (all must hold for both the pre- and post-restart process):

1. **Window**: Red Light is held disabled from install to the last configuration
   step; it is enabled only after verified configuration. Quit Kodi immediately
   after the post-activation checks. Whether Kodi serves `plugin://` for a disabled
   add-on is unproven; treat it as reachable.
2. **No UI interaction** with Videos/Add-ons; the harness issues only an allowlist
   of Build Manager RPC methods and never `plugin://`, `Files.GetDirectory`,
   `Addons.ExecuteAddon`, `RunPlugin`. Disposable profile uses Estuary only
   (no AF3 widgets).
3. **Interfaces** (set in the disposable clone's `guisettings.xml` before launch):
   `services.zeroconf=false`, `services.wsdiscovery=false`, `services.esenabled=false`
   (no unauthenticated TCP JSON-RPC on 9090), UPnP/AirPlay stay off. The
   authenticated web server stays on (the harness needs it): credentials remain
   required. **Residual**: it binds all interfaces; an in-sandbox inbound restriction
   could not be demonstrated (a same-host LAN-address connection was not blocked),
   so LAN reachability is mitigated only by authentication. Eric may additionally
   disconnect networking for the run.
   *2026-12 reconciliation:* the first native smoke (no Red Light) keeps the web server **off** as well and
   uses no host-side control; see `docs/D034_SERVICES_OFF_SMOKE_RUN_CARD.md`. This does not change product policy.
4. Red Light's code, `router.py` and safeguards are not modified.

## 4. Enforceable no-outbound-network method (proposed)

`tools/bm_item8_no_network.sb` is a macOS `sandbox-exec` profile that denies all
outbound network except loopback and denies the `mDNSResponder` socket (so DNS
cannot be forwarded). `tests/test_item8_network_isolation.py` proves it
without sending a packet (UDP `connect()` to RFC 5737 `192.0.2.1` is allowed
outside, denied inside; loopback allowed; resolver socket denied). Both launches
must use the identical wrapper:

```bash
sandbox-exec -f tools/bm_item8_no_network.sb "/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi" -p
```

Open items: the existing launcher uses `open -g ... --args -p` (LaunchServices),
which cannot be wrapped; the run needs a reviewed launcher variant or an operator
launch in Terminal. Kodi's behaviour under `sandbox-exec` is untested (a no-Red-Light
dry run on the disposable profile should precede the real run). Any launch outside
the wrapper is a STOP. If the wrapper cannot launch Kodi, the network gate is
unmet and the run does not proceed.

## 5. Authoritative future native sequence (nothing here has been performed)

Preparation and admission only. There is **one** procedure; the earlier `ditto` clone of AF3,
`portable_data.af3-preserved`, self-written disposable markers and manual swap-back are withdrawn.
Let `P` be the Test.app `portable_data`. Every mutating profile step uses the accepted
`tools/bm_profile_isolation.py` (`preserve`, `quarantine`, `restore`); none is done by hand.

1. Establish a stopped Test.app (conclusive census) and the approved source identities (Red Light
   package, Build Manager candidate, fixture, pinned launcher policy and executable).
2. Independently back up the original AF3 profile outside the app and verify the backup against
   the original (full inventory, identities, `services.deviceuuid`).
3. `preserve` the original with the isolation helper (it moves to `portable_data.bm-original-<op>`;
   the active path is now vacant).
4. **Create** the fresh profile with `tools/bm_fresh_profile.py` (`bootstrap(<op>)`; offline-tested only,
   pending independent review): constants only, new `services.deviceuuid`, Estuary, discovery and remote
   services (including TCP 9090 and WS-Discovery) off, empty `build-library/registry.json`, evidence in
   `.bm-fresh-profile-<op>/` (not an admission). Failure leaves everything retained and refuses a rerun:
   `quarantine` then `restore` recovers. If the active path is still vacant after a complete `intent.json`, run the
   gated `recover_vacant(<op>, confirm="recover-vacant-active")` first (creates only an empty placeholder;
   no manual mkdir). It also accepts an `intent.json` that is a torn (truncated) prefix of the record the operation
   would have written, treating its bytes as untrusted evidence kept unchanged; contradictory, extra or
   unrecognizable evidence is refused and needs a person. macOS cannot create-and-open a directory atomically,
   so a hostile same-user process that swaps in an indistinguishable empty directory inside the mkdir/open
   window is not detectable; every other substitution (rename-aside, older, writable, non-empty, after the
   final check or after `created.json`) is refused, and `invalidated.json` is recorded when `created.json` was
   already written. The resulting tree is still verified exact and is re-checked by admission.
   Then **witness** the creation: a genuinely new disposable Estuary profile at the vacant active
   location, recording its new identity and `services.deviceuuid`. **This creation is a separate,
   not-yet-existing prerequisite: nothing in the current journal proves it, and it has not
   happened.** The bridge can only show the tree is distinct from the original and carries no AF3
   content (`af3_disjoint`); it cannot show creation or a pristine default Estuary state.
5. Verify the bounded baseline inventory: no transaction/hold/publication artifacts, no inherited
   credentials or accounts, the approved bootstrap state (a `guisettings.xml` device UUID and an
   empty `build-library/registry.json`, which staging requires).
6. Admit and stage the reviewed fixture **once**: `bm_item8_transfer.stage(...)` calls
   `bm_redlight_admission.admit` for the real profile and writes only through descriptors bound to
   that verified tree; the `.bm-transfer-attempted` marker makes the profile single-use.
7. Before the first launch, take the exact `build_id` and `overlay_id` from the reviewed, staged fixture
   (never invented), and construct **one** launcher object:
   `ops = ProductionOperations(<op>, <uuid>, build_id, overlay_id)`. Use that same `ops` for the initial
   launch and the relaunch. The separately approved, sandboxed native Install is launched only by
   `result = bm_sandbox_launch.launch(ops)`; initial launch requires the strict clean-profile admission
   (the identifiers carry no authority there). Retain the genuine `LaunchRecord` it returns (`record = result.record`).
8. Verify the pending state (`QUIESCENCE_AWAITING_RESTART`, hold on the Red Light add-on only),
   confirm the process exited, and admit the **genuine relaunch** with the same object and the retained
   record: `launch(ops, prior=record)`. `ProductionOperations(<op>, <uuid>)` without the two identifiers
   cannot admit the relaunch. The bridge binds it to the same operation, tree identity,
   `services.deviceuuid`, executable and policy, accepts only that exact pending Install state (read
   with the production transaction parser, never cleared or advanced), requires the transaction's
   build, overlay and logical device profile to match the actual staged library entry it references
   (resolved read-only through the library API), and keeps the preserved original strict.
9. Verify supported continuation and the restored settings (without disclosing any value).
10. Quit; retain the disposable profile through `quarantine` (a dirty profile is expected) and
    `restore` the original; the quarantined tree is evidence, never "qualified".
11. Independently verify the original against its initial evidence and the step-2 backup.
12. Report PASS, FAIL or INCONCLUSIVE truthfully.

Bridge facts (`tools/bm_redlight_admission.py`): authority is the helper's hash-chained journal plus
fresh observation; the object is in-process, so staging and launch run in one session (a crash
needs a new `admit` on the still-`preserved` journal). Staging and launching use the same verified
identity string. The production transaction's library root must equal this profile's library path;
if Kodi writes an equal-but-differently-spelled path, relaunch refuses (fail closed) and is
INCONCLUSIVE, not weakened.

## 6. Remaining gates before a native run

* Independent review of the transfer utility, variant fixture, sandbox profile and
  this procedure; explicit admission of the variant (or use the sentinel fixture).
* A wrapper-capable launcher and a successful no-Red-Light sandboxed dry run.
* Decision on residual LAN reachability of the authenticated web server.
* Per `docs/ITEM8_AUTHORED_FIXTURE.md`: clean-destination proof (no inherited
  credentials/account-manager state), installed-tree before/after snapshot, STOP
  conditions, and `pm.token`/`pm.account_id` unchanged.
* Product Install workflow only; no bypass of admission, transaction, updater or overlay checks.

## 7. Next native steps

See the single authoritative sequence in section 5. None of it has been performed.
