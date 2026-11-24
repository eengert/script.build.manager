# Native Red Light restart/restore: preparation (PENDING INDEPENDENT REVIEW)

Status: preparation only. No Kodi launch, no Test.app change, no network use.
Everything marked *proposed* is pending independent review and is **not admitted
for live use**. The sentinel-only fixture (`tools/bm_item8_fixture.py`) and all
lifecycle code are unchanged.

## 1. Offline transfer utility (`tools/bm_item8_transfer.py`)

Uses the production `ArtifactStore`, `BuildLibrary.register` and
`PrivateOverlayStore`. It never calls `select()`, never touches applied,
publication or transaction state, and never prints a value. Before any write it
refuses: symlinks/unexpected entries or a non-pinned artifact set in the source;
an overlay no admitted policy accepts; a destination that is not the
Test.app portable profile (or an explicit isolated root in tests), is not marked
disposable, has a different `services.deviceuuid`, has a running Kodi, an active
frozen/restart transaction, or any build/version/entry/overlay collision or
differing artifact bytes. A mid-stage failure keeps the journal and every partial
file (`StagingIncomplete`); nothing is auto-cleaned. `unstage` verifies the
profile is exactly as staged, restores `registry.json` byte-for-byte and *moves*
added files to an evidence directory. Demonstrated in isolated temporary
directories only: `tests/test_item8_transfer.py` (15 tests).

The disposable marker `portable_data/.bm-disposable-profile.json` is written only
by the swap procedure below. The accepted live profile has none, so the tool
refuses it.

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
