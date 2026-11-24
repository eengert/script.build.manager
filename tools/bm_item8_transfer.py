"""Offline qualification transfer of an authored Item 8 fixture into a disposable profile.

QUALIFICATION TOOL ONLY. Not product code, not capture, not Create, not Install.
It registers one reviewed fixture into one authenticated destination and can reverse
exactly what it added. It never selects a build, never touches applied, publication
or transaction state, never launches Kodi and never prints a private value.

Trust model (corrected after independent review of cc66332):

* The SOURCE is untrusted data. Its self-reported provenance is not authority.
  ``inspect_source`` snapshots every source file once (no-follow reads) and requires
  the snapshot to equal, byte for byte, the material regenerated from the pinned
  public archive for exactly one admitted policy (sentinel-only, or the pending-review
  mdblist.user variant when ``admit_variant``). Only the in-memory snapshot is ever
  published, so the source cannot be swapped between admission and publication.
* The DESTINATION is reached only through directory descriptors opened without
  following links, and its identity (path, device/inode of every directory, a strictly
  validated disposable marker bound to the swap procedure, ``services.deviceuuid``,
  Kodi idle, no transaction) is re-verified before every write.
* Every write is journalled first (append-only, hash-chained, bounded) as BEGIN/DONE
  with per-file pre-existing versus created ownership. COMPLETE is written only after
  final verification. Interrupted or ambiguous work is kept as evidence, never guessed
  or cleaned up. Unstage moves only files the validated journal proves were created,
  at paths rebuilt from fixed rules, never from journal-supplied paths.

Known limitation: a hostile same-user process that swaps a verified directory between
a check and the next system call is not excluded; identity is re-checked before every
write and on completion, which detects (not prevents) such a swap.
"""
from __future__ import annotations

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
from resources.lib.build_library import BuildLibrary
from resources.lib.private_overlay import PrivateOverlayStore, _canonical_json

