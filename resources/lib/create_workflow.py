"""Trusted Create composition. Only execute() crosses the confirmed write boundary."""
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import re
import unicodedata
from pathlib import Path

from resources.lib.a15_observation import observe_create_roots
from resources.lib.build_library import LibraryConflict
from resources.lib.config import ConfigPackageLoader
from resources.lib.create_capture import (CreateBuildRequest, CreateCaptureStatus, PublicCaptureSpecification,
    PublicCaptureSpecification, PublicSettingTarget, PreparedPublicBundle)
from resources.lib.failure_catalog import (UNREADABLE_ID, UNREADABLE_VERSION, normalize_failure, safe_addon_id,
                                           safe_version)
from resources.lib.failure_diagnostics import emit
from resources.lib.dependencies import _is_system_dependency
from resources.lib.manifest import SettingTargetKind, validate_manifest
from resources.lib.resolver import resolve_manifest
from resources.lib.private_overlay import PrivateOverlayConflict, PrivateOverlay, validate_private_overlay
from resources.lib.frozen import CaptureCancelled, FrozenBuildManifest, InstalledOrigin
from resources.lib.redlight_resource import redlight_declaration


class CreateCancelled(Exception):
    """The user chose to stop Create (for example at the local-copy consent). Nothing is registered."""


@dataclass(frozen=True)
class LocalCaptureDecision:
    """The user's per-package answers at the D-033 consent: package a local copy, or exclude the package."""
    approved: tuple = ()
    excluded: tuple = ()


class CreateValidationError(ValueError):
    def __init__(self, string_id=32720):
        self.string_id = string_id
        super().__init__('CREATE_VALIDATION_FAILED')


def identity(label):
    if not isinstance(label, str) or not label.strip() or len(label) > 160 or any(ord(c) < 32 for c in label):
        raise CreateValidationError()
    clean = label.strip()
    ascii_name = unicodedata.normalize('NFKD', clean).encode('ascii', 'ignore').decode().lower()
    slug = re.sub('[^a-z0-9]+', '-', ascii_name).strip('-')[:32] or 'build'
    # A digest of the original label prevents punctuation, truncation and Unicode collisions.
    return slug + '-' + hashlib.sha256(clean.encode()).hexdigest()[:12]


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', value) or len(value) > 24:
        raise CreateValidationError(32721)
    return tuple(map(int, value.split('.')))


@dataclass(frozen=True)
class CreateComponent:
    addon_id: str
    label: str
    version: str
    current_skin: bool = False


@dataclass
class CreateSession:
    components: tuple[CreateComponent, ...]
    platform: str
    active_skin: str
    name: str = ''
    version: str = '1.0.0'
    device_label: str = ''
    selected: tuple[str, ...] = ()
    include_private: bool = True

    def choose(self, indices):
        if indices is not None:
            if any(type(i) is not int or not 0 <= i < len(self.components) for i in indices):
                raise CreateValidationError()
            self.selected = tuple(self.components[i].addon_id for i in sorted(set(indices)))


@dataclass(frozen=True)
class CreatePreview:
    request: CreateBuildRequest = field(repr=False)
    excluded_labels: tuple[str, ...]
    private_enabled: bool

    @property
    def counts(self):
        r = self.request
        return (len(r.root_addon_ids), len(self.excluded_labels), len(r.public_capture.settings),
                len(r.public_capture.files), len(r.private_settings), len(r.private_resources))

    def safe_dict(self):
        r = self.request
        return {'build_name': r.build_name, 'version': r.build_version,
                'device_label': r.device_label, 'counts': self.counts,
                'skin_included': r.include_active_skin,
                'private_enabled': self.private_enabled,
                'excluded_labels': self.excluded_labels}


@dataclass(frozen=True)
class CreateTerminal:
    string_id: int
    addon_count: int = 0
    skin_included: bool = False
    private_included: bool = False
    local_copy_count: int = 0
    repository_copy_count: int = 0    # D-039: of those, repository add-ons packaged automatically
    excluded_ids: tuple = ()          # packages left out at the user's request (never uninstalled)
    # Incomplete capture only: (id, exact version, reason, fixed detail, offer, graph, affected ids); see _failure_report.
    failures: tuple = ()
    failure_total: int = 0            # the true number of failed add-ons; ``failures`` is bounded for presentation
    entry_id: str = ''                # the saved Build Library entry (success only); lets the UI offer an export
    def safe_dict(self):
        return dict(vars(self))


