# Required replacement of incompatible installed add-ons (D-055 and D-054)

Install Build and Update / Repair keep healthy, compatible installed add-ons. The compatibility check uses the
selected software's dependency and ABI requirements, the declared add-on type, and version-sensitive configuration
and private-resource requirements. A retained managed add-on is recorded with its registered version, origin and
`addon.xml` digest in the applied resolution. The saved build and artifact remain intact.

When software is missing or the selected graph needs a replacement, the saved package supplies the install
bytes. Repository updates do not trigger replacement. Existing explicit missing-artifact fallback remains available
under its existing policy. The exchange, rollback, durability and restart procedure below applies to replacements
required by compatibility.

Owners: `resources/lib/addon_replacement.py` (facts, safety rule, journal, directory swap), the planner
(`plan.py`, `plan_model.py`, `ui/plan_view.py`) for the review, and `frozen_install.py` for the order of operations,
quiescence, the restart boundary, verification, rollback and recovery.

## What the review shows

An incompatible installed version with a permitted saved replacement is a **`REPLACE_EXACT`** row carrying both versions, for example
"Upgrade Skin Variables from version 1.0.0 to the saved version 1.1.0" or "Downgrade ... ". The installed version is
part of the review identity, so a review is stale if Kodi's version changes before Apply. An accepted installed
version is shown with its actual version. If the active skin would
be replaced, the review also shows the restart line.

A replacement is **blocked** (reason shown, no Apply, nothing changed) when `assess_replacement` says so. The review
and the installer use this one function:

| Condition | Blocker |
|---|---|
| The add-on is Build Manager itself, is platform-provided (read from Kodi's own bundle, **or also present in it**: Kodi registers the higher version of a duplicated id, so a lower saved version would never be the one registered), is not a real directory in the home add-ons folder, or a kept copy cannot be stored on the same filesystem | `REPLACEMENT_NOT_PERMITTED` |
| An installed add-on **outside the build** imports this add-on, and the saved package does not satisfy Kodi's own compatibility rule for that import, at **either end** (see "Dependency compatibility") | `REPLACEMENT_BREAKS_DEPENDENT` |
| Replacement facts cannot be read: Kodi's account of what *every* installed add-on imports is missing or malformed, or the saved package's ABI floor cannot be read | the plan is *incomplete* (never "permitted") |
| The installed add-on is broken | still `INSTALLED_ADDON_BROKEN` (repairing a broken install is not part of D-054) |

Add-ons that are part of the build are consistent with each other by the frozen graph's own validation and are not
judged by the dependents rule; optional imports are not judged because Kodi does not enforce them. Unmanaged and
platform-provided add-ons are never changed.

## Dependency compatibility (Kodi 21.3's own rule)

Kodi decides whether an import is satisfied with `CAddonInfo::MeetsVersion(versionMin, version)`:
`!(versionMin > m_version || version < m_minversion)`. For an installed add-on **P** that has
`<import addon="D" minversion="m" version="v"/>`, a replacement of **D** by version `T` whose package declares
`<backwards-compatibility abi="A"/>` is acceptable only when **both** hold:

* **lower end:** `T` is not older than P's `minversion` (`m <= T`);
* **upper end:** the saved package's ABI floor is not newer than the `version` P was written against (`A <= v`).

An absent attribute is `0.0.0`, exactly as Kodi treats it. Versions are compared with `resources/lib/kodi_version.py`,
a port of `AddonVersion.cpp` (Debian-style ordering, epoch, `~`, 32-bit epoch); its tests replay answers recorded from the
real C++ compiled from the 21.3 source. The earlier "greater or equal against a single minimum" rule is gone.

The facts are **complete or absent**. Kodi's `Addons.GetAddons` (`dependencies`: `addonid`, `minversion`, `version`,
`optional`) is read for *every* installed add-on in one call; one add-on with no `dependencies`, a non-list, an entry
missing a field or of the wrong type, a duplicate id, or an empty inventory makes the whole answer unknown, and unknown
never permits a replacement (the review is *incomplete*; the installer refuses before any change). The saved package's
ABI floor is read from the exact bytes that would be extracted; a second `<backwards-compatibility>` element or a value
Kodi would silently normalise is refused, not guessed.

Everything the judgement used binds the review identity: the installed and saved versions, the saved package's SHA-256
and ABI floor, and each dependent's id, both interval ends and optional flag. A changed fact makes the review stale
and requires a fresh review. The installer then judges again with fresh facts at two points before the first change
(before the transaction exists, and again immediately before the journal is written).

## What a replacement does

