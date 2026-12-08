"""Thin BM-020C Kodi startup and post-restart resume entrypoint."""


_RESTART_PROMPT = []     # one entry when this startup's continuation established a new restart boundary


def _settle_presentation(presentation, frozen_result) -> None:
    """Record the terminal continuation outcome for later acknowledgement; never raises.

    Recording is presentation state only. It runs after the frozen owner has already
    finalized, and it can neither retry nor change that outcome.
    """
    if presentation is None:
        return
    try:
        from resources.lib.completion_presentation import further_restart_required, outcome_for_result
        store, baseline = presentation
        store.settle(outcome_for_result(frozen_result))
        if further_restart_required(baseline, frozen_result):
            _RESTART_PROMPT.append(True)
    except Exception:
        pass


def _present_pending_result() -> None:
    """Show a pending result in a persistent OK dialog once Kodi's GUI can take it.

    Abort-aware and bounded; shutdown before acknowledgement leaves the record pending.
    """
    try:
        import time
        import xbmc
        import xbmcaddon
        import xbmcgui
        from resources.lib.completion_presentation import (
            PresentationStore, _PRESENTING_PROPERTY, present_pending_result)
        store = PresentationStore()
        startup_ids = frozenset(e.record_id for e in store.pending())
        if not startup_ids and not _RESTART_PROMPT:
            return
        monitor = xbmc.Monitor()
        addon = xbmcaddon.Addon("script.build.manager")
        window = xbmcgui.Window(10000)
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            if monitor.abortRequested():
                return
            if (xbmcgui.getCurrentWindowId() == 10000
                    and not xbmc.getCondVisibility("System.HasModalDialog")):
                break
            if monitor.waitForAbort(1.0):
                return
        else:
            return
        status = present_pending_result(
            store, text=addon.getLocalizedString,
            ok_dialog=xbmcgui.Dialog().ok,
            abort_requested=monitor.abortRequested, only=startup_ids,
            get_flag=lambda: window.getProperty(_PRESENTING_PROPERTY),
            set_flag=lambda value: window.setProperty(_PRESENTING_PROPERTY, value))
        if _RESTART_PROMPT and status in ("none", "acknowledged", "unacknowledged") and not monitor.abortRequested():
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
                    and status.code == "APPLIED_PUBLICATION_PENDING"):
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