TEST_APP = '/Applications/Kodi Build Manager Test.app'
TEST_APP_PORTABLE = TEST_APP + '/Contents/Resources/Kodi/portable_data'
DISPOSABLE_MARKER = '.bm-disposable-profile.json'
PRESERVED_SUFFIX = '.af3-preserved'
ADDON = 'script.build.manager'
_AD = 'addon_data/' + ADDON
PROTECTED = ('selection.json', 'applied.json', 'applied-publication.json')
LIB_STATE = ('registry.json',) + PROTECTED
JOURNAL_LIMIT = 1024 * 1024
MAX_RECORDS = 256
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
    """Append-only, hash-chained, bounded operation record in a NEW directory."""

    def __init__(self, path, *, create):
        self.path = Path(path)
        if not self.path.is_absolute():
            _refuse('JOURNAL_PATH_INVALID')
        parent = _open_dir(self.path.parent)
        try:
            if create:
                if os.path.lexists(self.path):
                    _refuse('JOURNAL_PATH_INVALID')
                os.mkdir(self.path.name, 0o700, dir_fd=parent)
            self.fd = os.open(self.path.name, _DIR, dir_fd=parent)
        except OSError:
            _refuse('JOURNAL_PATH_INVALID')
        finally:
            os.close(parent)
        self.records = [] if create else self._load()
        self._tip = self.records[-1]['hash'] if self.records else '0' * 64

    def _load(self):
        raw = _read_at(self.fd, 'journal.jsonl', JOURNAL_LIMIT)
        if raw is None:
            _refuse('JOURNAL_MISSING')
        out, prev = [], '0' * 64
        lines = raw.decode('utf-8').splitlines()
        if not lines or len(lines) > MAX_RECORDS:
            _refuse('JOURNAL_INVALID')
        for index, line in enumerate(lines):
            try:
                rec = json.loads(line)
                body = {k: v for k, v in rec.items() if k != 'hash'}
                ok = (rec['seq'] == index and rec['prev'] == prev
                      and rec['hash'] == _sha(_canonical_json(body).encode()))
            except Exception:
                ok = False
            if not ok:
                _refuse('JOURNAL_INVALID')
            out.append(rec)
            prev = rec['hash']
        return out

    def append(self, **fields):
        if len(self.records) >= MAX_RECORDS:
            _refuse('JOURNAL_FULL')
        body = dict(fields, seq=len(self.records), prev=self._tip)
        rec = dict(body, hash=_sha(_canonical_json(body).encode()))
        line = (json.dumps(rec, sort_keys=True) + '\n').encode()
        fd = os.open('journal.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600,
                     dir_fd=self.fd)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(self.fd)
        self.records.append(rec)
        self._tip = rec['hash']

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
        provenance = json.loads(files.pop('provenance.json'))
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
        if (provenance.get('entry_id') != expected['entry_id'] or provenance.get('capture_performed') is not False
                or provenance.get('runtime_performed') is not False
                or provenance.get('software_fingerprint') != expected['fingerprint']):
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

    def __init__(self, userdata, *, expected_device_uuid, isolated_root, process_probe):
        self.userdata = Path(userdata)
        self.portable = self.userdata.parent
        self.uuid = expected_device_uuid
        self.probe = process_probe
        allowed = Path(isolated_root) if isolated_root is not None else Path(TEST_APP_PORTABLE)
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
        _validate_marker(self.fds['portable'], self.portable, uuid)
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
def stage(source, userdata, journal, *, expected_device_uuid, admit_variant=False,
          isolated_root=None, process_probe=_kodi_running):
    info = inspect_source(source, admit_variant=admit_variant)
    dest = Destination(userdata, expected_device_uuid=expected_device_uuid, isolated_root=isolated_root,
                       process_probe=process_probe)
    if str(journal).startswith(str(dest.portable) + os.sep):
        dest.close()
        _refuse('JOURNAL_PATH_INVALID')
    try:
        journal = _Journal(journal, create=True)
    except BaseException:
        dest.close()
        raise
    try:
        plan = _classify(dest, info)
        pre_registry = dest.read(_AD + '/build-library/registry.json')
        pre_protected = {n: (_sha(d) if (d := _lib_file(dest, n)) is not None else None) for n in PROTECTED}
        pre_dir = None
        os.mkdir('pre', 0o700, dir_fd=journal.fd)
        pre_dir = os.open('pre', _DIR, dir_fd=journal.fd)
        try:
            _create_at(pre_dir, 'registry.json', pre_registry)
        finally:
            os.close(pre_dir)
        journal.append(kind='intent', identity=dest.identity, paths=dest.paths, device_uuid=dest.uuid,
                       policy=info['policy'], entry_id=info['entry_id'], build_id=info['build_id'],
                       build_version=info['build_version'], overlay_id=info['overlay_id'],
                       plan=plan, files={rel: _sha(data) for rel, data in _planned_files(info)},
                       pre_registry_sha=_sha(pre_registry), pre_protected=pre_protected,
                       pre_entries=sorted(_registry_entries(pre_registry)),
                       registry_inputs=_sha(info['envelope']))
        for rel, data in _planned_files(info):
            if plan.get(rel) != 'absent' or rel.endswith('/builds/%s.json' % info['entry_id']):
                continue
            _write_file(dest, journal, rel, data)
        _register(dest, journal, info, plan)
        _verify_state(dest, journal, final=True)
        journal.append(kind='complete')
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


def _register(dest, journal, info, plan):
    dest.verify()
    entry_rel = _AD + '/build-library/builds/%s.json' % info['entry_id']
    journal.append(kind='begin', rel=entry_rel, sha=_sha(info['envelope']))
    journal.append(kind='begin', rel=_AD + '/build-library/registry.json', sha='')
    lock_rel = _AD + '/build-library/library.lock'
    if plan[lock_rel] == 'absent':
        journal.append(kind='begin', rel=lock_rel, sha=EMPTY_SHA)
    with tempfile.TemporaryDirectory(prefix='bm-transfer-', dir=str(Path(journal.path))) as scratch:
        envelope = json.loads(info['envelope'])
        scratch = Path(scratch)
        (scratch / 'manifest.json').write_text(json.dumps(envelope['manifest']))
        (scratch / 'frozen.json').write_text(json.dumps(envelope['frozen']))
        (scratch / 'packages').mkdir()
        entry = BuildLibrary(dest.paths['library']).register(
            str(scratch / 'manifest.json'), str(scratch / 'frozen.json'), str(scratch / 'packages'))
    if entry.entry_id != info['entry_id']:
        raise StagingIncomplete('ENTRY_ID_DIVERGED')
    dest.verify()
    after = _registry_entries(dest.read(_AD + '/build-library/registry.json'))
    expected = set(_intent(journal)['pre_entries']) | {info['entry_id']}
    if set(after) != expected:
        raise StagingIncomplete('REGISTRY_UNEXPECTED')
    journal.append(kind='done', rel=entry_rel, sha=_sha(dest.read(entry_rel)))
    journal.append(kind='done', rel=_AD + '/build-library/registry.json',
                   sha=_sha(dest.read(_AD + '/build-library/registry.json')))
    if plan[lock_rel] == 'absent':
        journal.append(kind='done', rel=lock_rel, sha=_sha(dest.read(lock_rel)))


