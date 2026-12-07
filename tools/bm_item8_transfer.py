"""Offline qualification transfer of an authored Item 8 fixture into a disposable profile.

QUALIFICATION TOOL ONLY. Not product code, not capture, not Create, not Install.
It registers one reviewed fixture into one authenticated, disposable destination. It
never selects a build, never touches applied, publication or transaction state, never
launches Kodi and never prints a private value.

RECOVERY: there is none at file level. The only recovery mechanism is restoring the
preserved original profile through the separately verified whole-profile swap
procedure (docs/ITEM8_NATIVE_REDLIGHT_PREPARATION.md, section 5). An incomplete or
uncertain stage is preserved as evidence, fails closed (a marker blocks any further
staging into that destination) and is never repaired or deleted by this tool.

Trust model:

* The SOURCE is untrusted data. ``inspect_source`` snapshots every source file once
  (no-follow reads) and requires the snapshot to equal, byte for byte, material
  regenerated from the pinned public archive for exactly one admitted policy
  (sentinel-only, or the pending-review mdblist.user variant when ``admit_variant``).
  Only the in-memory snapshot is published.
* The DESTINATION is reached only through directory descriptors opened without
  following links; its identity (path, device/inode of every directory, a strictly
  validated disposable marker, ``services.deviceuuid``, Kodi idle, no transaction) is
  re-verified before every write. Entry and registry bytes are published only through
  the pinned library descriptor, so a substituted pathname never receives a write.
* An append-only journal outside the destination records the destination identity, the
  intended write set and BEGIN/DONE per write. ``complete`` is written only after final
  verification; a BEGIN without DONE is evidence of an uncertain partial write.

Known limitation: a hostile same-user process that swaps a verified directory between
a check and the next system call is detected at the next write and at completion, not
prevented.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from resources.lib.artifacts import ArtifactStore
from resources.lib.build_library import BuildLibrary, _atomic, _encode
from resources.lib.private_overlay import PrivateOverlayStore, _canonical_json

TEST_APP = '/Applications/Kodi Build Manager Test.app'
TEST_APP_PORTABLE = TEST_APP + '/Contents/Resources/Kodi/portable_data'
DISPOSABLE_MARKER = '.bm-disposable-profile.json'
PRESERVED_SUFFIX = '.af3-preserved'
ADDON = 'script.build.manager'
_AD = 'addon_data/' + ADDON
PROTECTED = ('selection.json', 'applied.json', 'applied-publication.json')
LIB_STATE = ('registry.json',) + PROTECTED
MAX_RECORDS = 256
ATTEMPT_MARKER = '.bm-transfer-attempted'   # permanent, single-use: one staging attempt per profile
_REL_RES = (
    re.compile(r'^' + re.escape(_AD) + r'/frozen-artifacts/artifacts/[0-9a-f]{64}\.(zip|json)$'),
    re.compile(r'^' + re.escape(_AD) + r'/build-library/builds/[0-9a-f]{64}\.json$'),
    re.compile(r'^' + re.escape(_AD) + r'/build-library/library\.lock$'),
    re.compile(r'^' + re.escape(_AD) + r'/private_overlays/[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.json$'),
)
_REGISTRY_KEY = re.compile(r'^[0-9a-f]{64}$')
EMPTY_SHA = hashlib.sha256(b'').hexdigest()


class TransferRefused(Exception):
    """Refused before any write. The message is a bounded code, never a value."""


class StagingIncomplete(Exception):
    """A write began and did not finish. The journal and partial state are retained."""


def _refuse(code):
    raise TransferRefused(code)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ no-follow primitives
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _open_dir(path):
    """Open an absolute directory, refusing a link in any component."""
    path = os.fspath(path)
    if not os.path.isabs(path) or '\x00' in path:
        _refuse('PATH_INVALID')
    fd = os.open('/', _DIR)
    try:
        for part in [p for p in path.split('/') if p]:
            if part in ('.', '..'):
                _refuse('PATH_INVALID')
            try:
                new = os.open(part, _DIR, dir_fd=fd)
            except OSError:
                _refuse('PATH_UNSAFE')
            os.close(fd)
            fd = new
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_sub(fd, parts, *, create=False):
    """Descend from ``fd`` one no-follow component at a time; returns a new fd."""
    cur = os.dup(fd)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=cur)
                except FileExistsError:
                    pass
            try:
                new = os.open(part, _DIR, dir_fd=cur)
            except FileNotFoundError:
                _refuse('PATH_MISSING')
            except OSError:
                _refuse('PATH_UNSAFE')
            os.close(cur)
            cur = new
        return cur
    except BaseException:
        os.close(cur)
        raise


def _read_at(dirfd, name, limit=64 * 1024 * 1024):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dirfd)
    except FileNotFoundError:
        return None
    except OSError:
        _refuse('FILE_UNSAFE')
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            _refuse('FILE_UNSAFE')
        data = os.read(fd, limit + 1)
        chunks = [data]
        while data and sum(map(len, chunks)) <= limit:
            data = os.read(fd, 1 << 20)
            chunks.append(data)
        out = b''.join(chunks)
        if len(out) > limit:
            _refuse('FILE_TOO_LARGE')
        return out
    finally:
        os.close(fd)


def _create_at(dirfd, name, data, mode=0o600):
    """Exclusive, no-follow create + fsync. Never overwrites."""
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=dirfd)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.fsync(dirfd)


def _ident(fd):
    st = os.fstat(fd)
    return [st.st_dev, st.st_ino]


# ------------------------------------------------------------------------------- journal
class _Journal:
    """Append-only, bounded, write-only record in a NEW directory outside the destination."""

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_absolute():
            _refuse('JOURNAL_PATH_INVALID')
        parent = _open_dir(self.path.parent)
        try:
            if os.path.lexists(self.path):
                _refuse('JOURNAL_PATH_INVALID')
            os.mkdir(self.path.name, 0o700, dir_fd=parent)
            self.fd = os.open(self.path.name, _DIR, dir_fd=parent)
        except OSError:
            _refuse('JOURNAL_PATH_INVALID')
        finally:
            os.close(parent)
        self.records = []
        self.dirty = False                 # a failed append may have left a partial line
        parent_sync = _open_dir(self.path.parent)
        try:
            os.fsync(parent_sync)          # journal directory entry durable in its verified parent
        except OSError:
            _refuse('JOURNAL_PATH_INVALID')
        finally:
            os.close(parent_sync)

    def append(self, **fields):
        if len(self.records) >= MAX_RECORDS:
            _refuse('JOURNAL_FULL')
        rec = dict(fields, seq=len(self.records))
        line = (json.dumps(rec, sort_keys=True) + '\n').encode()
        if self.dirty:
            line = b'\n' + line           # keep partial evidence; never splice onto it
        self.dirty = True
        fd = os.open('journal.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600,
                     dir_fd=self.fd)
        try:
            view = memoryview(line)
            while view:
                try:
                    n = os.write(fd, view)
                except InterruptedError:
                    continue
                if n <= 0:
                    raise OSError('journal write made no progress')
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(self.fd)
        self.dirty = False                 # durable only after every byte is written and synced
        self.records.append(rec)

    def find(self, kind):
        return [r for r in self.records if r['kind'] == kind]

    def close(self):
        os.close(self.fd)


# --------------------------------------------------------------------------- source side
def _expected_material(policy):
    """Regenerate the authored material for ``policy`` from the PINNED public archive."""
    from tools import bm_item8_fixture as base
    from tools import bm_item8_fixture_variant as variant
    frozen, blobs = base.validate_inputs(base.ARCHIVE, base.PIL_XML)
    if policy == 'variant':
        frozen = variant.variant_frozen(frozen)
        bundle, overlay = variant.material(frozen)
        label = 'authored Item 8 variant: pinned public archive'
    else:
        bundle, overlay = base.material(frozen)
        label = 'authored Item 8: pinned public archive'
    with tempfile.TemporaryDirectory(prefix='bm-expected-', dir='/private/tmp') as scratch:
        scratch = os.path.realpath(scratch)
        store = ArtifactStore(Path(scratch) / 'art')
        for aid, data in blobs.items():
            store.import_zip(data, expected_addon_id=aid, expected_version=base.PACKAGES[aid][0], source=label)
        library = BuildLibrary(scratch + '/lib')
        with bundle.registration_inputs() as inputs:
            entry = library.register(*inputs)
        if policy == 'sentinel':        # the base preparer also selects its entry in the SOURCE library
            library.select(entry.entry_id, base.PROFILE)
        fd = _open_dir(scratch + '/lib')
        try:
            registry = _read_at(fd, 'registry.json')
            selection = _read_at(fd, 'selection.json') if policy == 'sentinel' else None
            builds = _open_sub(fd, ['builds'])
            try:
                envelope = _read_at(builds, entry.entry_id + '.json')
            finally:
                os.close(builds)
        finally:
            os.close(fd)
        artifacts = {}
        adir = Path(scratch) / 'art' / 'artifacts'
        for aid, (_v, digest) in base.PACKAGES.items():
            artifacts[digest] = ((adir / (digest + '.zip')).read_bytes(), (adir / (digest + '.json')).read_bytes())
    return {'policy': 'sentinel-only' if policy == 'sentinel' else 'mdblist.user-variant-PENDING-REVIEW',
            'entry_id': entry.entry_id, 'build_id': entry.build_id, 'build_version': entry.build_version,
            'registry': registry, 'selection': selection, 'envelope': envelope, 'overlay_id': overlay.overlay_id,
            'overlay': (_canonical_json(overlay.to_dict()) + '\n').encode(),
            'artifacts': artifacts, 'fingerprint': frozen.fingerprint(), 'frozen': frozen}


def _snapshot(source):
    """Read every source file once, no-follow, refusing anything unexpected."""
    source = Path(source)
    root = _open_dir(source)
    files = {}
    try:
        def walk(fd, prefix):
            for name in sorted(os.listdir(fd)):
                st = os.lstat(name, dir_fd=fd)
                rel = prefix + name
                if stat.S_ISDIR(st.st_mode):
                    sub = os.open(name, _DIR, dir_fd=fd)
                    try:
                        walk(sub, rel + '/')
                    finally:
                        os.close(sub)
                elif stat.S_ISREG(st.st_mode):
                    files[rel] = _read_at(fd, name)
                else:
                    _refuse('SOURCE_UNSAFE_ENTRY')
        walk(root, '')
    finally:
        os.close(root)
    return files


def _unique_members(pairs):
    """object_pairs_hook: refuse a repeated member name at any depth (names are already unescaped)."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate member')
        out[key] = value
    return out


