# Changelog

All notable changes to Build Manager will be documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- Install Build and Update / Repair now replace an installed add-on whose version differs from the saved one with
  the exact saved package, upgrade or downgrade (previously "has a different version installed" blocked the whole
  build). The review lists each replacement with the installed and the saved version. Settings and data in an
  add-on's own data folder are kept. Enabled add-ons are stopped, replaced in dependency order, verified and
  started again; the previous copy is kept until the whole operation is verified, so a failure or an interruption
  restores it. Replacing the skin Kodi is showing stops at a restart boundary before configuration. Build Manager
  itself, platform-provided add-ons, and downgrades that would break unmanaged software (judged with Kodi's own
  two-ended compatibility rule, including the saved package's ABI floor) are refused with a reason. A repository
  version is never substituted. Replacement waits for Kodi's asynchronous add-on rescan, never switches on an
  add-on an activation hold is keeping off, and synchronises files and directories to disk before it records
  progress. If a replacement fails, Build Status offers Recover: it says which add-on versions will be put back and
  what may remain, asks once more in a separate confirmation, restores the versions and your Kodi update setting.
  (Not yet qualified in a Kodi session.)
- Read-only Build Status: a fresh check of managed add-ons, skin, supported
  settings and private settings, plus pending-restart and needs-attention
  state, shown in a plain-language native page with Check Again and Help.
  The check changes nothing in Kodi or Build Manager and never shows a
  private value. Without an applied build it reports what it cannot compare.

### Changed
- Build Status now trusts a saved software list or a recorded install outcome
  only when it belongs to the selected build; otherwise it says it could not
  check, instead of reporting a healthy result.

### Added (not yet reachable from the menu)
- Read-only Review Changes model: what would change for a saved build, what
  needs a choice, what is blocked, and whether an earlier review is still
  valid. It changes nothing and offers no Apply action.

## [0.1.7] — 2026-12-11

### Added
- Export Build and Import Build (main menu rows after Help, so existing
  positions are unchanged) and an optional offer to export after a successful
  Create Build. A build is exported as one deterministic package,
  `<build name> <version>.buildmanager.zip`, holding the public build
  definition, configuration, skin assets and every exact add-on package.
  Private settings, credentials and the private overlay are never included.
- Export writes directly to the configured Build Transfer Folder, including
  SMB and NFS shares, through Kodi's file system: a uniquely named temporary
  file that Import ignores, a full size and SHA-256 check, then a rename. An
  existing package is never intentionally replaced, and a file that may belong
  to someone else is never deleted.
- Import copies a package from the Build Transfer Folder and validates all of
  it (names, sizes, checksums, structure, archive limits, exact add-on
  packages) before anything is stored; it never installs, selects or applies
  the build. A repeated or interrupted import is safe to retry.

### Changed
- Add-on ZIP validation now bounds an archive's directory metadata before it is
  read, and refuses ZIP64 archives, so a hostile ZIP cannot use excessive memory.
- Highly compressible members of an exported package are stored uncompressed so
  that every package Export writes is one Import accepts. Export checks the
  finished package against Import's limits before publishing it.

## [0.1.6] — 2026-12-11

### Changed
- A repository that answers a request with a redirect to a website root or an
  unrelated file is treated as an unavailable source: it is never followed or
  used, and Create Build continues with its other sources and the existing
  local-copy rules. Malformed or unsafe redirects (control characters, missing
  authority, non-HTTPS, credentials, odd ports, traversal, loops) remain refused.
- Acquisition failure messages now name the kind of problem (repository
  description, source address, repository index, installed copy, identity,
  platform add-on, unrelated redirect) instead of a generic refusal.

## [0.1.5] — 2026-12-11

### Changed
- The Build Transfer Folder picker now lists existing Kodi File Manager sources
  (including SMB and NFS shares) through Kodi's native files source constraint.
  The setting is still writable and optional, and saved values are preserved.

## [0.1.4] — 2026-12-10

### Added
- An add-on package whose single top folder is named differently from the
  add-on ID is accepted when its `addon.xml` identity, version and complete
  content match the installed add-on.
- When an add-on's original package differs from the installed copy, or cannot
  be unpacked exactly because entry names differ only by letter case, Create
  Build packages the installed copy as a local copy: automatically for
  repository add-ons, with Package local copy / Exclude package / Cancel Build
  for others. The original archive stays rejected.
- Platform-specific binary add-ons (those importing `kodi.binary.*`) are never
  packaged; Create Build offers to leave them out.
- Kodi 21.1 and 21.3 macOS builds (x86_64 and arm64) are recognized for
  built-in dependency verification. The failure summary is a scrollable page.

### Changed
- A stored or cached package is no longer used over an installed copy that
  differs from it, and an installed copy that cannot be verified safely is
  refused. Exclusions apply only to the exact add-on versions that were offered.

## [0.1.3] — 2026-12-10

Diagnostic beta. Create Build's saving and acquisition behavior is unchanged.

### Added
- When a build cannot be saved, the message lists each blocking add-on by ID
  and exact version with a plain reason (original not found, content mismatch,
  invalid archive, network, refused source or local copy, platform restriction,
  dependency cycle, and others), and says whether leaving it out was offered,
  was only possible, or is not offered for that kind of problem.
- One sanitized Kodi log line per blocking add-on (`addon_failure`), built only
  from validated identifiers and fixed wording.

## [0.1.2] — 2026-12-09

### Changed
- Create Build looks for each add-on's original package in order: the verified
  store, Kodi's package cache, the repository Kodi recorded as the add-on's
  origin, the official repository, then configured File Manager sources
  (exact file names only). Every package must equal the installed add-on.
- Repository add-ons (decided from their verified metadata, not their name)
  whose original cannot be found are packaged from their installed copies
  without a question; the Create summary reports how many.

### Fixed
- A failed DNS lookup no longer blocks that automatic packaging.
- Add-ons other than repository add-ons still ask for approval before a local
  copy is saved.

## [0.1.1] — 2026-12-09

### Changed
- Create Build runs in a modal progress dialog titled Create Build, with real
  activity lines and progress, and Cancel works until saving begins. Cancelling
  before that point saves nothing.
- When an add-on's original package can't be obtained, the choice is Package
  local copy, Exclude package or Cancel Build. Excluding leaves the package
  out of the saved build, recalculates dependencies and asks before dropping
  add-ons that need it; nothing is uninstalled.
- Install Build and Update / Repair show their own titled progress dialog.

### Fixed
- Cancel, consent and progress handling hardened against races, native
  dialog failures and competing operations.

## [0.1.0] — 2026-09-17

### Added
- Initial add-on skeleton: `addon.xml`, `default.py`, `resources/lib/`,
  `resources/settings.xml`, `resources/language/`, `tests/`.
- `BuildManager` stub class (`resources/lib/build_manager.py`).
- Placeholder entrypoint that launches safely and shows a "not yet configured"
  dialog.
- Basic import test suite (`tests/test_imports.py`).

### Notes
- No provisioning logic implemented. Skeleton only.
- Provisioning features are planned for BM-002 and later phases.
