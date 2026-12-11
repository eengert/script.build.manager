"""Open Build Manager's native Kodi menu and compose confirmed workflows lazily."""

def status_provider(xbmc):
    """Read-only Build Status check; imported lazily so a failure stays on the page."""
    def provide():
        from resources.lib.status import check_build_status
        return check_build_status(
            log=lambda message: xbmc.log("[script.build.manager] " + message, xbmc.LOGINFO))
    return provide


def background_busy(xbmcgui, heading):
    """Track one successfully created modeless handle and close it explicitly.

    Unexpected native allocation/close failures may leave cleanup uncertain;
    clearing this callback's state is not proof of native cleanup. Never rely
    on the native destructor (which can close the shared progress window).
    """
    progress = None
    title = [heading]

    def busy(active):
        nonlocal progress
        if active:
            if progress is None:
                created = xbmcgui.DialogProgressBG()
                try:
                    created.create(title[0])
                except Exception:
                    # close() refuses a null handle if create failed early.
                    # Preserve the primary failure; do not retain this object.
                    try:
                        created.close()
                    except Exception:
                        pass
                    raise
                progress = created
        elif progress is not None:
            try:
                progress.close()
            finally:
                progress = None
                title[0] = heading

    def set_title(text):
        """Name the operation for the next progress handle; reset to the default on close."""
        title[0] = text if isinstance(text, str) and text else heading
    busy.set_title = set_title
    return busy


def main():
    import xbmc
    import xbmcaddon
    import xbmcgui
    addon = xbmcaddon.Addon("script.build.manager")
    try:
        from resources.lib.ui.native_dialogs import NativeDialogs
        from resources.lib.create_workflow import runtime_create_workflow
        def install_provider():
            from resources.lib.install_workflow import runtime_install_workflow
            return runtime_install_workflow()
        def repair_provider():
            from resources.lib.update_repair_workflow import runtime_update_repair_workflow
            return runtime_update_repair_workflow()
        from resources.lib.restart_action import RestartService
        from resources.lib.completion_presentation import ResultRecorder
        from resources.lib.ui.progress import ModalProgress
        progress = ModalProgress(xbmcgui, addon.getLocalizedString)
        def transfer_provider():
            from resources.lib.build_transfer import runtime_transfer_service
            return runtime_transfer_service(addon)
        def recovery_provider():
            from resources.lib.replacement_recovery import runtime_replacement_recovery
            return runtime_replacement_recovery()
        NativeDialogs(addon, xbmcgui.Dialog(), xbmc.sleep, status_provider(xbmc),
                      create_provider=runtime_create_workflow, progress=progress, install_provider=install_provider,
                      repair_provider=repair_provider, restart_service=RestartService(), transfer_provider=transfer_provider,
                      result_recorder=ResultRecorder(), recovery_provider=recovery_provider).run()
    except Exception:
        # Never expose runtime exceptions or private settings in fallback text.
        xbmcgui.Dialog().ok(addon.getLocalizedString(32126),
                            addon.getLocalizedString(32127))

if __name__ == '__main__':
    main()