One add-on at a time is exchanged for the directory built from the saved package (`addon_zip` validates and extracts it
with directory descriptors, no links followed, exclusive creation). The add-on's settings and data live in
`userdata/addon_data/<id>` and are **not** part of the swap, so they are preserved; configuration the build itself
manages is applied afterwards by the existing configuration step, as for any install.

Order for one operation:

1. Judge every candidate again with fresh facts, before the first change (`failed`, nothing changed, when refused).
2. Write the journal (every entry `planned`) and fsync it.
3. **Stop** the add-ons that are enabled and are about to change, dependents first (Kodi stops a disabled service).
   The active skin is never stopped.
4. **Exchange** each directory in dependency order, the active skin **last**. Per entry: journal `swapping`, exchange,
   `UpdateLocalAddons`, wait until Kodi reports exactly the saved version and not-broken, journal `verified`.
5. **Start** again, dependencies first, only the add-ons that were enabled before **and** that the build wants enabled
   and that are not held disabled by the pre-activation lifecycle **and whose whole activation closure is free of
   holds** (see "Activation holds"). Final enabled state is verified by the existing finalisation.
6. As soon as the final state is validated (before the updater policy is restored) the journal says `committed`; after
   that nothing is ever undone, so a later failure (the policy restore, recording the result) can never offer to roll a
   verified build back. The kept copies are then removed and the journal is removed last (see "Durability").

`UpdateLocalAddons` only *posts* the rescan (Python's `xbmc.executebuiltin` does not wait for it, and
`CAddonMgr::FindAddons` runs later on the application thread). Until it runs, Kodi keeps answering from the previous
registry, so a row that is absent or still shows another version is "not yet". The wait
(`KodiRuntimeFrozenArtifactBackend._wait_for_exact`) therefore polls until Kodi reports **exactly** the expected version
and a healthy registration, and fails only when the single existing 60-second deadline passes with the registry still
disagreeing; a row that agrees but is broken fails at once. This applies to the replacement and to every rollback, and
a restore refreshes the registry even when the files were already back (a previous restore may have been interrupted
before Kodi was told). `broken` is `false` or a description *string* in Kodi 21.3; a string, even an empty one, means
broken.

## Activation holds

Kodi's `EnableAddon` (the `Addons.SetAddonEnabled` call) enables the add-on **and every non-optional import,
recursively** (`ResolveDependencies` then `EnableSingle` in reverse). Enabling a replaced add-on can therefore switch on
an add-on the pre-activation lifecycle is holding disabled, through an unmanaged add-on the plan-derived hold list does
not follow. Before enabling any add-on during a replacement or a rollback, Build Manager computes that closure from
Kodi's own inventory (`activation_closure`, the same walk Kodi does) and checks it against the current holds (this
operation's plan-derived holds plus the durable Install and Create holds). If the closure cannot be established, nothing
is enabled.

* **Replacement start:** an add-on whose closure crosses a hold is left disabled and **deferred**; the existing final
  activation enables it, as the build says, once the hold has ended.
* **Rollback:** every directory and version is restored first. An add-on whose re-enabling would cross a hold stays
  disabled and the rollback reports `REPLACEMENT_ACTIVATION_DEFERRED`: the journal and kept copies stay, and the entry
  keeps the fact that it was enabled. A later recovery, after the hold, enables it and only then releases the
  evidence. Nothing is forced across a hold and nothing is dropped.

Only holds that are still in force count: `activation_hold_ids` stays on a transaction after the release, and a
released hold no longer defers anything.

The swap is atomic where the platform offers it (`RENAME_SWAP` on macOS, `RENAME_EXCHANGE` on Linux), so the add-on
name is never missing; otherwise it is two renames, covered by the journal. **The restore is the same atomic exchange**
(live copy with the kept copy, across the two directories): Kodi's scan (`SyncInstalled`) deletes the database row of an
add-on it cannot find, taking its enabled state, update rules and origin with it, so the live name is never absent where
the platform can avoid it. Everything of the operation lives under `addon_data/script.build.manager/replaced/<token>/`
(outside the add-ons folder, on the same filesystem): the new copy is **built there** as `stage`, exchanged with the live
directory, and the previous copy ends as `<addon id>`; a restored operation keeps the new copy as `replaced-new` until
the evidence is discarded. Nothing but the add-ons themselves is ever in the add-ons folder, so a scan can never
register a stage (Kodi shows dot-directories when "show hidden files" is on, and registers the higher version of a
duplicated id). Names carry a 128-bit random token created for the operation.

## Dependencies, skins, services and restarts

