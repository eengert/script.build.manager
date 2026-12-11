# Exact-version replacement of installed add-ons (D-054)

Until D-054, Install Build and Update / Repair refused every managed add-on whose installed version differed from
the saved one (`DIFFERENT_VERSION_INSTALLED`, "G6"). Importing a build onto a device that already had other versions
of TMDb Helper, InfoTagger, jurialmunkey common, Skin Variables or Arctic Fuse 3 was therefore impossible.

The saved build is authoritative: an installed add-on whose version differs is replaced by the **exact saved
package**, whether that is an upgrade or a downgrade. A repository is never consulted and a newer repository
version is never substituted.

Owners: `resources/lib/addon_replacement.py` (facts, safety rule, journal, directory swap), the planner
(`plan.py`, `plan_model.py`, `ui/plan_view.py`) for the review, and `frozen_install.py` for the order of operations,
quiescence, the restart boundary, verification, rollback and recovery.

## What the review shows

A differing version is a **`REPLACE_EXACT`** row carrying both versions, for example
"Upgrade Skin Variables from version 1.0.0 to the saved version 1.1.0" or "Downgrade ... ". The installed version is
part of the review identity, so a review is stale if Kodi's version changes before Apply. If the active skin would
be replaced, the review also shows the restart line.

A replacement is **blocked** (reason shown, no Apply, nothing changed) when `assess_replacement` says so. The review
and the installer use this one function:

| Condition | Blocker |
|---|---|
| The add-on is Build Manager itself, is platform-provided (read from Kodi's own bundle), is not a real directory in the home add-ons folder, or a kept copy cannot be stored on the same filesystem | `REPLACEMENT_NOT_PERMITTED` |
| An installed add-on **outside the build** declares a required dependency on this add-on with a minimum version the saved version does not meet (a downgrade below its minimum) | `REPLACEMENT_BREAKS_DEPENDENT` |
| Replacement facts cannot be read | the plan is *incomplete* (never "permitted") |
| The installed add-on is broken | still `INSTALLED_ADDON_BROKEN` (repairing a broken install is not part of D-054) |

Add-ons that are part of the build are consistent with each other by the frozen graph's own validation and are not
judged by the dependents rule. Unmanaged and platform-provided add-ons are never changed.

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
   and that are not held disabled by the pre-activation lifecycle. Final enabled state is verified by the existing
   finalisation.
6. After configuration and final verification the previous directories are discarded and the journal is cleared.

The swap is atomic where the platform offers it (`RENAME_SWAP` on macOS, `RENAME_EXCHANGE` on Linux), so the add-on
name is never missing; otherwise it is two renames, covered by the journal. The previous directory is kept under
`addon_data/script.build.manager/replaced/<token>/` (outside the add-ons folder, because Kodi would register a second
copy). Names carry a 128-bit random token created for the operation.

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
  proven, `REPLACEMENT_ROLLBACK_INCOMPLETE`, and the journal and kept copies are preserved as evidence. Either way the
  transaction needs attention.
* A failure *after* the replacement phase (configuration, final validation) leaves the replaced add-ons at their saved
  versions and uncommitted. An explicit `abandon` restores the previous versions and releases the updater quarantine;
  it never deletes kept copies unless every restoration is proven.
* If the process dies mid-replacement, the next startup (`run_frozen_install_startup`) restores the add-ons the dead
  operation had replaced, but only for a transaction in its software phase that belongs to another Kodi session. The
  transaction then needs attention (`REPLACEMENT_RECOVERED_AFTER_INTERRUPTION`) until it is abandoned, because other
  software it installed is not undone.
* `AddonSwapper.restore` identifies state only by directory names carrying the operation's token and the version read
  from `addon.xml`; a live version that is neither the old nor the new one, a non-directory, a missing or ambiguous kept
  copy is reported as uncertain and left exactly as found.

## Limits

* Only the add-on's own directory is replaced. Files a user added **inside** an add-on's folder (not in
  `addon_data`) are not carried over; they stay in the kept copy until commit and are then discarded.
* Dependents outside the build are not stopped during the swap (only blocked when they need the installed version).
* Replacing a broken add-on, uninstalling, and skipping an installed add-on remain unsupported.
* The kept copy needs the same filesystem as the add-ons folder; otherwise the replacement is not permitted.
* `abandon` has no user interface yet; startup recovery covers the crash case automatically.

## Not proven natively (offline tests only)

Everything above is exercised with in-memory and disk-backed stand-ins for Kodi. Not proven in a Kodi session:
that `UpdateLocalAddons` refreshes the registry for an in-place version change of an installed add-on, that disabling a
service add-on stops it before the directory swap, how a loaded skin behaves when its directory is exchanged (hence
the restart boundary), the exact shape of the `dependencies` property of `Addons.GetAddons`, and behaviour on Apple TV
or Shield file systems. A Test.app qualification of an upgrade, a downgrade, a service, the active skin and an
interruption is required before release.
