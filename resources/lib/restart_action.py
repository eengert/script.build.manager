"""One small, reviewed Kodi restart/exit action bound to an exact durable restart boundary.

Kodi documents ``RestartApp`` as implemented only under Windows and Linux, and
``xbmc.restart()`` as a whole-device reboot (never used here). Capability is decided from
platform conditions, never guessed, and falls back to manual instructions whenever it
cannot be established:

* Windows (not UWP) and Linux (not Android, and not a BSD: Kodi's Linux condition also
  covers FreeBSD, so the OS version label must be readable and non-BSD):
  ``RestartApp``.
* macOS: the application cannot restart itself; ``Quit`` exits gracefully and the user
  reopens Kodi. Offered only as "Exit Kodi", never "Restart".
* Anything else, or an unreadable platform: manual instructions only.

Authority. The choice the operator sees is bound to a :class:`RestartBoundary` captured
from the durable records (frozen BM-022 and legacy BM-020B): transaction identity,
originating session, phase, restart generation, lifecycle stage and hold state, validated by
the existing authorities (the plan-derived activation-hold requirement, and the status
authority's RESTART_REQUIRED classification, which already folds in the current session and
any competing operation). At confirmation the boundary is captured again OUTSIDE any lock
and must equal the presented one; then the transaction locks are taken non-blocking, the
records are re-read under them, compared once more, and only then is the single allowlisted
builtin dispatched. Anything stale, absent, inconsistent or busy dispatches nothing.
"""
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

RESTART_APP = "restart_app"
EXIT_KODI = "exit_kodi"
MANUAL = "manual"

# The only two builtins this module can ever request.
_BUILTINS = {RESTART_APP: "RestartApp", EXIT_KODI: "Quit"}

REQUESTED = "REQUESTED"
NOT_PENDING = "RESTART_NOT_PENDING"
STALE = "RESTART_STALE"
BUSY = "RESTART_BUSY"
FAILED = "ACTION_FAILED"
UNSUPPORTED = "UNSUPPORTED"


@dataclass(frozen=True)
class RestartActionResult:
    requested: bool
    code: str


@dataclass(frozen=True)
class FrozenBoundary:
    transaction_id: str
    session_id: str
    phase: str
    lifecycle_stage: str
    restart_generation: int
    hold_ids: Tuple[str, ...]
    hold_released: bool
    updated_at: str


@dataclass(frozen=True)
class LegacyBoundary:
    transaction_id: str
    session_id: str
    phase: str
    restart_generation: int
    updated_at: str


@dataclass(frozen=True)
class RestartBoundary:
    frozen: Optional[FrozenBoundary]
    legacy: Optional[LegacyBoundary]


def detect_capability(visible: Optional[Callable[[str], bool]] = None,
                      info_label: Optional[Callable[[str], str]] = None) -> str:
    try:
        if visible is None or info_label is None:
            import xbmc
            visible = visible or xbmc.getCondVisibility
            info_label = info_label or xbmc.getInfoLabel
        if visible("System.Platform.Android"):
            return MANUAL
        if visible("System.Platform.Windows"):
            return MANUAL if visible("System.Platform.UWP") else RESTART_APP
        if visible("System.Platform.Linux"):
            # Kodi's Linux condition also covers FreeBSD; require a readable, non-BSD OS label.
            label = (info_label("System.OSVersionInfo") or "").strip().lower()
            if not label or "bsd" in label or "dragonfly" in label:
                return MANUAL
            return RESTART_APP
        if visible("System.Platform.OSX"):
            return EXIT_KODI
    except Exception:
        pass
    return MANUAL


def _frozen_boundary(transaction) -> FrozenBoundary:
    return FrozenBoundary(
        transaction.transaction_id, transaction.originating_kodi_session_id,
        transaction.phase.value, transaction.lifecycle_stage.value,
        transaction.lifecycle_restart_count, tuple(transaction.activation_hold_ids),
        bool(transaction.activation_hold_released), transaction.updated_at)


def _legacy_boundary(transaction) -> LegacyBoundary:
    return LegacyBoundary(
        transaction.transaction_id, transaction.originating_kodi_session_id,
        transaction.phase.value, transaction.restart_attempt_count, transaction.updated_at)


def _legacy_store(frozen_root):
    """The BM-020B transaction store beside the frozen one (same add-on data directory)."""
    from pathlib import Path
    from resources.lib.transaction import ADDON_ID, TransactionStore
    root = Path(frozen_root)
    if root.name != ADDON_ID or root.parent.name != "addon_data":
        return None             # not a profile layout: no legacy authority to consult
    return TransactionStore(str(root.parent.parent))


def _default_hold_verifier(transaction) -> bool:
    """The coordinator's own read-only, plan-derived activation-hold requirement."""
    from resources.lib.artifacts import ArtifactStore
    from resources.lib.frozen_install import (
        FrozenInstallCoordinator, FrozenInstallStore, KodiRuntimeFrozenArtifactBackend,
        _default_policy_backend, default_frozen_install_root)
    root = default_frozen_install_root()
    return FrozenInstallCoordinator(
        store=FrozenInstallStore(create=False), artifact_store=ArtifactStore(root / "frozen-artifacts"),
        policy_backend=_default_policy_backend(), installer=KodiRuntimeFrozenArtifactBackend(),
    ).restart_hold_requirement_satisfied(transaction)