def _intent(journal):
    found = journal.find('intent')
    if len(found) != 1:
        _refuse('JOURNAL_INVALID')
    rec = found[0]
    for rel in list(rec['files']) + list(rec['plan']):
        if not _rel_valid(rel):
            _refuse('JOURNAL_PATH_INVALID')
    return rec


def _created(rec):
    """Files this operation created: plan ownership 'absent' only, never 'identical'."""
    return sorted(rel for rel, own in rec['plan'].items() if own == 'absent')


def _verify_state(dest, journal, *, final):
    rec = _intent(journal)
    dest.verify()
    problems = []
    done = {r['rel']: r['sha'] for r in journal.find('done')}
    for rel in _created(rec):
        data = dest.read(rel) if dest.exists(rel) else None
        want = done.get(rel)
        if rel.endswith('/registry.json'):
            continue
        if data is None or want is None or _sha(data) != want:
            problems.append('CREATED_FILE:' + rel)
    for name, digest in rec['pre_protected'].items():
        data = _lib_file(dest, name)
        if (None if data is None else _sha(data)) != digest:
            problems.append('PROTECTED_STATE_CHANGED:' + name)
    entries = _registry_entries(dest.read(_AD + '/build-library/registry.json'))
    if not set(rec['pre_entries']) <= set(entries) or rec['entry_id'] not in entries:
        problems.append('LIBRARY_ENTRIES_WRONG')
    overlay = PrivateOverlayStore(dest.userdata).load(rec['overlay_id'])
    if (_canonical_json(overlay.to_dict()) + '\n').encode() != dest.read(_AD + '/private_overlays/%s.json' % rec['overlay_id']):
        problems.append('OVERLAY_DIVERGED')
    if problems:
        if final:
            raise StagingIncomplete('POST_VERIFY:' + ','.join(sorted(set(problems))))
    return sorted(set(problems))


def verify_staged(journal, userdata, *, expected_device_uuid, isolated_root=None, process_probe=_kodi_running):
    j = _Journal(journal, create=False)
    dest = Destination(userdata, expected_device_uuid=expected_device_uuid, isolated_root=isolated_root,
                       process_probe=process_probe)
    try:
        rec = _intent(j)
        if dest.identity != rec['identity'] or dest.paths != rec['paths']:
            _refuse('DEST_IDENTITY_CHANGED')
        if not j.find('complete'):
            return ['STAGE_NOT_COMPLETE']
        return _verify_state(dest, j, final=False)
    finally:
        j.close()
        dest.close()