def _refuse_constant(_name):
    raise ValueError('non-finite constant')


def _load_provenance(raw):
    """Strict UTF-8 JSON with no duplicate members and no NaN/Infinity; anything else raises."""
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_members, parse_constant=_refuse_constant)


def _provenance_matches(provenance, policy, expected):
    """Exact match of the provenance record against identities regenerated from the pinned definitions.

    Nothing in the record is trusted: every identity is compared with the authenticated canonical material,
    the key set must be exactly the producer's, and a claimed review status is only a consistency check
    against the pinned constant (it is never admission authority). ``overlay_values`` is descriptive text.
    """
    from tools import bm_item8_fixture as base
    from tools import bm_item8_fixture_variant as variant
    if not isinstance(provenance, dict):
        return False
    want = {'label': variant.LABEL if policy == 'variant' else base.LABEL,
            'entry_id': expected['entry_id'], 'profile': base.PROFILE,
            'software_fingerprint': expected['fingerprint'],
            'packages': {aid: {'version': v, 'sha256': h} for aid, (v, h) in base.PACKAGES.items()},
            'capture_performed': False, 'runtime_performed': False}
    if policy == 'variant':
        want.update(variant='mdblist.user', status='PENDING_INDEPENDENT_REVIEW',
                    build_id=expected['build_id'], overlay_id=expected['overlay_id'])
    if set(provenance) != set(want) | {'overlay_values'} or not isinstance(provenance['overlay_values'], str):
        return False
    return all(type(provenance[k]) is type(v) and provenance[k] == v for k, v in want.items())


