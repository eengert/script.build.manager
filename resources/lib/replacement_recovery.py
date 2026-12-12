"""D-054: finishing a replacement that did not complete, from Build Status, without editing files.

A replacement that fails, or whose process dies, leaves the frozen transaction in Needs Attention with the
updater policy still quarantined. Until now only an internal ``abandon`` could finish that. This module is the
product's guarded way to do it: it reads *whether* a recovery is on offer (read-only), and, on the user's confirmed
request, asks the coordinator to recover exactly the transaction the user was shown. Every restriction on
abandoning stays with the coordinator: skin approval, publication ownership and an unreleased activation hold are
never overridden here, and the updater-policy restoration is never waived.

Nothing in this module touches Kodi, files or the transaction directly.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Optional

from resources.lib.ui.recovery_view import RecoveryOutcome

if TYPE_CHECKING:               # the heavy installer is imported only when a coordinator is actually built
    from resources.lib.frozen_install import ReplacementRecoveryOffer


_CODE_OUTCOME = {
    "UPDATE_POLICY_RESTORE_FAILED": RecoveryOutcome.POLICY_NOT_RESTORED,
    "REPLACEMENT_ROLLBACK_INCOMPLETE": RecoveryOutcome.INCOMPLETE,
    "REPLACEMENT_HELD_RETRY_FAILED": RecoveryOutcome.FAILED,
    "REPLACEMENT_ACTIVATION_DEFERRED": RecoveryOutcome.DEFERRED,
    "REPLACEMENT_HELD_RESTORED": RecoveryOutcome.HELD_RESTORED,
    "REPLACEMENT_RECOVERY_NOT_AVAILABLE": RecoveryOutcome.NOT_AVAILABLE,
}


class ReplacementRecovery:
    """Offer and perform the recovery. ``coordinator_factory`` builds a ``FrozenInstallCoordinator`` on demand."""

    def __init__(self, coordinator_factory: Callable[[], object],
                 offer_reader: Optional[Callable[[], Optional["ReplacementRecoveryOffer"]]] = None):
        self._factory = coordinator_factory
        self._offer_reader = offer_reader

    def offer(self) -> Optional["ReplacementRecoveryOffer"]:
        """The recovery on offer right now, or ``None``. Never raises: an unreadable state is simply not offered.

        ``offer_reader`` (the runtime wiring) reads the durable state without a lock and without creating anything;
        without one the coordinator's own read is used."""
        try:
            if self._offer_reader is not None:
                return self._offer_reader()
            return self._factory().replacement_recovery_offer()
        except Exception:
            return None

    def recover(self, offer: "ReplacementRecoveryOffer") -> RecoveryOutcome:
        """Recover the transaction ``offer`` came from. The coordinator refuses if it is no longer that one."""
        try:
            result = self._factory().recover_failed_replacement(offer)
        except Exception:
            return RecoveryOutcome.FAILED
        if getattr(result, "outcome", "") == "complete":
            return RecoveryOutcome.RESTORED
        if getattr(result, "outcome", "") == "awaiting_restart":
            return RecoveryOutcome.RESTART_REQUIRED
        return _CODE_OUTCOME.get(getattr(result, "code", ""), RecoveryOutcome.FAILED)


def runtime_replacement_recovery() -> ReplacementRecovery:
    """The recovery bound to this Kodi installation. Owners are built only when an offer or a recovery needs them."""
    def offer_reader():
        from resources.lib.frozen_install import read_replacement_recovery_offer
        return read_replacement_recovery_offer()

    def coordinator():
        from resources.lib.artifacts import ArtifactStore
        from resources.lib.frozen_install import (
            FrozenInstallCoordinator, FrozenInstallStore, KodiRuntimeFrozenArtifactBackend,
            _default_policy_backend, default_frozen_install_root)
        from resources.lib.restart_coordinator import RestartCoordinator
        return FrozenInstallCoordinator(
            store=FrozenInstallStore(),
            artifact_store=ArtifactStore(default_frozen_install_root() / "frozen-artifacts"),
            policy_backend=_default_policy_backend(), installer=KodiRuntimeFrozenArtifactBackend(),
            configuration_runner=RestartCoordinator().reconcile)
    return ReplacementRecovery(coordinator, offer_reader)
