"""Offline qualification transfer of an authored Item 8 fixture into a disposable profile.

QUALIFICATION TOOL ONLY. Not product code, not capture, not Create, not Install.
It uses the production ArtifactStore, BuildLibrary and PrivateOverlayStore to
register one reviewed fixture into one explicitly authenticated destination, and
records enough to reverse exactly what it added. It never selects a build, never
touches applied-association/publication/transaction state, never launches Kodi and
never prints a private value.

Refusals (all before any write): symlinks or unexpected entries in the source;
a source that is not exactly one authored entry + one overlay + its pinned
artifacts; an overlay that no admitted policy accepts (the mdblist.user variant is
admitted only when ``admit_variant`` is passed, and is pending independent review);
a destination that is not the authenticated, disposable-marked profile; a running
Kodi; an active transaction; any build/version/entry/overlay/artifact collision.

Mid-stage failure keeps the journal and every partial file as evidence and raises
StagingIncomplete. Nothing is cleaned up automatically.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from resources.lib.artifacts import ArtifactMetadata, ArtifactStore
from resources.lib.build_library import BuildLibrary
from resources.lib.frozen import FrozenBuildManifest
from resources.lib.private_overlay import PrivateOverlayStore

TEST_APP = '/Applications/Kodi Build Manager Test.app'
TEST_APP_PORTABLE = TEST_APP + '/Contents/Resources/Kodi/portable_data'
DISPOSABLE_MARKER = '.bm-disposable-profile.json'
ADDON = 'script.build.manager'
MUTABLE_STATE = ('registry.json', 'selection.json', 'applied.json', 'applied-publication.json')
SOURCE_TOP = {'provenance.json', 'library', 'profile', 'artifacts-store'}


class TransferRefused(Exception):
    """Refused before any write. The message is a bounded code, never a value."""


class StagingIncomplete(Exception):
    """A write began and did not finish. The journal and partial state are retained."""


def _refuse(code):
    raise TransferRefused(code)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(path):
    with open(path, 'rb') as stream:
        return stream.read()


def _walk_clean(root):
    """Every entry is a real directory or regular file; no symlink anywhere."""
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(base, name)
            mode = os.lstat(path).st_mode
            if os.path.islink(path) or not (os.path.isdir(path) or os.path.isfile(path)):
                _refuse('SOURCE_UNSAFE_ENTRY')
            del mode


# ---------------------------------------------------------------------------- source
def inspect_source(source, *, admit_variant=False):
    """Validate the offline fixture output. Returns a value-free description."""
    from tools import bm_item8_fixture as base
    from tools import bm_item8_fixture_variant as variant
    source = Path(source)
    if not source.is_absolute() or os.path.realpath(source) != str(source) or not source.is_dir():
        _refuse('SOURCE_PATH_INVALID')
    _walk_clean(source)
    if {p.name for p in source.iterdir()} != SOURCE_TOP:
        _refuse('SOURCE_UNEXPECTED_LAYOUT')
    try:
        provenance = json.loads(_read(source / 'provenance.json'))
    except Exception:
        _refuse('SOURCE_PROVENANCE_INVALID')
    if (provenance.get('capture_performed') is not False or provenance.get('runtime_performed') is not False
            or 'AUTHORED QUALIFICATION FIXTURE' not in str(provenance.get('label'))):
        _refuse('SOURCE_PROVENANCE_NOT_AUTHORED')
    library = BuildLibrary(str(source / 'library'))
    entries = library.list_builds()
    if len(entries) != 1 or entries[0].entry_id != provenance.get('entry_id'):
        _refuse('SOURCE_ENTRY_MISMATCH')
    entry = entries[0]
    envelope = _read(source / 'library' / 'builds' / (entry.entry_id + '.json'))
    if _sha(envelope) != entry.entry_id:
        _refuse('SOURCE_ENTRY_DIGEST_MISMATCH')
    frozen = FrozenBuildManifest.from_dict(json.loads(envelope)['frozen'])
    if frozen.fingerprint() != provenance.get('software_fingerprint'):
        _refuse('SOURCE_FINGERPRINT_MISMATCH')
    # packages: exactly the pinned set, exact bytes
    pinned = {aid: (v, h) for aid, (v, h) in base.PACKAGES.items()}
    recorded = {aid: (p['version'], p['sha256']) for aid, p in provenance.get('packages', {}).items()}
    if recorded != pinned:
        _refuse('SOURCE_PACKAGES_NOT_PINNED')
    artifacts_dir = source / 'artifacts-store' / 'artifacts'
    names = sorted(p.name for p in artifacts_dir.iterdir())
    expected_names = sorted([h + '.zip' for _, h in pinned.values()] + [h + '.json' for _, h in pinned.values()])
    if names != expected_names:
        _refuse('SOURCE_ARTIFACT_SET_MISMATCH')
    for _aid, (_v, digest) in pinned.items():
        if _sha(_read(artifacts_dir / (digest + '.zip'))) != digest:
            _refuse('SOURCE_ARTIFACT_BYTES_MISMATCH')
    # overlay: exactly one file, admitted by exactly one policy
    store = PrivateOverlayStore(source / 'profile')
    overlay_files = sorted(p.name for p in store.directory.iterdir() if p.name.endswith('.json'))
    if len(overlay_files) != 1:
        _refuse('SOURCE_OVERLAY_COUNT')
    overlay = store.load(overlay_files[0][:-5])
    if overlay.target_build_id != 'sha256:' + frozen.fingerprint():
        _refuse('SOURCE_OVERLAY_BINDING_MISMATCH')
    policy = None
    try:
        base.validate_authored_overlay(frozen, overlay)
        policy = 'sentinel-only'
    except Exception:
        pass
    if policy is None and admit_variant:
        try:
            variant.validate_variant_overlay(variant.variant_frozen(frozen) if frozen.build_id != variant.BUILD
                                             else frozen, overlay)
            policy = 'mdblist.user-variant-PENDING-REVIEW'
        except Exception:
            pass
    if policy is None:
        _refuse('SOURCE_OVERLAY_NOT_ADMITTED')
    return {'source': str(source), 'entry_id': entry.entry_id, 'build_id': entry.build_id,
            'build_version': entry.build_version, 'overlay_id': overlay.overlay_id, 'policy': policy,
            'software_fingerprint': frozen.fingerprint(), 'envelope': envelope,
            'packages': {aid: h for aid, (_v, h) in pinned.items()}}


# ---------------------------------------------------------------------- destination
def _kodi_running(app=TEST_APP):
    out = subprocess.run(['pgrep', '-f', app + '/Contents/MacOS/'], capture_output=True, text=True)
    return bool(out.stdout.strip())


def authenticate_destination(userdata, *, expected_device_uuid, isolated_root=None, process_probe=_kodi_running):
    """Return the validated destination paths or refuse. Read-only.

    Only the Test.app portable profile (or, for offline demonstration, an explicitly
    supplied isolated root) qualifies; it must also carry the disposable marker that
    the profile-swap procedure writes, so the accepted live profile is never a target.
    """
    userdata = Path(userdata)
    portable = userdata.parent
    allowed = Path(isolated_root) if isolated_root is not None else Path(TEST_APP_PORTABLE)
    if (not userdata.is_absolute() or userdata.name != 'userdata' or portable != allowed
            or os.path.realpath(userdata) != str(userdata) or not userdata.is_dir()
            or os.path.islink(userdata)):
        _refuse('DEST_NOT_AUTHORIZED_TARGET')
    marker = portable / DISPOSABLE_MARKER
    if not marker.is_file() or os.path.islink(marker):
        _refuse('DEST_NOT_MARKED_DISPOSABLE')
    try:
        root = ET.fromstring(_read(userdata / 'guisettings.xml'))
        uuid = next((s.text or '' for s in root.iter('setting') if s.get('id') == 'services.deviceuuid'), '')
    except Exception:
        _refuse('DEST_IDENTITY_UNREADABLE')
    if not expected_device_uuid or uuid != expected_device_uuid:
        _refuse('DEST_IDENTITY_MISMATCH')
    if process_probe():
        _refuse('DEST_KODI_RUNNING')
    addon = userdata / 'addon_data' / ADDON
    for name in ('frozen_install_transaction.json', 'restart_transaction.json'):
        if os.path.lexists(addon / name):
            _refuse('DEST_TRANSACTION_ACTIVE')
    registry = addon / 'build-library' / 'registry.json'
    if not registry.is_file() or os.path.islink(registry):
        _refuse('DEST_LIBRARY_ABSENT')
    return {'userdata': userdata, 'addon': addon, 'library': addon / 'build-library',
            'artifacts': addon / 'frozen-artifacts' / 'artifacts',
            'overlay': PrivateOverlayStore(userdata).directory}


def _same_artifact_file(suffix, existing, wanted):
    """Zip bytes must match exactly; metadata must match on identity (the free-text
    ``source`` label legitimately differs between fixture variants)."""
    if suffix == '.zip':
        return existing == wanted
    try:
        a, b = json.loads(existing), json.loads(wanted)
    except Exception:
        return False
    a.pop('source', None)
    b.pop('source', None)
    return a == b


def find_collisions(info, dest):
    """Read-only. Returns reasons the stage must refuse, and which artifacts already exist."""
    reasons, existing = [], []
    library = BuildLibrary(str(dest['library']))
    for entry in library.list_builds():
        if entry.entry_id == info['entry_id']:
            reasons.append('ENTRY_EXISTS')
        if (entry.build_id, entry.build_version) == (info['build_id'], info['build_version']):
            reasons.append('BUILD_VERSION_EXISTS')
    if (dest['library'] / 'builds' / (info['entry_id'] + '.json')).exists():
        reasons.append('ENTRY_FILE_EXISTS')
    if (dest['overlay'] / (info['overlay_id'] + '.json')).exists():
        reasons.append('OVERLAY_EXISTS')
    src_art = Path(info['source']) / 'artifacts-store' / 'artifacts'
    for digest in info['packages'].values():
        for suffix in ('.zip', '.json'):
            target = dest['artifacts'] / (digest + suffix)
            if target.exists():
                if not _same_artifact_file(suffix, _read(target), _read(src_art / (digest + suffix))):
                    reasons.append('ARTIFACT_DIFFERS')
                elif suffix == '.zip':
                    existing.append(digest)
    return sorted(set(reasons)), sorted(set(existing))


def plan_stage(source, userdata, *, expected_device_uuid, admit_variant=False,
               isolated_root=None, process_probe=_kodi_running):
    info = inspect_source(source, admit_variant=admit_variant)
    dest = authenticate_destination(userdata, expected_device_uuid=expected_device_uuid,
                                    isolated_root=isolated_root, process_probe=process_probe)
    reasons, existing = find_collisions(info, dest)
    if reasons:
        _refuse('COLLISION:' + ','.join(reasons))
    return info, dest, existing


# ----------------------------------------------------------------------------- stage
def _write_json(path, value):
    data = (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()
    with open(path, 'xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _state_hashes(dest):
    out = {}
    for name in MUTABLE_STATE:
        path = dest['library'] / name
        out[name] = _sha(_read(path)) if path.exists() else None
    return out


def stage(source, userdata, journal, *, expected_device_uuid, admit_variant=False,
          isolated_root=None, process_probe=_kodi_running):
    """Register the fixture. ``journal`` must be a new directory outside the profile."""
    info, dest, existing = plan_stage(source, userdata, expected_device_uuid=expected_device_uuid,
                                      admit_variant=admit_variant, isolated_root=isolated_root,
                                      process_probe=process_probe)
    journal = Path(journal)
    if (not journal.is_absolute() or os.path.realpath(journal.parent) != str(journal.parent)
            or os.path.lexists(journal)
            or str(journal).startswith(str(dest['userdata'].parent) + os.sep)):
        _refuse('JOURNAL_PATH_INVALID')
    os.mkdir(journal, 0o700)
    pre_dir = journal / 'pre'
    os.mkdir(pre_dir, 0o700)
    pre = _state_hashes(dest)
    for name, digest in pre.items():
        if digest is not None:
            shutil.copy2(dest['library'] / name, pre_dir / name)
    pre_entries = [e.entry_id for e in BuildLibrary(str(dest['library'])).list_builds()]
    intent = {'schema': 1, 'policy': info['policy'], 'entry_id': info['entry_id'],
              'build_id': info['build_id'], 'overlay_id': info['overlay_id'],
              'pre_state_sha256': pre, 'pre_entries': pre_entries, 'preexisting_artifacts': existing,
              'software_fingerprint': info['software_fingerprint']}
    _write_json(journal / 'stage-intent.json', intent)
    created = []
    try:
        src_art = Path(info['source']) / 'artifacts-store' / 'artifacts'
        store = ArtifactStore(dest['artifacts'].parent)
        pinned = json.loads(_read(Path(info['source']) / 'provenance.json'))['packages']
        for aid, record in sorted(pinned.items()):
            digest = record['sha256']
            if digest in existing:
                continue
            meta = ArtifactMetadata.from_dict(json.loads(_read(src_art / (digest + '.json'))))
            store.import_zip(_read(src_art / (digest + '.zip')), expected_addon_id=aid,
                             expected_version=record['version'], source=meta.source)
            created += [str(dest['artifacts'] / (digest + s)) for s in ('.zip', '.json')]
        import tempfile
        with tempfile.TemporaryDirectory(prefix='bm-transfer-', dir=journal) as scratch:
            envelope = json.loads(info['envelope'])
            manifest_path, frozen_path = Path(scratch) / 'manifest.json', Path(scratch) / 'frozen.json'
            manifest_path.write_text(json.dumps(envelope['manifest']))
            frozen_path.write_text(json.dumps(envelope['frozen']))
            packages = Path(scratch) / 'packages'
            packages.mkdir()
            entry = BuildLibrary(str(dest['library'])).register(str(manifest_path), str(frozen_path), str(packages))
        if entry.entry_id != info['entry_id']:
            raise StagingIncomplete('ENTRY_ID_DIVERGED')
        created.append(str(dest['library'] / 'builds' / (entry.entry_id + '.json')))
        overlay = PrivateOverlayStore(Path(info['source']) / 'profile').load(info['overlay_id'])
        target = PrivateOverlayStore(dest['userdata'])
        if (dest['overlay'] / (info['overlay_id'] + '.json')).exists():
            raise StagingIncomplete('OVERLAY_APPEARED')
        created.append(str(target.save(overlay)))
        post = _state_hashes(dest)
        record = {'created': {p: _sha(_read(p)) for p in sorted(created)}, 'post_state_sha256': post}
        _write_json(journal / 'stage-complete.json', record)
        problems = verify_staged(journal, userdata, isolated_root=isolated_root)
        if problems:
            raise StagingIncomplete('POST_VERIFY:' + ','.join(problems))
        return {'entry_id': info['entry_id'], 'created_files': len(created), 'policy': info['policy']}
    except TransferRefused:
        raise
    except Exception as exc:
        _write_json(journal / ('stage-failed-%d.json' % len(os.listdir(journal))),
                    {'error': type(exc).__name__, 'created_so_far': created})
        raise StagingIncomplete(type(exc).__name__) from None


def verify_staged(journal, userdata, *, isolated_root=None):
    """Return a list of problem codes (empty = exactly as staged, prior state preserved)."""
    journal, userdata = Path(journal), Path(userdata)
    intent = json.loads(_read(journal / 'stage-intent.json'))
    complete = json.loads(_read(journal / 'stage-complete.json'))
    dest = {'library': userdata / 'addon_data' / ADDON / 'build-library',
            'overlay': PrivateOverlayStore(userdata).directory}
    problems = []
    for path, digest in complete['created'].items():
        if not os.path.isfile(path) or _sha(_read(path)) != digest:
            problems.append('CREATED_FILE_CHANGED')
    post = _state_hashes(dest)
    for name in ('selection.json', 'applied.json', 'applied-publication.json'):
        if post[name] != intent['pre_state_sha256'][name]:
            problems.append('PROTECTED_STATE_CHANGED:' + name)
    entries = {e.entry_id for e in BuildLibrary(str(dest['library'])).list_builds()}
    if not set(intent['pre_entries']) <= entries or intent['entry_id'] not in entries:
        problems.append('LIBRARY_ENTRIES_WRONG')
    return sorted(set(problems))


def unstage(journal, userdata, evidence_dir, *, isolated_root=None):
    """Exact reversal. Refuses unless the profile is exactly as staged; moves, never deletes."""
    journal, userdata, evidence_dir = Path(journal), Path(userdata), Path(evidence_dir)
    if verify_staged(journal, userdata) or os.path.lexists(evidence_dir):
        _refuse('UNSTAGE_STATE_NOT_AS_STAGED')
    complete = json.loads(_read(journal / 'stage-complete.json'))
    lib = userdata / 'addon_data' / ADDON / 'build-library'
    if _state_hashes({'library': lib}) != complete['post_state_sha256']:
        _refuse('UNSTAGE_STATE_NOT_AS_STAGED')
    os.mkdir(evidence_dir, 0o700)
    for index, path in enumerate(sorted(complete['created'])):
        shutil.move(path, evidence_dir / ('%03d-%s' % (index, os.path.basename(path))))
    pre = journal / 'pre'
    for name in ('registry.json',):
        shutil.copy2(pre / name, lib / (name + '.restore'))
        os.replace(lib / (name + '.restore'), lib / name)
    return {'moved': len(complete['created']), 'registry_restored': True}