def inspect_source(source, *, admit_variant=False):
    """Authenticate an untrusted source against regenerated canonical material."""
    source = Path(source)
    if not source.is_absolute():
        _refuse('SOURCE_PATH_INVALID')
    files = _snapshot(source)
    # Locks are empty bookkeeping files; ignore them and everything else is compared.
    ignored = {'library/library.lock', _AD.replace('addon_data/', 'profile/addon_data/') + '/private_overlays/create.lock'}
    for rel in ignored:
        if rel in files and files[rel] != b'':
            _refuse('SOURCE_NOT_CANONICAL')
        files.pop(rel, None)
    try:
        provenance = _load_provenance(files.pop('provenance.json'))
    except Exception:
        _refuse('SOURCE_PROVENANCE_INVALID')
    policies = ['sentinel'] + (['variant'] if admit_variant else [])
    for policy in policies:
        expected = _expected_material(policy)
        want = {
            'library/registry.json': expected['registry'],
            'library/builds/%s.json' % expected['entry_id']: expected['envelope'],
            'profile/%s/private_overlays/%s.json' % (_AD, expected['overlay_id']): expected['overlay'],
        }
        if expected['selection'] is not None:      # source-only bookkeeping; never published
            want['library/selection.json'] = expected['selection']
        for digest, (zbytes, jbytes) in expected['artifacts'].items():
            want['artifacts-store/artifacts/%s.zip' % digest] = zbytes
            want['artifacts-store/artifacts/%s.json' % digest] = jbytes
        if files != want:
            continue
        if not _provenance_matches(provenance, policy, expected):
            _refuse('SOURCE_PROVENANCE_INCONSISTENT')
        expected.pop('frozen')
        expected.pop('selection')
        return expected
    _refuse('SOURCE_NOT_CANONICAL')