def _default_operation_status():
    """The status authority used by the Install gate (folds in session and competing operations)."""
    from resources.lib.plan import default_plan_owners
    from resources.lib.status import BuildStatusService
    return BuildStatusService(default_plan_owners().status).inspect_operation([])


def _is_busy(exc) -> bool:
    return getattr(exc, "code", "") == "TRANSACTION_LOCK_BUSY" or "busy" in str(exc).lower()


class RestartAuthority:
    """Captures and re-proves the durable restart boundary; dispatches nothing itself."""

    def __init__(self, *, frozen_store=None, legacy_store=None,
                 hold_verifier: Optional[Callable[[object], bool]] = None,
                 operation_status: Optional[Callable[[], object]] = None):
        self._frozen_store = frozen_store
        self._legacy_store = legacy_store
        self._explicit = frozen_store is not None or legacy_store is not None
        self._hold_verifier = hold_verifier
        self._operation_status = operation_status
        self._busy = False

    def _stores(self):
        if self._explicit:
            return self._frozen_store, self._legacy_store
        from resources.lib.frozen_install import FrozenInstallStore, default_frozen_install_root
        return FrozenInstallStore(create=False), _legacy_store(default_frozen_install_root())

    def capture(self) -> Optional[RestartBoundary]:
        """The current valid boundary, or None. Takes only short, separate reads."""
        self._busy = False
        try:
            from resources.lib.frozen_install import FrozenInstallPhase
            from resources.lib.status_model import OperationKind
            from resources.lib.transaction import TransactionPhase
            frozen_store, legacy_store = self._stores()
            frozen = frozen_store.inspect() if frozen_store is not None else None
            legacy = legacy_store.read_snapshot() if legacy_store is not None else None
            if frozen is None and legacy is None:
                return None
            if frozen is not None:
                if frozen.phase is not FrozenInstallPhase.AWAITING_RESTART:
                    return None
                verifier = self._hold_verifier or _default_hold_verifier
                if verifier(frozen) is not True:
                    return None          # required hold absent, released, empty or mismatched
            if legacy is not None and legacy.phase is not TransactionPhase.AWAITING_RESTART:
                return None
            status = (self._operation_status or _default_operation_status)()
            if getattr(status, "kind", None) is not OperationKind.RESTART_REQUIRED:
                return None              # session not the originating one, or a competing operation
            return RestartBoundary(_frozen_boundary(frozen) if frozen is not None else None,
                                   _legacy_boundary(legacy) if legacy is not None else None)
        except Exception as exc:
            self._busy = _is_busy(exc)       # an operation owns a transaction lock right now
            return None

    def dispatch(self, capability: str, boundary: Optional[RestartBoundary],
                 execute: Callable[[str], None]) -> RestartActionResult:
        """Re-prove ``boundary``, lock it, and request the one allowlisted builtin."""
        if capability not in _BUILTINS:
            return RestartActionResult(False, UNSUPPORTED)
        if boundary is None:
            return RestartActionResult(False, NOT_PENDING)
        current = self.capture()
        if current is None:
            return RestartActionResult(False, BUSY if self._busy else NOT_PENDING)
        if current != boundary:
            return RestartActionResult(False, STALE)
        try:
            from contextlib import ExitStack
            frozen_store, legacy_store = self._stores()
            with ExitStack() as stack:
                # Non-blocking locks: a busy owner is a competing operation, never waited on.
                if frozen_store is not None:
                    stack.enter_context(frozen_store.locked())
                if legacy_store is not None:
                    stack.enter_context(legacy_store.locked())
                frozen = frozen_store._read_unlocked() if frozen_store is not None else None
                legacy = legacy_store._read_unlocked() if legacy_store is not None else None
                held = RestartBoundary(_frozen_boundary(frozen) if frozen is not None else None,
                                       _legacy_boundary(legacy) if legacy is not None else None)
                if held != boundary:
                    return RestartActionResult(False, STALE)
                try:
                    execute(_BUILTINS[capability])
                except Exception:
                    return RestartActionResult(False, FAILED)
        except Exception as exc:
            return RestartActionResult(False, BUSY if _is_busy(exc) else FAILED)
        return RestartActionResult(True, REQUESTED)


def request_restart_action(capability: str, boundary: Optional[RestartBoundary] = None, *,
                           authority: Optional[RestartAuthority] = None,
                           execute: Optional[Callable[[str], None]] = None) -> RestartActionResult:
    """Request the capability's action once for ``boundary``; never raises, never reboots."""
    try:
        if execute is None:
            import xbmc
            execute = xbmc.executebuiltin
        return (authority or RestartAuthority()).dispatch(capability, boundary, execute)
    except Exception:
        return RestartActionResult(False, FAILED)


class RestartService:
    """The calls the presentation layer needs, injected so it imports no engine module."""

    def __init__(self, authority: Optional[RestartAuthority] = None):
        self._authority = authority

    def capability(self) -> str:
        return detect_capability()

    def capture(self) -> Optional[RestartBoundary]:
        return (self._authority or RestartAuthority()).capture()

    def request(self, capability: str, boundary: Optional[RestartBoundary]) -> str:
        return request_restart_action(capability, boundary, authority=self._authority).code
