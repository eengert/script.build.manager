"""PROPOSED test-only Item 8 fixture variant: one nonfunctional, non-default value.

STATUS: PENDING INDEPENDENT REVIEW. NOT ADMITTED FOR LIVE USE.

This module neither imports into nor changes ``tools/bm_item8_fixture.py``, whose
sentinel-only policy (exactly ``pm.account_id = empty_setting``) is preserved
unchanged. The variant has its own build and overlay identities so both can
coexist, and its own exact-equality admission: the overlay must contain exactly
one value, ``mdblist.user`` = ``VARIANT_VALUE``, nothing else.

Source evidence for why this field is inert while no token is present
(Red Light 2.6.8, SHA-256 64036b81..., read only, never executed):

* ``modules/settings.py`` ``mdblist_user_active()`` is true only when
  ``mdblist.user``, ``mdblist.token`` AND ``mdblist.refresh`` all differ from their
  defaults (``empty_setting`` / ``0`` / ``0``). Every service monitor and indexer
  gates on that predicate (``service.py`` MdblistMonitor, indexers, watched_status).
* ``mdblist.user`` is otherwise only written by the OAuth flow
  (``apis/mdblist_api.py`` lines 558/581), listed in settings-preservation sets
  (``caches/settings_cache.py`` 35, 1259) and displayed by the settings skin
  (``settings_manager.xml``). No code reads it into a URL, header or request.

This is source review, not runtime proof. See docs/ITEM8_NATIVE_REDLIGHT_PREPARATION.md.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from resources.lib.artifacts import ArtifactStore
from resources.lib.build_library import BuildLibrary, _directory
from resources.lib.create_capture import PreparedPublicBundle
from resources.lib.frozen_install import validate_frozen_install_plan
from resources.lib.manifest import validate_manifest
from resources.lib.private_overlay import PrivateOverlay, PrivateOverlayStore, validate_private_overlay
from resources.lib.private_resource import StructuredPrivateResourceOverlay, StructuredPrivateValue
from resources.lib.redlight_resource import redlight_declaration
from resources.lib.resolver import resolve_manifest
from tools import bm_item8_fixture as base

LABEL = 'AUTHORED QUALIFICATION FIXTURE VARIANT (mdblist.user) — NOT CAPTURED STATE — PENDING INDEPENDENT REVIEW'
BUILD = 'bm-item8-authored-mdblist-user'
OVERLAY = 'item8-authored-mdblist-user'
PROFILE = base.PROFILE
FIELD = 'mdblist.user'
VARIANT_VALUE = 'BM_FAKE_NONFUNCTIONAL_USER'


def variant_frozen(frozen):
    return replace(frozen, build_id=BUILD, name='Item 8 authored qualification (mdblist.user variant)')


def material(frozen):
    declaration = redlight_declaration()
    base._require(any(f.field_id == FIELD for f in declaration.fields))
    resource = StructuredPrivateResourceOverlay('redlight.settings', 'plugin.video.redlight',
        '2.6.8', 'redlight-settings-v1', (StructuredPrivateValue(FIELD, 'string', VARIANT_VALUE),))
    overlay = PrivateOverlay(OVERLAY, 'sha256:' + frozen.fingerprint(), (), resources=(resource,))
    document = {'schema_version': 1, 'build': {'id': BUILD, 'version': '1.0.0', 'name': frozen.name},
        'addons': [{'addon_id': 'plugin.video.redlight', 'state': 'enabled'}],
        'config': {'structured_private_resources': [declaration.safe_dict()]},
        'platform_profiles': {'macos': {}},
        'device_profiles': {PROFILE: {'extends': 'macos'}},
        'private_overlay': {'type': 'local_file', 'overlay_id': OVERLAY, 'required': True}}
    desired = resolve_manifest(validate_manifest(document), PROFILE)
    validate_private_overlay(overlay, (), expected_source_software_fingerprint=frozen.fingerprint(),
        expected_overlay_id=OVERLAY, resource_declarations=desired.config.structured_private_resources)
    bundle = PreparedPublicBundle(json.dumps({'schema_version': 1, 'manifest': document,
        'frozen': frozen.to_dict(), 'packages': {}}))
    return bundle, overlay


def validate_variant_overlay(frozen, overlay):
    """Exact equality: one declared field, one fixed fake value, bound to this graph."""
    _, expected = material(frozen)
    base._require(overlay.to_dict() == expected.to_dict())
    values = [v for r in overlay.resources for v in r.values]
    base._require([(v.field_id, v.value) for v in values] == [(FIELD, VARIANT_VALUE)])
    return overlay


def prepare(*, archive, pil_xml, output):
    """Same offline contract as the base preparer: new /private/tmp root, no reuse."""
    output = Path(output)
    base._require(output.is_absolute() and output.parent == Path('/private/tmp')
                  and output.name.startswith('bm-item8-') and output.name not in ('.', '..'))
    frozen, blobs = base.validate_inputs(archive, pil_xml)
    frozen = variant_frozen(frozen)
    base.validate_builtin_closure(frozen)
    bundle, overlay = material(frozen)
    validate_variant_overlay(frozen, overlay)
    with _directory('/private/tmp') as parent:
        os.mkdir(output.name, 0o700, dir_fd=parent)
    with ExitStack() as stack:
        stack.enter_context(_directory(str(output)))
        store = ArtifactStore(output / 'artifacts-store')
        for aid, data in blobs.items():
            store.import_zip(data, expected_addon_id=aid, expected_version=base.PACKAGES[aid][0],
                             source='authored Item 8 variant: pinned public archive')
        validate_frozen_install_plan(frozen, store)
        library = BuildLibrary(str(output / 'library'))
        with bundle.registration_inputs() as inputs:
            entry = library.register(*inputs)
        PrivateOverlayStore(output / 'profile').save(overlay)
        record = {'label': LABEL, 'variant': 'mdblist.user', 'status': 'PENDING_INDEPENDENT_REVIEW',
                  'entry_id': entry.entry_id, 'profile': PROFILE, 'build_id': BUILD, 'overlay_id': OVERLAY,
                  'software_fingerprint': frozen.fingerprint(),
                  'packages': {aid: {'version': v, 'sha256': h} for aid, (v, h) in base.PACKAGES.items()},
                  'overlay_values': 'One nonfunctional non-default value for mdblist.user; no token, no real account',
                  'capture_performed': False, 'runtime_performed': False}
        with open(output / 'provenance.json', 'x', encoding='utf-8') as stream:
            json.dump(record, stream, indent=2); stream.write('\n')
        return record