# ------------------------------------------------------------------------ destination side
def _kodi_running(app=TEST_APP):
    """False only when pgrep conclusively reports no match; anything else raises."""
    out = subprocess.run(['pgrep', '-f', app + '/Contents/MacOS/'], capture_output=True, text=True, timeout=20)
    if out.returncode == 0 and out.stdout.strip():
        return True
    if out.returncode == 1 and not out.stdout.strip() and not out.stderr.strip():
        return False
    raise RuntimeError('process state inconclusive')


def _assert_idle(probe):
    try:
        running = probe()
    except Exception:
        _refuse('DEST_PROCESS_STATE_INCONCLUSIVE')
    if running is not False:
        _refuse('DEST_KODI_RUNNING' if running is True else 'DEST_PROCESS_STATE_INCONCLUSIVE')


def _uuid(userdata_fd):
    data = _read_at(userdata_fd, 'guisettings.xml', 8 * 1024 * 1024)
    try:
        root = ET.fromstring(data)
        return next((s.text or '' for s in root.iter('setting') if s.get('id') == 'services.deviceuuid'), '')
    except Exception:
        _refuse('DEST_IDENTITY_UNREADABLE')


def write_disposable_marker(portable, *, expected_device_uuid):
    """Written ONLY by the swap procedure, after ``portable`` is the disposable clone and
    ``<portable>.af3-preserved`` is the untouched original. Refuses to overwrite."""
    portable = Path(portable)
    fd = _open_dir(portable)
    try:
        record = {'schema': 1, 'purpose': 'redlight-native-qualification', 'device_uuid': expected_device_uuid,
                  'portable_path': str(portable), 'portable_identity': _ident(fd),
                  'preserved_original': str(portable) + PRESERVED_SUFFIX}
        _create_at(fd, DISPOSABLE_MARKER, (json.dumps(record, sort_keys=True) + '\n').encode(), 0o600)
    finally:
        os.close(fd)


