"""Thin BM-020C Kodi startup and post-restart resume entrypoint."""


_RESTART_PROMPT = []     # one entry when this startup's continuation established a new restart boundary
_UNSAVED = []            # outcomes the presentation store could not record; shown inline, once


def _settle_presentation(presentation, frozen_result) -> None:
    """Record the terminal continuation outcome for later acknowledgement; never raises.

    Recording is presentation state only. It runs after the frozen owner has already
    finalized, and it can neither retry nor change that outcome. If it cannot be recorded
    (capacity, contention or storage), the outcome is shown inline instead of being lost.
    """
    if presentation is None:
        return
    try:
        from resources.lib.completion_presentation import further_restart_required, outcome_for_result
        outcome = outcome_for_result(frozen_result)
        try:
            if not presentation.recorded:
                raise RuntimeError("continuation marker was not recorded")
            presentation.store.settle(outcome)
        except Exception:
            if outcome is not None:
                _UNSAVED.append(outcome)
        if further_restart_required(presentation.baseline, frozen_result):
            _RESTART_PROMPT.append(True)
    except Exception:
        pass


def _recover_deferred_reservations() -> None:
    """After backend startup recovery: resolve reservations that waited on it (never raises)."""
    try:
        from resources.lib.completion_presentation import recover_deferred_reservations
        recover_deferred_reservations()
    except Exception:
        pass


def _gui_ready(xbmc, xbmcgui) -> bool:
    """Home window active and no modal dialog (Kodi 21: HasActiveModalDialog / HasVisibleModalDialog)."""
    return (xbmcgui.getCurrentWindowId() == 10000
            and not xbmc.getCondVisibility("System.HasActiveModalDialog")
            and not xbmc.getCondVisibility("System.HasVisibleModalDialog"))


def _present_pending_result() -> None:
    """Show pending results in persistent OK dialogs once Kodi's GUI can take them.

    Abort-aware and bounded; shutdown before acknowledgement leaves the record pending.
    Ownership is the store's cross-context claim, never a window property.
    """
    try:
        import time
        import xbmc
        import xbmcaddon
        import xbmcgui
        from resources.lib.completion_presentation import (
            OUTCOME_TEXT, UNSAVED_NOTICE_ID, PresentationStore, present_pending_result)
        store = PresentationStore()
        startup_ids = frozenset(e.record_id for e in store.pending())
        if not startup_ids and not _RESTART_PROMPT and not _UNSAVED:
            return
        monitor = xbmc.Monitor()
        addon = xbmcaddon.Addon("script.build.manager")
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            if monitor.abortRequested():
                return
            if _gui_ready(xbmc, xbmcgui):
                break
            if monitor.waitForAbort(1.0):
                return
        else:
            return
        status = present_pending_result(
            store, text=addon.getLocalizedString,
            ok_dialog=xbmcgui.Dialog().ok,
            abort_requested=monitor.abortRequested, only=startup_ids)
        while _UNSAVED and not monitor.abortRequested():
            heading_id, body_id = OUTCOME_TEXT[_UNSAVED.pop(0)]
            xbmcgui.Dialog().ok(addon.getLocalizedString(heading_id),
                                addon.getLocalizedString(body_id) + "\n\n"
                                + addon.getLocalizedString(UNSAVED_NOTICE_ID))
        if _RESTART_PROMPT and status in ("none", "acknowledged", "unacknowledged") \
                and not monitor.abortRequested():
            # Another legitimate restart is now durably pending: offer the same explicit,
            # operator-driven choice. Nothing restarts automatically and nothing loops.
            del _RESTART_PROMPT[:]
            from resources.lib.restart_action import RestartService
            from resources.lib.ui.native_dialogs import NativeDialogs
            NativeDialogs(addon, xbmcgui.Dialog(), xbmc.sleep,
                          restart_service=RestartService()).restart_required("continue")
    except Exception:
        pass


def main() -> None:
    try:
        import xbmc
    except (ImportError, AttributeError, RuntimeError):
        return
    try:
        from resources.lib.startup import (
            RESUME_FINGERPRINT_PROPERTY,
            RESUME_OUTCOME_PROPERTY,
            RESUME_REQUIREMENT_PROPERTY,
            STARTUP_CLASSIFICATION_PROPERTY,
            run_startup,
        )
        status = run_startup()
        presentation = None
        try:
            from resources.lib.completion_presentation import begin_if_continuing
            presentation = begin_if_continuing()
        except Exception:
            presentation = None
        try:
            from resources.lib.frozen_install import run_frozen_install_startup
            frozen_result = run_frozen_install_startup(bm020_status=status)
            _settle_presentation(presentation, frozen_result)
            if (frozen_result is not None and frozen_result.succeeded
                    and status.code in ("APPLIED_PUBLICATION_PENDING", "REPLACEMENT_FINALIZATION_PENDING")):
                from dataclasses import replace
                from resources.lib.startup import StartupClassification
                status = replace(status, classification=StartupClassification.NO_TRANSACTION,
                                 transaction=None, code="", message="")
            if frozen_result is not None and not frozen_result.succeeded:
                xbmc.log(
                    f"Build Manager BM-022 startup: {frozen_result.outcome}",
                    xbmc.LOGERROR,
                )
        except Exception:
            xbmc.log(
                "[script.build.manager] BM-022 startup/resume unavailable",
                xbmc.LOGERROR,
            )
        # Backend startup recovery (including publication recovery) is done: resolve the
        # reservations that waited on it so their outcome is presentable in THIS startup.
        _recover_deferred_reservations()
    except Exception:  # Kodi must retain a bounded, fail-closed service.
        xbmc.log("[script.build.manager] BM-020C startup/resume unavailable", xbmc.LOGERROR)
        return
    try:
        import xbmcgui
        xbmcgui.Window(10000).setProperty(
            STARTUP_CLASSIFICATION_PROPERTY,
            status.classification.value,
        )
        resume_result = status.resume_result
        xbmcgui.Window(10000).setProperty(
            RESUME_OUTCOME_PROPERTY,
            resume_result.outcome.value if resume_result is not None else "",
        )
        reconcile_result = (
            resume_result.reconcile_result if resume_result is not None else None
        )
        xbmcgui.Window(10000).setProperty(
            RESUME_FINGERPRINT_PROPERTY,
            (
                reconcile_result.desired_fingerprint
                if reconcile_result is not None
                and reconcile_result.desired_fingerprint is not None
                else ""
            ),
        )
        xbmcgui.Window(10000).setProperty(
            RESUME_REQUIREMENT_PROPERTY,
            (
                reconcile_result.restart_report.requirement.value
                if reconcile_result is not None else ""
            ),
        )
        level = xbmc.LOGINFO
        xbmc.log(
            f"Build Manager BM-020C startup: {status.classification.value}",
            level,
        )
    except (ImportError, AttributeError, RuntimeError):
        # Logging is diagnostic only; startup classification has already run.
        pass
    _present_pending_result()


# Kodi loads service libraries as modules rather than relying on the normal
# Python script ``__main__`` convention.  Keep this one call as the complete
# service entrypoint; all behavior remains in resources.lib.startup.
main()
