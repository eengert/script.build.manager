"""One small, reviewed Kodi restart/exit action for a durably pending restart.

Kodi documents ``RestartApp`` as implemented only under Windows and Linux, and
``xbmc.restart()`` as a whole-device reboot (never used here). Capability is
therefore decided from platform conditions, never guessed:

* Windows, Linux (not Android): ``RestartApp`` restarts the same application.
* macOS: the application cannot restart itself; ``Quit`` exits gracefully and
  the user reopens Kodi. This is offered only as "Exit Kodi", never "Restart".
* Anything else, or an unreadable platform: manual instructions only.

No shell, process signal, external launcher or device reboot is ever used, and
the action runs only after the pending-restart transaction is durably present.
"""
from dataclasses import dataclass
from typing import Callable, Optional

RESTART_APP = "restart_app"
EXIT_KODI = "exit_kodi"
MANUAL = "manual"

# The only two builtins this module can ever request.
_BUILTINS = {RESTART_APP: "RestartApp", EXIT_KODI: "Quit"}


@dataclass(frozen=True)
class RestartActionResult:
    requested: bool
    code: str


def detect_capability(visible: Optional[Callable[[str], bool]] = None) -> str:
    try:
        if visible is None:
            import xbmc
            visible = xbmc.getCondVisibility
        if visible("System.Platform.Android"):
            return MANUAL
        if visible("System.Platform.Windows") or visible("System.Platform.Linux"):
            return RESTART_APP
        if visible("System.Platform.OSX"):
            return EXIT_KODI
    except Exception:
        pass
    return MANUAL


def _legacy_store(frozen_root):
    """The BM-020B transaction store beside the frozen one (same add-on data directory)."""
    from pathlib import Path
    from resources.lib.transaction import ADDON_ID, TransactionStore
    root = Path(frozen_root)
    if root.name != ADDON_ID or root.parent.name != "addon_data":
        return None             # not a profile layout: no legacy authority to consult
    return TransactionStore(str(root.parent.parent))


def restart_durably_pending(store=None, legacy_store=None) -> bool:
    """True only when every durable restart authority is consistent with a pending restart.

    Both owners are consulted: the frozen BM-022 transaction (which additionally requires
    its Red Light-style activation hold to still be in place, but only when it has one) and
    the legacy BM-020B restart transaction. At least one must be awaiting restart, and any
    transaction that exists must be awaiting restart; one in any other phase is an
    incompatible or uncertain operation. An unreadable record is never treated as pending.
    """
    try:
        from resources.lib.frozen_install import (
            FrozenInstallPhase, FrozenInstallStore, default_frozen_install_root)
        from resources.lib.transaction import TransactionPhase
        if store is None:
            store = FrozenInstallStore(create=False)
            if legacy_store is None:
                legacy_store = _legacy_store(default_frozen_install_root())
        frozen = store.inspect()
        legacy = legacy_store.read_snapshot() if legacy_store is not None else None
        if frozen is None and legacy is None:
            return False
        if frozen is not None:
            if frozen.phase is not FrozenInstallPhase.AWAITING_RESTART:
                return False
            if frozen.activation_hold_ids and frozen.activation_hold_released:
                return False
        if legacy is not None and legacy.phase is not TransactionPhase.AWAITING_RESTART:
            return False
        return True
    except Exception:
        return False


def request_restart_action(capability: str, *, pending: Optional[Callable[[], bool]] = None,
                           execute: Optional[Callable[[str], None]] = None) -> RestartActionResult:
    """Request the capability's action once; never raises, never reboots the device."""
    if capability not in _BUILTINS:
        return RestartActionResult(False, "UNSUPPORTED")
    try:
        if not (pending or restart_durably_pending)():
            return RestartActionResult(False, "RESTART_NOT_PENDING")
    except Exception:
        return RestartActionResult(False, "RESTART_NOT_PENDING")
    try:
        if execute is None:
            import xbmc
            execute = xbmc.executebuiltin
        execute(_BUILTINS[capability])
    except Exception:
        return RestartActionResult(False, "ACTION_FAILED")
    return RestartActionResult(True, "REQUESTED")


class RestartService:
    """The two calls the presentation layer needs, injected so it imports no engine module."""

    def capability(self) -> str:
        return detect_capability()

    def request(self, capability: str) -> bool:
        return request_restart_action(capability).requested