def _validate_marker(portable_fd, portable, uuid):
    try:
        fd = os.open(DISPOSABLE_MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=portable_fd)
    except OSError:
        _refuse('DEST_NOT_MARKED_DISPOSABLE')
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            _refuse('DEST_MARKER_INVALID')
        data = os.read(fd, 65536)
    finally:
        os.close(fd)
    try:
        rec = json.loads(data)
        ok = (set(rec) == {'schema', 'purpose', 'device_uuid', 'portable_path', 'portable_identity',
                           'preserved_original'}
              and rec['schema'] == 1 and rec['purpose'] == 'redlight-native-qualification'
              and rec['device_uuid'] == uuid and rec['portable_path'] == str(portable)
              and rec['portable_identity'] == _ident(portable_fd)
              and rec['preserved_original'] == str(portable) + PRESERVED_SUFFIX)
    except Exception:
        ok = False
    if not ok:
        _refuse('DEST_MARKER_INVALID')
    preserved = Path(rec['preserved_original'])
    try:
        st = os.lstat(preserved)
    except OSError:
        _refuse('DEST_MARKER_INVALID')
    if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) == tuple(_ident(portable_fd)):
        _refuse('DEST_MARKER_INVALID')


class Destination:
    """Authenticated destination: held no-follow descriptors plus recorded identities."""

    def __init__(self, userdata, *, expected_device_uuid, isolated_root, process_probe, admission=None):
        self.admission = admission     # bm_redlight_admission.DisposableAdmission (independent authority)
        self.userdata = Path(userdata)
        self.portable = self.userdata.parent
        self.uuid = expected_device_uuid
        self.probe = process_probe
        self.isolated = isolated_root is not None
        if admission is not None:
            from tools import bm_redlight_admission as bridge
            from tools import bm_profile_isolation as isolation
            if (type(admission) is not bridge.DisposableAdmission
                    or not isinstance(admission.helper, isolation.Isolation)):
                _refuse('DEST_ADMISSION_INVALID')                # no duck-typed or forged authority
            allowed = admission.portable                          # the helper's own authorized profile
        elif isolated_root is not None and Path(isolated_root) != Path(TEST_APP_PORTABLE):
            allowed = Path(isolated_root)                         # offline fabricated roots only
        else:
            _refuse('DEST_ADMISSION_REQUIRED')                    # the real profile is never marker-authorized
        if self.userdata.name != 'userdata' or self.portable != allowed or not self.userdata.is_absolute():
            _refuse('DEST_NOT_AUTHORIZED_TARGET')
        self.fds = {}
        try:
            self.fds['portable'] = _open_dir(self.portable)
            self.fds['userdata'] = _open_sub(self.fds['portable'], ['userdata'])
            self.fds['addon'] = _open_sub(self.fds['userdata'], ['addon_data', ADDON])
            self.fds['library'] = _open_sub(self.fds['addon'], ['build-library'])
        except TransferRefused:
            self.close()
            _refuse('DEST_NOT_AUTHORIZED_TARGET')
        except BaseException:
            self.close()
            raise
        self.paths = {'portable': str(self.portable), 'userdata': str(self.userdata),
                      'addon': str(self.userdata / _AD), 'library': str(self.userdata / _AD / 'build-library')}
        self.identity = {k: _ident(fd) for k, fd in self.fds.items()}
        try:
            self.verify()
            if _read_at(self.fds['library'], 'registry.json') is None:
                _refuse('DEST_LIBRARY_ABSENT')
        except BaseException:
            self.close()
            raise

    def close(self):
        for fd in self.fds.values():
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = {}

    def verify(self):
        """Re-authenticate everything. Called before every write."""
        for key, path in self.paths.items():
            fd = _open_dir(path)                      # fresh no-follow walk from /
            try:
                if _ident(fd) != self.identity[key] or _ident(self.fds[key]) != self.identity[key]:
                    _refuse('DEST_IDENTITY_CHANGED')
            finally:
                os.close(fd)
        uuid = _uuid(self.fds['userdata'])
        if not self.uuid or uuid != self.uuid:
            _refuse('DEST_IDENTITY_MISMATCH')
        if self.admission is not None:
            try:
                self.admission.recheck(self.fds['portable'])     # bound to the helper-verified tree
            except Exception:
                _refuse('DEST_ADMISSION_INVALID')
        else:
            _validate_marker(self.fds['portable'], self.portable, uuid)    # fabricated roots only
        for name in ('frozen_install_transaction.json', 'restart_transaction.json'):
            if os.path.lexists(self.userdata / _AD / name):
                _refuse('DEST_TRANSACTION_ACTIVE')
        _assert_idle(self.probe)

    def sub(self, rel, *, create=False):
        parts = rel.split('/')
        return _open_sub(self.fds['userdata'], parts[:-1], create=create), parts[-1]

    def read(self, rel):
        d, name = self.sub(rel)
        try:
            return _read_at(d, name)
        finally:
            os.close(d)

    def exists(self, rel):
        try:
            d, name = self.sub(rel)
        except TransferRefused as exc:
            if str(exc) == 'PATH_MISSING':
                return False
            raise
        try:
            return _exists_at(d, name)
        finally:
            os.close(d)