* Dependencies are replaced before their dependents and started before them; dependents are stopped before them.
* A **service** or any other enabled add-on is stopped, replaced, then started; no restart is needed.
* The **active skin** cannot be stopped. It is exchanged last and in place, and the operation stops at a **restart
  boundary** (`REPLACEMENT_AWAITING_RESTART`, status code `REPLACEMENT_RESTART_REQUIRED`) before any configuration is
  applied. The updater quarantine stays in force across the restart. In the next Kodi session the startup service
  continues the same operation without a restart transaction of its own: configuration, final verification, commit.
  Build Manager does not restart Kodi itself.
* Add-ons held disabled for pre-activation resources (Red Light) are replaced but never started by the replacement;
  the existing quiescence restart covers them.

## Failure, rollback and recovery

* A failure at any point of the replacement phase restores every add-on changed so far (previous directory back,
  enabled state back, version verified) and reports `REPLACEMENT_FAILED_ROLLED_BACK`; if the restoration cannot be
  proven, `REPLACEMENT_ROLLBACK_INCOMPLETE`, and the journal and kept copies are preserved as evidence; if everything is
  back except re-enabling an add-on a hold stands in front of, `REPLACEMENT_ACTIVATION_DEFERRED` (see "Activation
  holds"). Whichever it is, the transaction needs attention, and Build Status offers Recover (below).
* A failure *after* the replacement phase (configuration, final validation) leaves the replaced add-ons at their saved
  versions and uncommitted. An explicit `abandon` restores the previous versions and releases the updater quarantine;
  it never deletes kept copies unless every restoration is proven.
* If the process dies mid-replacement, the next startup (`run_frozen_install_startup`) restores the add-ons the dead
  operation had replaced, but only for a transaction in its software phase that belongs to another Kodi session. The
  transaction then needs attention (`REPLACEMENT_RECOVERED_AFTER_INTERRUPTION`) until it is recovered from Build Status
  or abandoned, because other software it installed is not undone.
* `AddonSwapper.restore` identifies state only by directory names carrying the operation's token and the version read
  from `addon.xml`; a live version that is neither the old nor the new one, a non-directory, a missing or ambiguous kept
  copy is reported as uncertain and left exactly as found. A stage under the operation's own random name that holds a
  half-written or unreadable `addon.xml` (a crash during extraction) is junk **only while the live name provably still
  holds the old version**, and is then removed; otherwise it is left alone.

## Durability order

The journal never gets ahead of the disk (`addon_replacement.py`, "Durability"):

1. the journal records `swapping` (written, synchronised, renamed, its directory synchronised) *before* anything moves;
2. every extracted file and subdirectory is `fsync`ed, the stage directory takes one drive-cache flush
   (`F_FULLFSYNC` on macOS, where plain `fsync` leaves data in the drive's cache; a filesystem that does not support it
   keeps the plain `fsync`, any other failure is raised), and the kept-copy directory is synchronised so the stage's own
   entry exists;
3. the exchange (live directory with the stage in the kept-copy directory), then the add-ons directory and the kept-copy
   directory are synchronised;
4. only then does the journal advance to `verified`; a restore synchronises the same directories before it returns and
   only then is `rolled_back` recorded.

A failed synchronisation anywhere is an error, never ignored (the journal's directory synchronisation used to swallow
failures). Cleanup runs in the opposite order, because the journal is the index to the evidence: the journal says
`committed` (from then on **nothing is ever undone**, including by abandon, startup recovery or recovery from Build
Status), the kept copies are removed, and the journal is removed last. An interruption at any step leaves a committed
journal that only means "tidy up"; the next operation's stale-journal settlement or an abandon does so. The tests
fail the Nth synchronisation and interrupt the process at every barrier of a swap and of a restore, and recovery then
brings back the original tree byte for byte.

## Recovering from Build Status

Until now only an internal `abandon` could finish a replacement that failed, and nothing in the product called it.
**Build Status** now shows **Recover** (Recover / Check Again / Back; initial focus stays on Check Again) when a
recovery is on offer, with one line of explanation on the page. It is offered only when the durable transaction needs
attention, a replacement is part of why (a replacement failure status, or an uncommitted replacement journal of that
transaction), and there is no skin approval protocol or durable publication owner. An unreleased activation hold
requires the guarded continuation described below. Reading the offer takes no lock and creates nothing.

Choosing Recover opens a review (Back focused first) that says what will be restored and what may remain:

* each add-on that will be put back (name, previous version, the version the build installed), and which are already back;
* that the Kodi add-on update setting will be restored to what it was before the build started;
* that other add-ons the build installed or switched on, and settings it already applied, are **not** undone, and that the
  add-ons' own settings and data are never touched.

Approval is a separate final modal (Back focused first; Back, Escape and dismissal change nothing). Only its explicit
**Restore** proceeds, and the coordinator re-proves that the transaction **and the list of add-ons** are still what the
user was shown (`REPLACEMENT_RECOVERY_NOT_AVAILABLE`, nothing done, otherwise) and passes the expected transaction id into
the abandon, which checks it again. Before anything is undone the transaction is marked `REPLACEMENT_RECOVERY_PENDING`
(same phase), so Recover stays on offer however the recovery stops part-way: the journal that justified it is cleared
before the updater policy is restored, and a later failure has a status that is not a replacement code. The recovery is
the ordinary `abandon` with every one of its guards; the updater-policy restoration is **never waived**, so if it fails
the transaction stays open and Recover can be chosen again. If Kodi's active skin is among the add-ons it is restored
in place, and the review (and the result) tell the person to restart Kodi. The result is one of: restored; versions back but the update setting not restored; some add-ons
not put back (evidence kept); put back except an add-on a hold still keeps disabled; changed since the offer; failed.
No file is edited and no internal API is called by the person.

### Recovery with an activation hold

For a replacement failure during software staging, **Restore** can put the previous versions back while the
transaction, activation hold, updater quarantine, and journal stay in place. Then **Recover** offers
**Continue Saved Install** with its own confirmation. Build Manager checks the exact saved source, restored versions,
and disabled held add-ons before staging the saved software again. A complete Kodi restart runs the existing registry,
configuration, and private-resource checks before final activation and updater-policy restoration. A restart during
restaging returns to guarded replacement recovery. Ordinary abandon remains unavailable while the hold is active.

## Limits

* Only the add-on's own directory is replaced. Files a user added **inside** an add-on's folder (not in
  `addon_data`) are not carried over; they stay in the kept copy until commit and are then discarded.
* Dependents outside the build are not stopped during the swap (only blocked when Kodi's compatibility rule fails).
* Replacing a broken add-on, uninstalling, and skipping an installed add-on remain unsupported.
* The kept copy needs the same filesystem as the add-ons folder; otherwise the replacement is not permitted.
* Enabling an add-on enables its disabled non-optional imports too (Kodi's behaviour); only *holds* are guarded. A
  disabled unmanaged add-on a replaced add-on imports is switched on with it.
* If a restore cannot be proven (the live version is neither the old nor the new one, a kept copy is missing or
  ambiguous), Recover reports that some add-ons could not be put back and stays on offer; there is deliberately **no**
  "leave everything as it is and release the updater" shortcut, because that would abandon evidence. Whether to add an
  explicit, separately confirmed action for that case is a decision for the owner.
* A transaction that still holds an activation hold of its own is not recoverable from Build Status (an ordinary abandon
  refuses it too): it is finished by completing the held lifecycle.
* `Addons.GetAddons` does not list an add-on whose main type Kodi cannot determine (`GetAddonInfos` skips them), so such
  an add-on is invisible to the dependents check and to the activation closure; only add-ons that exist for their
  metadata are affected.
* Every synchronisation failure is fatal, including a directory `fsync` that a filesystem reports as unsupported
  (`EINVAL`/`ENOTSUP`, except for the macOS drive-cache flush, which falls back to plain `fsync`). On such a volume
  every replacement would be refused rather than made on trust.

## Not proven natively (offline tests only)

The tests use a model of Kodi 21.3 written from its sources (`tests/kodi_native_model.py`: asynchronous
`UpdateLocalAddons`, recursive `Addons.SetAddonEnabled`, the real `dependencies` JSON shape, string `broken`), the
Kodi version comparator is checked against the compiled C++, and synchronisation is observed and failed, not simulated
away. Still not proven in a Kodi session, and required before release (Test.app qualification of an upgrade, a downgrade,
a service, the active skin, an interruption, and Recover):

* that `UpdateLocalAddons` refreshes the registry for an in-place version change of an installed add-on, and how long that
  takes on Apple TV and Shield;
* that `Addons.GetAddons` lists every installed add-on with `dependencies` (see Limits for the add-ons it is known to omit);
* that disabling a service add-on stops it before the directory swap, and how a loaded skin behaves when its directory
  is exchanged (hence the restart boundary);
* `F_FULLFSYNC` and `RENAME_SWAP` behaviour on the real add-ons volume of each platform (Apple TV, Shield file systems);
* the native Build Status page with the Recover action on AF3, Estuary and the Default fallback.