# ----------------------------------------------------------------------------- unstage
def unstage(journal, userdata, evidence_dir, *, expected_device_uuid, isolated_root=None,
            process_probe=_kodi_running):
    """Exact, resumable reversal of a COMPLETE stage. Moves, never deletes; never guesses."""
    j = _Journal(journal, create=False)
    dest = Destination(userdata, expected_device_uuid=expected_device_uuid, isolated_root=isolated_root,
                       process_probe=process_probe)
    try:
        rec = _intent(j)
        if not j.find('complete') or j.find('unstage-complete'):
            _refuse('UNSTAGE_NOT_APPLICABLE')
        if dest.identity != rec['identity'] or dest.paths != rec['paths'] or dest.uuid != rec['device_uuid']:
            _refuse('DEST_IDENTITY_CHANGED')
        _load_backup(j, rec)                      # validate before anything is moved
        resuming = bool(j.find('unstage-intent'))
        files = [r for r in _created(rec) if not r.endswith('/registry.json')]
        if resuming:
            evidence_dir = Path(j.find('unstage-intent')[0]['evidence'])
        else:
            problems = _verify_state(dest, j, final=False)
            if problems:
                _refuse('UNSTAGE_STATE_NOT_AS_STAGED')
            evidence_dir = Path(evidence_dir)
            if (not evidence_dir.is_absolute() or str(evidence_dir).startswith(str(dest.portable) + os.sep)
                    or os.path.lexists(evidence_dir)):
                _refuse('EVIDENCE_PATH_INVALID')
            os.mkdir(evidence_dir, 0o700)
            j.append(kind='unstage-intent', evidence=str(evidence_dir), files=files)
        parent = _open_dir(evidence_dir.parent)
        try:
            ev = os.open(evidence_dir.name, _DIR, dir_fd=parent)
        except OSError:
            _refuse('EVIDENCE_PATH_INVALID')
        finally:
            os.close(parent)
        try:
            for index, rel in enumerate(files):
                _move_one(dest, j, ev, index, rel, rec)
            _restore_registry(dest, j, rec)
        finally:
            os.close(ev)
        j.append(kind='unstage-complete')
        return {'moved': len(files), 'registry_restored': True}
    finally:
        j.close()
        dest.close()


def _move_one(dest, j, ev, index, rel, rec):
    done = {r['rel']: r['sha'] for r in j.find('done')}
    want = done.get(rel)
    name = '%03d-%s' % (index, rel.rsplit('/', 1)[1])
    if any(r.get('rel') == rel for r in j.find('unstage-done')):
        return
    dest.verify()
    present = dest.exists(rel)
    saved = _read_at(ev, name) if _exists_at(ev, name) else None
    if want is None:
        _refuse('JOURNAL_INVALID')
    if present:
        data = dest.read(rel)
        if _sha(data) != want:
            _refuse('UNSTAGE_STATE_NOT_AS_STAGED')
        if saved is not None and saved != data:
            _refuse('EVIDENCE_DIVERGED')
        j.append(kind='unstage-begin', rel=rel)
        if saved is None:
            _create_at(ev, name, data)
        d, base = dest.sub(rel)
        try:
            os.unlink(base, dir_fd=d)
            os.fsync(d)
        finally:
            os.close(d)
    elif saved is None or _sha(saved) != want:
        _refuse('UNSTAGE_AMBIGUOUS_FILE')
    j.append(kind='unstage-done', rel=rel)


def _load_backup(j, rec):
    """Independently validate the journalled registry backup against the intent."""
    try:
        pre_fd = os.open('pre', _DIR, dir_fd=j.fd)
    except OSError:
        _refuse('REGISTRY_BACKUP_INVALID')
    try:
        backup = _read_at(pre_fd, 'registry.json')
    finally:
        os.close(pre_fd)
    if backup is None or _sha(backup) != rec['pre_registry_sha']:
        _refuse('REGISTRY_BACKUP_INVALID')
    entries = _registry_entries(backup)
    if sorted(entries) != rec['pre_entries']:
        _refuse('REGISTRY_BACKUP_INVALID')
    return backup, entries


def _restore_registry(dest, j, rec):
    reg_rel = _AD + '/build-library/registry.json'
    if any(r.get('rel') == reg_rel for r in j.find('unstage-done')):
        return
    backup, entries = _load_backup(j, rec)
    current = dest.read(reg_rel)
    dest.verify()
    j.append(kind='unstage-begin', rel=reg_rel)
    if _sha(current) != rec['pre_registry_sha']:
        extra = set(_registry_entries(current)) - set(entries)
        if extra != {rec['entry_id']}:
            _refuse('UNSTAGE_STATE_NOT_AS_STAGED')
        temp = '.registry.restore'
        _create_at(dest.fds['library'], temp, backup)
        os.rename(temp, 'registry.json', src_dir_fd=dest.fds['library'], dst_dir_fd=dest.fds['library'])
        os.fsync(dest.fds['library'])
    if _sha(dest.read(reg_rel)) != rec['pre_registry_sha']:
        raise StagingIncomplete('REGISTRY_RESTORE_UNVERIFIED')
    j.append(kind='unstage-done', rel=reg_rel)