def _exists_at(d, name):
    try:
        os.lstat(name, dir_fd=d)
        return True
    except FileNotFoundError:
        return False


def _registry_entries(data):
    try:
        raw = json.loads(data)
        if set(raw) != {'schema_version', 'entries'} or raw['schema_version'] != 1 or type(raw['schema_version']) is not int:
            raise ValueError
        for key, meta in raw['entries'].items():
            if not _REGISTRY_KEY.fullmatch(key) or set(meta) != {'build_id', 'build_version', 'display_name',
                                                                  'device_profiles'}:
                raise ValueError
        return raw['entries']
    except Exception:
        _refuse('REGISTRY_INVALID')


def _rel_valid(rel):
    return isinstance(rel, str) and any(p.fullmatch(rel) for p in _REL_RES) and '..' not in rel.split('/')


def _planned_files(info):
    """Fixed-rule destination files: (rel, bytes). The ONLY paths any operation may use."""
    out = []
    for digest, (zbytes, jbytes) in sorted(info['artifacts'].items()):
        base = _AD + '/frozen-artifacts/artifacts/' + digest
        out += [(base + '.zip', zbytes), (base + '.json', jbytes)]
    out.append((_AD + '/build-library/builds/%s.json' % info['entry_id'], info['envelope']))
    out.append((_AD + '/private_overlays/%s.json' % info['overlay_id'], info['overlay']))
    return out


def _classify(dest, info):
    """Per-file ownership plan. Refuses pair breakage and collisions; read-only."""
    plan = {}
    entries = _registry_entries(dest.read(_AD + '/build-library/registry.json'))
    if info['entry_id'] in entries or any(
            (m['build_id'], m['build_version']) == (info['build_id'], info['build_version'])
            for m in entries.values()):
        _refuse('COLLISION:BUILD_OR_ENTRY_EXISTS')
    for rel, data in _planned_files(info):
        have = dest.read(rel) if dest.exists(rel) else None
        if rel.endswith('/builds/%s.json' % info['entry_id']) or '/private_overlays/' in rel:
            if have is not None:
                _refuse('COLLISION:' + ('OVERLAY_EXISTS' if '/private_overlays/' in rel else 'ENTRY_FILE_EXISTS'))
            plan[rel] = 'absent'
    for digest, (zbytes, jbytes) in info['artifacts'].items():
        base = _AD + '/frozen-artifacts/artifacts/' + digest
        zhave = dest.read(base + '.zip') if dest.exists(base + '.zip') else None
        jhave = dest.read(base + '.json') if dest.exists(base + '.json') else None
        if zhave is None and jhave is None:
            plan[base + '.zip'] = plan[base + '.json'] = 'absent'
        elif zhave == zbytes and jhave is not None and _same_meta(jhave, jbytes):
            plan[base + '.zip'] = plan[base + '.json'] = 'identical'
        else:
            _refuse('COLLISION:ARTIFACT_PAIR_INVALID')
    plan[_AD + '/build-library/library.lock'] = (
        'absent' if not dest.exists(_AD + '/build-library/library.lock') else 'preexisting')
    return plan


