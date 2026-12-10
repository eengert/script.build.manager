"""Best-effort fixed workflow phases; never retain payloads or exception text."""
import re

PHASES = frozenset({
    'create.capture.incomplete',
    'create.capture.dependency_cycle',
    'create.capture.builtin_closure_unavailable',
    'create.capture.metadata_unavailable',
    'create.capture.metadata_invalid',
    'create.capture.application_root_refused',
    'create.capture.builtin_requirement_incompatible',
    'create.capture.platform_requirement_unsatisfied',
    'create.capture.capture_errors',
    'create.capture.incomplete_artifact',
    'create.capture.incomplete_provenance',
    'create.capture.invalid_package',
    'create.capture.unsupported',
    'create.capture.missing',
    'create.capture.addon_failure',
    'create.evidence.staging_confined_before',
    'create.evidence.staging_confined_cold_before',
    'create.evidence.staging_confined_first_candidate_before',
    'create.evidence.staging_cleaned',
    'create.evidence.staging_unverified',
    'create.evidence.roots_confined',
    'create.evidence.roots_unverified',
    'create.evidence.acquisition_store_only',
    'create.evidence.acquisition_unverified',
    'startup.evidence.restart_root_confined',
    'startup.evidence.restart_root_unverified',
    'startup.evidence.guard_frozen_owner_absent',
    'startup.evidence.publication_roots_confined',
    'startup.evidence.publication_roots_unverified',
    'startup.evidence.journal_present',
    'startup.evidence.acknowledged_publication_no_owner_completed',
    'startup.evidence.journal_and_frozen_owner_absent',
    'startup.evidence.frozen_owner_absent_at_return',
    'status.provider', 'status.presentation', 'status.view_model',
    'status.view_model.overall_detail', 'status.view_model.build_rows',
    'status.view_model.addons_row', 'status.view_model.skin_row',
    'status.view_model.settings_row', 'status.view_model.private_row',
    'status.view_model.overall_timestamp', 'status.view_model.timestamp',
    'install.workflow', 'install.operation_gate', 'install.library',
    'install.build_selection', 'install.profile_selection', 'install.target',
    'install.preview', 'install.plan_conversion', 'install.resolution_required',
    'install.plan_conversion.repository_current', 'install.plan_conversion.entry',
    'install.plan_conversion.sections', 'install.plan_conversion.decisions',
    'install.plan_conversion.timestamp', 'install.plan_conversion.confirmation_summary',
    'install.plan_conversion.model',
    'install.decision', 'install.preparation', 'install.confirmation',
    'install.validation', 'install.execution_target', 'install.execution_wrapper',
    'install.coordinator_factory', 'install.coordinator_invoke',
    'install.coordinator_result', 'install.result_presentation',
})


def emit(phase, exception=None, log=None):
    try:
        if phase not in PHASES:
            return
        message = '[script.build.manager] diagnostic phase=' + phase
        if exception is not None:
            name = type(exception).__name__
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', name):
                name = 'Exception'
            message += ' exception=' + name
        if log is None:
            import xbmc
            xbmc.log(message, xbmc.LOGINFO)
        else:
            log(message)
    except Exception:
        # Diagnostics must never affect the observed operation or its fallback.
        pass


def call(phase, operation, *, log=None):
    emit(phase, log=log)
    try:
        return operation()
    except Exception as exc:
        emit(phase, exc, log=log)
        raise


_ADDON_ID = re.compile(r'[A-Za-z0-9_.\-]{1,128}')
_VERSION = re.compile(r'[A-Za-z0-9.+~_\-]{0,64}')
_DETAIL = re.compile(r"[A-Za-z0-9 .,;:'()_+-]{1,120}")
_REASONS = frozenset({
    'ORIGINAL_UNAVAILABLE', 'NOT_IN_OFFICIAL_INDEX', 'CONTENT_MISMATCH', 'INVALID_ARCHIVE', 'NETWORK',
    'SOURCE_REFUSED', 'LOCAL_CAPTURE_REFUSED', 'LOCAL_COPY_NOT_APPROVED', 'PLATFORM_RESTRICTED',
    'NOT_INSTALLED', 'METADATA_INVALID', 'UNKNOWN'})


def emit_addon_failure(addon_id, version, reason, detail='', log=None):
    """One Kodi log line per failed add-on: validated id and version, a fixed reason and a plain-sentence detail.

    Anything that does not match is dropped (the field, or the whole line for an invalid id); no URL, path, setting
    value or exception text can pass these patterns."""
    try:
        if not (isinstance(addon_id, str) and _ADDON_ID.fullmatch(addon_id)):
            return
        if not (isinstance(version, str) and _VERSION.fullmatch(version)):
            version = 'invalid'
        if reason not in _REASONS:
            reason = 'UNKNOWN'
        message = ('[script.build.manager] diagnostic phase=create.capture.addon_failure addon=' + addon_id
                   + ' version=' + (version or 'none') + ' reason=' + reason)
        if (isinstance(detail, str) and _DETAIL.fullmatch(detail) and '@' not in detail):
            message += ' detail="' + detail + '"'
        if log is None:
            import xbmc
            xbmc.log(message, xbmc.LOGINFO)
        else:
            log(message)
    except Exception:
        pass
