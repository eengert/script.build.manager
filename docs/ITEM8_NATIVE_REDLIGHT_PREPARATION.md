# Native Red Light restart/restore: preparation (PENDING INDEPENDENT REVIEW)

Status: preparation only. No Kodi launch, no Test.app change, no network use.
Everything marked *proposed* is pending independent review and is **not admitted
for live use**. The sentinel-only fixture (`tools/bm_item8_fixture.py`) and all
lifecycle code are unchanged.

## 1. Offline transfer utility (`tools/bm_item8_transfer.py`)

Corrected after the independent NOT PASS review of `cc66332`. It uses the production
`BuildLibrary.register`; everything else touching the destination goes through
directory descriptors opened without following links. It never calls `select()` at
the destination, never touches applied, publication or transaction state, and never
prints a value.

* **Source is untrusted.** `inspect_source` snapshots every source file once and
  requires the snapshot to equal, byte for byte, material regenerated from the pinned
  public archive (envelope, registry, frozen graph, artifacts and their metadata,
  overlay) for exactly one policy: sentinel-only, or the pending-review `mdblist.user`
  variant when `admit_variant=True`. Self-reported provenance is only cross-checked.
  Only the in-memory snapshot is published (no re-read of the source).
* **Destination is authenticated and re-verified before every write:** exact path
  (Test.app portable profile, or an explicit isolated root in tests), device/inode of
  every directory, `services.deviceuuid`, a strictly validated disposable marker, an
  idle Kodi, and no frozen/restart transaction. The marker is written only by
  `write_disposable_marker` after the swap; it binds the portable directory's
  identity and requires the untouched `portable_data.af3-preserved` sibling, owner
  and mode 0600. Process state must be *conclusively* "not running"; an error or
  ambiguity refuses.
* **Artifacts are exact ZIP+metadata pairs.** A lone ZIP, a lone metadata file or any
  difference refuses before writing. Identical pre-existing pairs are marked
  `identical`, never owned, never removed.
* **Durable operation record.** An append-only, hash-chained, size-bounded journal
  records the authenticated destination identity, the intended writes with per-file
  ownership, a validated registry backup, then `begin`/`done` per write.
  `complete` is written only after final verification. A `begin` without `done`
  remains visible as an interrupted write; nothing is guessed or cleaned up.
* **Publication is descriptor-anchored.** The entry and registry bytes are the ones
  production `BuildLibrary.register` produced in an isolated scratch library during
  admission; they are published only through the pinned library descriptor (production
  `_atomic` writer, under the library lock, registry re-checked immediately before
  replacement). A pathname substituted after authentication never receives a write.
  The evidence directory is likewise created through a verified parent descriptor.
* **Unstage** requires a `complete` journal and re-authenticates the destination
  (identity must equal the journalled one). Paths are rebuilt from fixed rules and
  journal content is never path authority (absolute/traversal paths are refused).
  Authority is re-derived, not read from the journal: the fixture is regenerated from
  the pinned archive, ownership is limited to claimed-absent files whose current bytes
  equal the canonical fixture bytes, and the registry must equal its exact post-stage
  content before it is replaced. Files are *moved* to a new evidence directory;
  interrupted unstage is tracked (`unstage-intent` / `unstage-begin` / `unstage-done`)
  and a resume first re-verifies every recorded `unstage-done` (evidence bytes and file
  identity, destination absence, registry phase, evidence-directory identity) before
  any new mutation. `unstage-complete` follows a full final verification.
  *Simpler alternative for Supervisor decision:* drop `unstage` and restore by renaming
  the preserved original back (section 5). It would remove this recovery machinery but
  changes the current contract, so it was not applied.

Limitation: a hostile same-user process swapping a verified directory between a check
and the next call is detected at the next write and at completion, not prevented.
Demonstrated only in isolated temporary directories: `tests/test_item8_transfer.py`
(38 tests, including an adversarial regression for each reviewed blocker).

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
3. Swap: `mv "$P" "$P.af3-preserved"` then `ditto "$P.af3-preserved" "$P"`; write
   `$P/.bm-disposable-profile.json`; apply the interface edits of section 3 to the
   clone only. The preserved original is never launched.
4. Stage: `tools.bm_item8_transfer.stage(...)` into the clone with `expected_device_uuid`
   and a new journal directory outside the profile.
5. Restoration after the run (even if uncertain): quit Kodi, verify no process, then
   `mv "$P" "$EVIDENCE/portable_data.redlight-run"` and `mv "$P.af3-preserved" "$P"`;
   recompute the inventory of `$P` and require equality with the pre-run inventory.
   Nothing is deleted.
6. Uncertain transaction: leave the clone, journal and logs in the evidence directory
   untouched; do not clear it; still restore the original by rename.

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