def _same_meta(existing, wanted):
    """Identity fields must match; the free-text ``source`` label may differ."""
    try:
        a, b = json.loads(existing), json.loads(wanted)
    except Exception:
        return False
    a.pop('source', None), b.pop('source', None)
    return a == b


# ------------------------------------------------------------------------------- stage
def stage(source, journal, *, operation, expected_device_uuid, admit_variant=False):
    """Production staging: ALWAYS verifies the actual authorized Test.app profile through the trusted
    admission bridge. There is no isolated-root, marker, probe or admission override on this interface."""
    from tools import bm_redlight_admission as bridge
    helper = bridge.production_isolation()
    admission = bridge.admit(helper, operation, expected_device_uuid=expected_device_uuid)
    return _stage(source, Path(helper.target.userdata_dir), journal, expected_device_uuid=expected_device_uuid,
                  admit_variant=admit_variant, admission=admission, process_probe=_kodi_running)


def _stage(source, userdata, journal, *, expected_device_uuid, admit_variant=False,
           isolated_root=None, process_probe=_kodi_running, admission=None):
    info = inspect_source(source, admit_variant=admit_variant)
    dest = Destination(userdata, expected_device_uuid=expected_device_uuid, isolated_root=isolated_root,
                       process_probe=process_probe, admission=admission)
    if str(journal).startswith(str(dest.portable) + os.sep):
        dest.close()
        _refuse('JOURNAL_PATH_INVALID')
    try:
        journal = _Journal(journal)
    except BaseException:
        dest.close()
        raise
    try:
        if _exists_at(dest.fds['addon'], ATTEMPT_MARKER):
            _refuse('DEST_STAGE_ALREADY_ATTEMPTED')         # one attempt per fresh profile, success or not
        plan = _classify(dest, info)
        pre_registry = dest.read(_AD + '/build-library/registry.json')
        pre_protected = {n: (_sha(d) if (d := _lib_file(dest, n)) is not None else None) for n in PROTECTED}
        os.mkdir('pre', 0o700, dir_fd=journal.fd)
        pre_dir = os.open('pre', _DIR, dir_fd=journal.fd)
        try:
            _create_at(pre_dir, 'registry.json', pre_registry)    # evidence only; never used for rollback
        finally:
            os.close(pre_dir)
        journal.append(kind='intent', identity=dest.identity, paths=dest.paths, device_uuid=dest.uuid,
                       policy=info['policy'], entry_id=info['entry_id'], build_id=info['build_id'],
                       build_version=info['build_version'], overlay_id=info['overlay_id'], plan=plan,
                       files={rel: _sha(data) for rel, data in _planned_files(info)},
                       pre_registry_sha=_sha(pre_registry), pre_protected=pre_protected)
        # Permanent attempt marker, durable before the first mutation. Never removed by the
        # tool; success is established only by the journal's complete record.
        _create_at(dest.fds['addon'], ATTEMPT_MARKER,
                   (json.dumps({'journal': str(journal.path)}) + '\n').encode())
        for rel, data in _planned_files(info):
            if plan.get(rel) != 'absent' or rel.endswith('/builds/%s.json' % info['entry_id']):
                continue
            _write_file(dest, journal, rel, data)
        _register(dest, journal, info, plan, _sha(pre_registry))
        _final_check(dest, info, plan, pre_registry, pre_protected)
        journal.append(kind='complete')                       # evidence of success; the marker is never removed
        return {'entry_id': info['entry_id'], 'policy': info['policy'],
                'created_files': sum(1 for r in journal.find('done'))}
    except TransferRefused as exc:
        if journal.find('intent'):
            _note_failure(journal, str(exc))
        raise
    except Exception as exc:
        _note_failure(journal, type(exc).__name__)
        raise StagingIncomplete(type(exc).__name__) from None
    finally:
        journal.close()
        dest.close()


