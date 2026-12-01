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
* **Destination is authenticated and re-verified before every write:** exact path,
  device/inode of every directory, `services.deviceuuid`, a strictly validated
  disposable marker (`write_disposable_marker`, which binds the portable directory
  identity and requires the untouched `portable_data.af3-preserved` sibling), an idle
  Kodi (a conclusive "not running" only) and no frozen/restart transaction. The
  accepted live profile carries no marker, so it is refused.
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

## 5. Test.app preservation plan (Test.app untouched in this task)

Let `P=/Applications/Kodi Build Manager Test.app/Contents/Resources/Kodi/portable_data`.

1. Preflight: Kodi not running (`pgrep -f "Kodi Build Manager Test.app/Contents/MacOS"`),
   no `frozen_install_transaction.json` / `restart_transaction.json`.
2. Backup: `ditto "$P" "$BACKUP/portable_data"` (outside the app), then compute a
   full-tree SHA-256 inventory of `$P` and of the backup (regular files, modes,
   symlink targets); they must be identical. Record `services.deviceuuid`.
3. Swap: `mv "$P" "$P.af3-preserved"` then `ditto "$P.af3-preserved" "$P"`; call
   `tools.bm_item8_transfer.write_disposable_marker(P, expected_device_uuid=...)`; apply the interface edits of section 3 to the
   clone only. The preserved original is never launched.
4. Stage: `tools.bm_item8_transfer.stage(...)` into the clone with `expected_device_uuid`
   and a new journal directory outside the profile.
5. Restoration after the run (even if uncertain): quit Kodi, verify no process, then
   `mv "$P" "$EVIDENCE/portable_data.redlight-run"` and `mv "$P.af3-preserved" "$P"`;
   recompute the inventory of `$P` and require equality with the pre-run inventory
   *and* with the independent backup from step 2, and re-check `services.deviceuuid`.
   Nothing is deleted. This swap is the only recovery mechanism; there is no file-level
   rollback.
6. Uncertain transaction: leave the clone, journal and logs in the evidence directory
   untouched; do not clear it; still restore the original by rename.

## 5a. Admission bridge (supersedes the manual swap and the self-written marker for the real profile)

`tools/bm_redlight_admission.py` derives one in-process `DisposableAdmission` from the accepted
profile-isolation journal (`preserve` only; the helper's `bm-original-ID` layout replaces the
`.af3-preserved` rename) and fresh observation. The same object is passed to
`bm_item8_transfer.stage(admission=...)` (re-checked before every write; the real Test.app profile
path now refuses without it and never accepts a marker) and to
`bm_sandbox_launch.ProductionOperations(admission_provider=adm.launcher_admission)`.
It proves: original verified byte-for-byte; journal valid, un-advanced `preserved`; Kodi stopped;
active tree distinct, clean of transaction/hold/publication artifacts, expected distinct
`services.deviceuuid`, and **AF3-disjoint** (no non-empty file with the same path and bytes as the
original). It does **not** prove the tree was created fresh or is pristine default Estuary: no
existing record proves creation. The admission is not persisted, so staging and launch must run in
one process; a crash needs a new `admit` on the still-`preserved` journal.

## 6. Remaining gates before a native run

* Independent review of the transfer utility, variant fixture, sandbox profile and
  this procedure; explicit admission of the variant (or use the sentinel fixture).
* A wrapper-capable launcher and a successful no-Red-Light sandboxed dry run.
* Decision on residual LAN reachability of the authenticated web server.
* Per `docs/ITEM8_AUTHORED_FIXTURE.md`: clean-destination proof (no inherited
  credentials/account-manager state), installed-tree before/after snapshot, STOP
  conditions, and `pm.token`/`pm.account_id` unchanged.
* Product Install workflow only; no bypass of admission, transaction, updater or overlay checks.

## 7. Next native steps (not performed)

Backup and verify; swap to the marked disposable clone; stage the admitted fixture;
sandboxed launch; native Install; verify held-disabled state and
`QUIESCENCE_AWAITING_RESTART` with no private value applied; graceful quit; sandboxed
relaunch; confirm new process/session, matching transaction, hold, no Red Light
service; resume; verify initialization, `mdblist.user` applied, unrelated rows intact;
verify enabled only after success; no-op reconciliation; quit; restore by rename and
compare inventories.