class TrustedCaptureCatalog:
    def __init__(self, loader=None):
        self.loader = loader or ConfigPackageLoader(str(Path(__file__).parents[1] / 'config' / 'packages'))

    def compose(self, selected, skin, private, versions):
        settings, files = [], []
        if skin == 'skin.arctic.fuse.3' and skin in selected:
            from resources.lib.af3 import capture_package
            package = self.loader.load_package(capture_package(versions.get(skin)))
            for target in package.settings:
                if target.addon_id != skin or target.target_kind.value != 'skin':
                    raise CreateValidationError()
                settings.append(PublicSettingTarget(target.addon_id, target.key, target.setting_type,
                                                    SettingTargetKind(target.target_kind.value)))
            files.extend(f.destination for f in package.files)
        resources = ()
        declaration = redlight_declaration()
        if private and declaration.owner_addon_id in selected and versions.get(declaration.owner_addon_id) in declaration.supported_versions:
            resources = (declaration,)
        return PublicCaptureSpecification(tuple(settings), tuple(files)), (), resources


class CreateBuildWorkflow:
    def __init__(self, *, inventory, inspect_state, library, engine_factory, private_store_factory,
                 catalog=None, clock=None):
        self.inventory, self.inspect_state, self.library = inventory, inspect_state, library
        self.engine_factory, self.private_store_factory = engine_factory, private_store_factory
        self.catalog = catalog or TrustedCaptureCatalog()
        self.clock = clock or (lambda: datetime.now(timezone.utc).isoformat())
        # D-033: presentation-layer consent callback. None means no local capture is ever offered.
        self.confirm_local_capture = None
        self.confirm_exclusion_only = None   # D-045: (platform-binary pairs) -> pairs to leave out; never packages anything
        self.confirm_exclusions = None     # (excluded ids, dependent ids) -> bool; required before dependents are dropped

    def _is_application_addon(self, addon_id, inventory):
        metadata = self.inventory.read_installed_metadata(addon_id, installed=inventory)
        return metadata is not None and metadata.origin is InstalledOrigin.APPLICATION

    def open(self, device_label):
        state = self.inspect_state()
        if state.platform not in {'macos', 'tvos', 'ios', 'android', 'linux', 'windows'}:
            raise CreateValidationError(32722)
        inventory = self.inventory.get_installed_addons()
        items = {}
        for raw in inventory:
            aid = raw.get('addonid', '')
            kind = raw.get('type', '')
            if not isinstance(aid, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*', aid):
                raise CreateValidationError()
            if aid == 'script.build.manager' or _is_system_dependency(aid):
                continue
            # Trusted application origin, not module type alone, excludes a bundled add-on from managed roots (D-028).
            if aid != state.active_skin and self._is_application_addon(aid, inventory):
                continue
            if aid != state.active_skin and (aid.startswith('script.module.') or kind in {
                    'xbmc.python.module', 'kodi.gameclient', 'kodi.inputstream', 'kodi.vfs',
                    'kodi.audiodecoder', 'kodi.audioencoder', 'kodi.binary.instance', 'xbmc.metadata.scraper',
                    'xbmc.addon.metadata', 'kodi.resource'} or aid.startswith('resource.')):
                continue
            label = raw.get('name')
            if not isinstance(label, str) or not label.strip() or len(label) > 160 or any(ord(c) < 32 for c in label):
                label = aid
            # Kodi markup must not be interpreted as UI instructions.
            label = re.sub(r'\[[^\]]*\]', '', label).strip() or aid
            if aid in items:
                raise CreateValidationError()
            items[aid] = CreateComponent(aid, label, raw.get('version', ''), aid == state.active_skin)
        if not isinstance(state.active_skin, str) or not state.active_skin.startswith('skin.') or state.active_skin not in items:
            raise CreateValidationError(32723)
        components = tuple(sorted(items.values(), key=lambda c: (c.label.casefold(), c.addon_id)))
        return CreateSession(components, state.platform, state.active_skin, device_label=device_label,
                             selected=tuple(c.addon_id for c in components))

    def suggest_version(self, name):
        bid = identity(name)
        entries = [e for e in self.library.list_builds() if e.build_id == bid]
        if any(e.display_name != name.strip() for e in entries):
            raise CreateValidationError(32724)
        versions = [version_tuple(e.build_version) for e in entries]
        if not versions:
            return '1.0.0'
        major, minor, patch = max(versions)
        return f'{major}.{minor}.{patch + 1}'

    def _still_installed(self, pairs):
        """Fresh trusted inventory: every excluded id is installed at exactly the version it was offered with."""
        try:
            rows = [item for item in self.inventory.get_installed_addons()]
            for addon_id, version in pairs:
                matching = [r for r in rows if r.get('addonid') == addon_id]
                if len(matching) != 1 or matching[0].get('version') != version:
                    return False        # changed, missing or ambiguous
        except Exception:
            return False
        return True

    def preview(self, session):
        bid, did = identity(session.name), identity(session.device_label)
        version_tuple(session.version)
        if not session.selected or len(set(session.selected)) != len(session.selected) or not set(session.selected) <= {c.addon_id for c in session.components}:
            raise CreateValidationError(32725)
        # Also detect an existing identity/name conflict before capture.
        self.suggest_version(session.name)
        skin = session.active_skin if session.active_skin in session.selected else ''
        spec, private, resources = self.catalog.compose(session.selected, skin, session.include_private,
                                                       {c.addon_id: c.version for c in session.components})
        overlay_id = ''
        if private or resources:
            overlay_id = 'private-' + hashlib.sha256((bid + ':' + session.version).encode()).hexdigest()[:48]
        request = CreateBuildRequest(bid, session.version, session.name.strip(), session.platform,
            session.platform, did, session.device_label.strip(), tuple(sorted(session.selected)), bool(skin),
            spec, 'captured-public', expected_active_skin=skin, private_settings=private, private_resources=resources,
            private_overlay_id=overlay_id)
        return CreatePreview(request, tuple(c.label for c in session.components if c.addon_id not in session.selected), session.include_private)

    def execute(self, preview, progress=None, should_cancel=None, begin_saving=None):
        """Called only after native confirmation; preserve the one previewed request.

        Optional ``progress(event)`` receives real milestones only: ``('addon', id, index, total)``
        ``('discover',)``, ``('analyze', id)`` and ``('addon', id, index, total)`` from the capture, ``('second_pass',)``
        before capture is repeated for approved local copies, then ``('checking',)`` and ``('saving',)``. ``should_cancel()`` is polled
        between add-ons and once before checking; after ``('saving',)`` the commit can no longer be
        cancelled. ``begin_saving()`` (when given) is the atomic point of no return: it must decide that no Cancel was
        accepted and make saving non-cancellable in one step. It must return True; False means Cancel was accepted
        and an exception means the transition failed, in which case nothing is registered or committed. Cancellation returns ``CreateTerminal(32923)`` with nothing registered.

        ``self.confirm_local_capture`` (D-033, set by the presentation layer) receives the (addon_id, version) pairs whose exact
        original is demonstrably unavailable and returns the pairs the user approved, one by one.
        An answer containing any pair that was not offered is rejected whole. Without it, or with an
        empty answer, no add-on is ever captured locally. A second pass may use only the exact approved
        pairs, so a changed installed version is refused rather than re-authorised.

        Private lock spans register/rollback so another Create cannot adopt a new
        overlay before an ordinary failed registration removes it. A crash may
        leave an unregistered private orphan; it never publishes the wrong data.
        """
        request = preview.request
        excluded_display = ()
        extra = {}
        if progress is not None or should_cancel is not None:
            extra = {'progress': progress, 'should_cancel': should_cancel}
        def note(*event):
            if progress is not None:
                try:
                    progress(event)
                except Exception:
                    pass
        def checkpoint():
            if should_cancel is not None and should_cancel():
                raise CaptureCancelled()
        presented = set()         # exact (id, version) pairs actually handed to the consent step in THIS operation
        reset = getattr(self.inventory, 'reset_source_cache', None)
        if callable(reset):
            reset()               # one Create operation: source lookups are remembered within it, never across
        try:
            engine = self.engine_factory()
            result = engine.capture(request, created_at=self.clock(), **extra)
            candidates = _exact_pairs(getattr(result, 'local_capture_candidates', ()))
            binary_only = _exact_pairs(getattr(result, 'exclusion_only_candidates', ()))
            asks_copy = bool(candidates) and self.confirm_local_capture is not None
            asks_binary = bool(binary_only) and self.confirm_exclusion_only is not None
            if result.status is not CreateCaptureStatus.COMPLETE and (asks_copy or asks_binary):
                approved_raw, excluded_raw = (), ()
                if asks_copy:
                    checkpoint()                                # a pending Cancel wins before any consent is shown
                    answer = self.confirm_local_capture(candidates)
                    presented.update(tuple(pair) for pair in candidates)    # recorded once the step ran to its answer
                    checkpoint()                                # ...and after it, before any more work
                    if isinstance(answer, LocalCaptureDecision):
                        approved_raw, excluded_raw = answer.approved, answer.excluded
                    else:
                        approved_raw, excluded_raw = answer, ()
                approved = _approved_local_pairs(approved_raw, candidates)
                excluded_pairs = _approved_local_pairs(excluded_raw, candidates)
                if set(approved) & set(excluded_pairs):
                    approved = excluded_pairs = ()          # a contradictory answer authorises nothing
                if asks_binary:
                    checkpoint()
                    left_raw = self.confirm_exclusion_only(binary_only)
                    presented.update(tuple(pair) for pair in binary_only)
                    checkpoint()
                    # Only exact offered pairs count, and the answer can never approve packaging anything.
                    excluded_pairs = tuple(sorted(set(excluded_pairs) | set(_approved_local_pairs(left_raw, binary_only))))
                excluded_ids = tuple(sorted(addon_id for addon_id, _ in excluded_pairs))
                first_request, stale = request, False
                if excluded_ids:
                    plan = _exclusion_plan(request, result, excluded_ids)
                    if plan is None:
                        return CreateTerminal(32932)        # excluding it would drop the skin or everything
                    request, removed, dependents, left_out = plan
                    extra['excluded_addon_ids'] = left_out
                    extra['excluded_pairs'] = tuple(excluded_pairs)     # validated again inside the capture snapshot    # the request itself is a persisted format; never extend it
                    if dependents:
                        # Dependent add-ons are only dropped after an explicit, informed confirmation.
                        if self.confirm_exclusions is None:
                            return CreateTerminal(32730)
                        if not self.confirm_exclusions(excluded_ids, dependents):
                            raise CreateCancelled()
                    excluded_display = tuple(sorted(set(removed) | set(excluded_ids) | set(left_out)))
                    checkpoint()
                    # Freshness at the boundary that consumes the exclusions, after every callback has returned: the
                    # authorisation was for these exact identities, and anything changed, missing or ambiguous voids it.
                    if not self._still_installed(excluded_pairs):
                        request, excluded_display, stale = first_request, (), True
                        extra.pop('excluded_addon_ids', None)
                        extra.pop('excluded_pairs', None)
                    else:
                        note('second_pass')
                        result = engine.capture(request, created_at=self.clock(), local_capture_approvals=approved,
                                                **extra)
                elif approved:
                    checkpoint()
                    note('second_pass')
                    result = engine.capture(request, created_at=self.clock(), local_capture_approvals=approved,
                                            **extra)
            if should_cancel is not None and should_cancel():
                raise CaptureCancelled()
        except (CaptureCancelled, CreateCancelled):
            return CreateTerminal(32923)
        except Exception as exc:
            emit('create.capture.capture_errors', exc)
            return CreateTerminal(32732)
        note('checking')
        if result.status is not CreateCaptureStatus.COMPLETE:
            gaps = set(result.gaps)
            category = 32723 if 'ACTIVE_SKIN_UNAVAILABLE' in gaps else 32730 if 'SOFTWARE_INCOMPLETE' in gaps else 32731 if gaps & {
                'PUBLIC_SETTING_UNREADABLE', 'PUBLIC_FILE_UNREADABLE', 'PRIVATE_SETTING_UNREADABLE',
                'PRIVATE_RESOURCE_UNREADABLE'} else 32732
            return CreateTerminal(category, failures=_failure_report(request, result, presented),
                                  failure_total=_failure_total(result))
        if result.public_bundle is None or bool(result.private_overlay) != request.captures_private:
            return CreateTerminal(32732)
        try:
            # Reuse accepted validators at the commit boundary, independently of
            # the capture engine's COMPLETE claim. Bind to public frozen identity.
            public = PreparedPublicBundle(result.public_bundle.canonical_json)
            bundle = public.to_dict()
            frozen = FrozenBuildManifest.from_dict(bundle['frozen'])
            manifest = validate_manifest(bundle['manifest'])
            if (frozen.build_id != request.build_id or manifest.build.id != request.build_id
                    or manifest.build.version != request.build_version):
                raise ValueError()
            desired = resolve_manifest(manifest, request.device_profile_id)
            config = desired.config
            declared_settings = config.private_settings if config else ()
            declared_resources = config.structured_private_resources if config else ()
            if (sorted(declared_settings, key=lambda p: (p.target_kind.value, p.addon_id, p.key)) !=
                    sorted(request.private_settings, key=lambda p: (p.target_kind.value, p.addon_id, p.key))
                    or sorted(declared_resources, key=lambda p: p.resource_id) !=
                    sorted(request.private_resources, key=lambda p: p.resource_id)):
                raise ValueError()
            if request.captures_private and (desired.private_overlay is None or
                    desired.private_overlay.overlay_id != request.private_overlay_id):
                raise ValueError()
            overlay = result.private_overlay
            if overlay is not None:
                overlay = PrivateOverlay.from_dict(overlay.to_dict())
                validate_private_overlay(overlay, request.private_settings,
                    expected_overlay_id=request.private_overlay_id,
                    expected_source_software_fingerprint=frozen.fingerprint(),
                    resource_declarations=request.private_resources)
        except Exception:
            return CreateTerminal(32732)
        try:
            if begin_saving is not None:
                if begin_saving() is not True:
                    return CreateTerminal(32923)    # Cancel accepted at the boundary: nothing has been registered
            elif should_cancel is not None and should_cancel():
                return CreateTerminal(32923)        # last safe point: nothing has been registered yet
        except Exception:
            return CreateTerminal(32732)            # the transition failed: fail closed before any save
        note('saving')
        def register():
            with public.registration_inputs() as inputs:
                return self.library.register(*inputs)
        try:
            if result.private_overlay is None:
                entry = register()
            else:
                with self.private_store_factory().create_commit() as commit:
                    entry = self.library.registered_bundle(bundle)
                    if entry is not None:
                        commit.require_exact(overlay)
                    else:
                        created = commit.ensure_exact(overlay)
                        try:
                            entry = register()
                        except Exception:
                            # register may raise after its registry publication (e.g.
                            # directory fsync or final read). Never remove private data
                            # until authoritative readable state proves no such build.
                            recovered = self.library.registered_bundle(bundle)
                            if recovered is not None:
                                entry = recovered
                            else:
                                if created:
                                    commit.remove_if_exact(overlay.overlay_id, overlay.fingerprint)
                                raise
        except (LibraryConflict, PrivateOverlayConflict):
            return CreateTerminal(32733)
        except Exception:
            return CreateTerminal(32734)
        try:
            self.library.select(entry.entry_id, request.device_profile_id)
        except Exception:
            return CreateTerminal(32735, result.addon_count, result.skin_included, bool(result.private_overlay),
                                  len(getattr(result, 'local_capture_artifacts', ())),
                                  len(getattr(result, 'repository_local_artifacts', ())), excluded_display,
                                  entry_id=entry.entry_id)
        return CreateTerminal(32736, result.addon_count, result.skin_included, bool(result.private_overlay),
                              len(getattr(result, 'local_capture_artifacts', ())),
                              len(getattr(result, 'repository_local_artifacts', ())), excluded_display,
                              entry_id=entry.entry_id)


def _exact_pairs(pairs):
    """The plain (id, version) pairs among ``pairs``, sorted; malformed values and display placeholders are dropped, so
    they can neither be offered nor serve as authorization keys."""
    from resources.lib.frozen import _plain_pair
    try:
        return tuple(sorted({(i, v) for i, v in pairs if _plain_pair(i, v)}))
    except Exception:
        return ()


def _approved_local_pairs(answer, offered):
    """D-033: the exact (addon_id, version) pairs the user approved, or () unless the answer is a
    subset of the pairs that were offered. A bare add-on ID, another version or an unoffered add-on
    rejects the whole answer, so a partial or stale reading never authorises a local package."""
    offered_pairs = set(offered)
    approved = set()
    for item in answer:
        if not (isinstance(item, tuple) and item in offered_pairs):
            return ()
        approved.add(item)
    return tuple(sorted(approved))


_FAILURE_ROW_LIMIT = 50
_AFFECTED_LIMIT = 6


def _failure_report(request, result, presented=()):
    """Per-add-on failure rows ``(id, version, reason, detail, offer, graph, affected)``; never raises.

    ``offer`` keeps three things apart: 'presented' (this operation actually handed the exact id/version pair to the
    consent step, where it can be approved or left out), 'eligible' (its original is proven absent, so Create could
    offer it, but no choice was presented in this operation, e.g. no consent handler or a changed version after the
    first pass) and 'not_eligible' (Create has no exclusion for this kind of problem). ``graph`` is the dependency-graph
    feasibility, worked out only for a presented pair: 'possible', 'dependents' (``affected`` would also be dropped),
    'blocked' (the current skin needs it or nothing would be left) or 'unknown'. Offer history is never inferred from
    the result; it is the caller's per-operation record.
    Every identifier and version is validated here, whatever the producer supplied. Rows are bounded; the true count
    is ``_failure_total``."""
    rows = []
    try:
        def exact(pairs):
            """Raw pairs usable as identity keys: both parts already plain, never a display placeholder."""
            return {(i, v) for i, v in pairs
                    if isinstance(i, str) and isinstance(v, str) and safe_addon_id(i) == i and safe_version(v) == v
                    and i != UNREADABLE_ID and v != UNREADABLE_VERSION}
        eligible = exact(tuple(getattr(result, 'local_capture_candidates', ()))
                         + tuple(getattr(result, 'exclusion_only_candidates', ())))
        shown = exact(presented)
        for entry in tuple(getattr(result, 'artifact_failures', ()))[:_FAILURE_ROW_LIMIT]:
            addon_id, version, reason, detail = normalize_failure(*entry)
            graph, affected = 'n/a', ()
            if addon_id == UNREADABLE_ID or version == UNREADABLE_VERSION:
                offer = 'unknown'                       # identity cannot be established: make no exclusion claim
            else:
                key = (addon_id, version)
                offer = 'presented' if key in shown else 'eligible' if key in eligible else 'not_eligible'
            if offer == 'presented':
                graph = 'unknown'
                try:
                    plan = _exclusion_plan(request, result, (addon_id,))
                    if plan is None:
                        graph = 'blocked'
                    elif plan[2]:
                        graph, affected = 'dependents', tuple(dict.fromkeys(safe_addon_id(d) for d in plan[2]))[:_AFFECTED_LIMIT]
                    else:
                        graph = 'possible'
                except Exception:
                    pass
            rows.append((addon_id, version, reason, detail, offer, graph, affected))
    except Exception:
        return ()
    return tuple(rows)


def _failure_total(result):
    try:
        return len(tuple(getattr(result, 'artifact_failures', ())))
    except Exception:
        return 0


def _exclusion_plan(request, result, excluded_ids):
    """Recalculate the dependency closure after excluding packages (mirrors ``capture_frozen_build``).

    Returns ``(new_request, removed_roots, dependents, left_out_ids)`` or ``None`` when the exclusion would remove the
    current skin or leave nothing to save. ``removed_roots`` are selected add-ons dropped from the build
    (the excluded ones and any whose *required* closure includes an excluded package); ``dependents`` are
    those dropped only because they need an excluded package. Optional dependencies never force a root out,
    but an optional add-on that requires an excluded package is pruned together with the dependencies only it
    needed. Settings and private resources owned by anything no longer in the build are dropped with it.
    Nothing is ever uninstalled from the device: only the saved request changes.
    """
    required, optional = {}, {}
    for entry in getattr(result, 'dependency_parents', ()):
        addon_id, req = entry[0], entry[1]
        required[addon_id] = set(req)
        optional[addon_id] = set(entry[2]) if len(entry) > 2 else set()
    excluded = set(excluded_ids)

    def required_closure(root):
        seen, stack = set(), [root]
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(required.get(current, ()))
        return seen

    roots = tuple(request.root_addon_ids)
    removed = tuple(root for root in roots if required_closure(root) & excluded)
    dependents = tuple(sorted(root for root in removed if root not in excluded))
    if any(root.startswith('skin.') and root == request.expected_active_skin for root in removed):
        return None
    remaining = tuple(root for root in roots if root not in removed)
    if not remaining and not request.include_active_skin:
        return None
    # Which add-ons survive: walk from the remaining roots, skipping excluded packages, then prune optional
    # add-ons that require an excluded or pruned package and drop whatever only they reached.
    optional_only, seen, stack = {}, set(), [(root, False) for root in remaining]
    while stack:
        current, via_optional = stack.pop()
        if current in excluded:
            continue
        optional_only[current] = optional_only.get(current, True) and via_optional
        if current in seen:
            continue
        seen.add(current)
        stack.extend((child, via_optional) for child in required.get(current, ()))
        stack.extend((child, True) for child in optional.get(current, ()))
    pruned, changed = set(), True
    while changed:
        changed = False
        for current in sorted(seen - pruned):
            if required.get(current, set()) & (excluded | pruned) and optional_only.get(current, False):
                pruned.add(current)
                changed = True
    kept, stack = set(), list(remaining)
    while stack:
        current = stack.pop()
        if current in kept or current in pruned or current in excluded:
            continue
        kept.add(current)
        stack.extend(child for child in (required.get(current, set()) | optional.get(current, set()))
                     if child in seen)
    known = set(required) | set(optional)
    gone = (known - kept) | excluded | set(removed)
    settings = tuple(t for t in request.public_capture.settings if t.addon_id not in gone)
    private = tuple(t for t in request.private_settings if t.addon_id not in gone)
    resources = tuple(r for r in request.private_resources if r.owner_addon_id not in gone)
    overlay = request.private_overlay_id if (private or resources) else ''
    return (replace(request, root_addon_ids=remaining,
                    public_capture=PublicCaptureSpecification(settings=settings, files=request.public_capture.files),
                    private_settings=private, private_resources=resources, private_overlay_id=overlay),
            removed, dependents, tuple(sorted(excluded | set(removed) | pruned)))


def runtime_create_workflow():
    """Lazy runtime composition; no host fallback, no ArtifactStore before confirmation."""
    import json
    import os
    import xbmc
    import xbmcvfs
    from resources.lib.inspector import KodiStateInspector
    from resources.lib.frozen import KodiInventoryBackend
    from resources.lib.build_library import default_build_library
    from resources.lib.artifacts import ArtifactStore
    from resources.lib.config import KodiRuntimeConfigurationBackend
    from resources.lib.create_capture import CreateBuildCaptureEngine
    from resources.lib.private_overlay import PrivateOverlayStore
    from resources.lib.private_resource import StructuredPrivateResourceManager
    from resources.lib.redlight_resource import RedLightSettingsAdapter
    def rpc(method, params):
        response = json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})))
        if 'error' in response:
            raise CreateValidationError()
        return response['result']
    def profile():
        import os
        path = xbmcvfs.translatePath('special://profile/')
        if not isinstance(path, str) or not os.path.isabs(path):
            raise CreateValidationError()
        return Path(path)
    # Trusted bundled root for application add-ons. Fail closed rather than trust anything else.
    application_addons = xbmcvfs.translatePath('special://xbmc/addons')
    if not isinstance(application_addons, str) or not os.path.isabs(application_addons):
        raise CreateValidationError()
    from resources.lib.source_discovery import read_file_sources, read_installed_origins
    inventory = KodiInventoryBackend(rpc, addons_dir=Path(xbmcvfs.translatePath('special://home/addons')),
        package_cache_dir=Path(xbmcvfs.translatePath('special://home/addons/packages')),
        application_addons_dir=Path(application_addons),
        installed_origins=lambda: read_installed_origins(xbmcvfs.translatePath('special://profile/Database/Addons33.db')),
        file_sources=lambda: read_file_sources(xbmcvfs.translatePath('special://profile/sources.xml')))
    inspector = KodiStateInspector()
    def engine():
        resources = StructuredPrivateResourceManager()
        resources.register(RedLightSettingsAdapter(profile()))
        artifact_root = profile() / 'addon_data' / 'script.build.manager' / 'frozen-artifacts'
        observe_create_roots(artifact_root, library)
        return CreateBuildCaptureEngine(inventory=inventory,
            artifact_store=ArtifactStore(artifact_root),
            configuration=KodiRuntimeConfigurationBackend(), inspect_state=inspector.inspect, private_resources=resources)
    library = default_build_library()
    return CreateBuildWorkflow(inventory=inventory, inspect_state=inspector.inspect,
        library=library, engine_factory=engine, private_store_factory=lambda: PrivateOverlayStore(profile()))