def _final_check(dest, info, plan, pre_registry, pre_protected):
    dest.verify()
    problems = []
    for rel, data in _planned_files(info):
        if plan.get(rel) == 'absent' and (not dest.exists(rel) or dest.read(rel) != data):
            problems.append('CREATED_FILE:' + rel)
    lock = _AD + '/build-library/library.lock'
    if plan.get(lock) == 'absent' and dest.read(lock) != b'':
        problems.append('LOCK_FILE')
    for name, digest in pre_protected.items():
        data = _lib_file(dest, name)
        if (None if data is None else _sha(data)) != digest:
            problems.append('PROTECTED_STATE_CHANGED:' + name)
    if dest.read(_AD + '/build-library/registry.json') != _post_registry(pre_registry, info):
        problems.append('REGISTRY_NOT_AS_STAGED')
    if problems:
        raise StagingIncomplete('POST_VERIFY:' + ','.join(sorted(set(problems))))


def _note_failure(journal, code):
    try:
        journal.append(kind='failed', error=code)
    except Exception:
        pass


def _lib_file(dest, name):
    return _read_at(dest.fds['library'], name)


def _write_file(dest, journal, rel, data):
    if not _rel_valid(rel):
        _refuse('PATH_INVALID')
    dest.verify()
    journal.append(kind='begin', rel=rel, sha=_sha(data))
    d, name = dest.sub(rel, create=True)
    try:
        _create_at(d, name, data, 0o600)
    finally:
        os.close(d)
    journal.append(kind='done', rel=rel, sha=_sha(data))


def _post_registry(pre_bytes, info):
    """The exact registry bytes production registration would publish for this entry."""
    entries = dict(_registry_entries(pre_bytes))
    entries[info['entry_id']] = _registry_entries(info['registry'])[info['entry_id']]
    return _encode({'schema_version': 1, 'entries': entries})


def _lib_lock(lib_fd, *, create):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_CREAT | os.O_EXCL if create else 0)
    fd = os.open('library.lock', flags, 0o600, dir_fd=lib_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            _refuse('FILE_UNSAFE')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _register(dest, journal, info, plan, pre_sha):
    """Publish the entry through the PINNED library descriptor only.

    The entry and registry bytes are exactly what production ``BuildLibrary.register``
    produced in an isolated scratch library during admission (``_expected_material``);
    publication uses the production ``_atomic`` writer on a descriptor, so a pathname
    substituted after authentication can never receive a write.
    """
    lib = dest.fds['library']
    entry_rel = _AD + '/build-library/builds/%s.json' % info['entry_id']
    lock_rel = _AD + '/build-library/library.lock'
    reg_rel = _AD + '/build-library/registry.json'
    dest.verify()
    journal.append(kind='begin', rel=entry_rel, sha=_sha(info['envelope']))
    journal.append(kind='begin', rel=reg_rel, sha='')
    owns_lock = plan[lock_rel] == 'absent'
    if owns_lock:
        journal.append(kind='begin', rel=lock_rel, sha=EMPTY_SHA)
    lock = _lib_lock(lib, create=owns_lock)
    try:
        pre = _read_at(lib, 'registry.json')
        if pre is None or _sha(pre) != pre_sha:
            _refuse('REGISTRY_CHANGED')
        post = _post_registry(pre, info)
        try:
            os.mkdir('builds', 0o700, dir_fd=lib)
        except FileExistsError:
            pass
        try:
            builds = os.open('builds', _DIR, dir_fd=lib)
        except OSError:
            _refuse('PATH_UNSAFE')
        try:
            _create_at(builds, info['entry_id'] + '.json', info['envelope'])
        finally:
            os.close(builds)
        dest.verify()
        if _sha(_read_at(lib, 'registry.json')) != pre_sha:
            _refuse('REGISTRY_CHANGED')
        _atomic(lib, 'registry.json', post)
    finally:
        os.close(lock)
    dest.verify()
    journal.append(kind='done', rel=entry_rel, sha=_sha(dest.read(entry_rel)))
    journal.append(kind='done', rel=reg_rel, sha=_sha(dest.read(reg_rel)))
    if owns_lock:
        journal.append(kind='done', rel=lock_rel, sha=_sha(dest.read(lock_rel)))
