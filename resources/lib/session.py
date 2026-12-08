"""Kodi-process session identity for BM-020B."""

from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Callable, Optional


SESSION_PROPERTY = "script.build.manager.kodi_session_id"
GLOBAL_WINDOW_ID = 10000
SESSION_LOCK_FILENAME = "kodi_session.lock"
_LOCK_ATTEMPTS = 200
_LOCK_PAUSE = 0.01
# Serializes callers that inject their own window (offline seams) within one process only.
_SEAM_LOCK = threading.Lock()


class SessionIdentityError(RuntimeError):
    """Kodi could not provide a process-scoped session property."""


def _default_lock_path() -> Optional[str]:
    try:
        import xbmcvfs
        from resources.lib.transaction import ADDON_ID
        root = xbmcvfs.translatePath("special://profile/addon_data/" + ADDON_ID)
        return os.path.join(root, SESSION_LOCK_FILENAME) if isinstance(root, str) and root else None
    except Exception:
        return None


@contextmanager
def _initialization_lock(lock_path: Optional[str], injected_window: bool):
    """Serialize session initialization across independent Kodi interpreter contexts.

    Kodi runs each script in its own interpreter, so a Python lock cannot exclude another
    context; an OS ``flock`` on a profile file can (it is per open file, and the OS releases
    it if the holder dies). The lock is a LEAF: it is held only while one window property is
    read and written, and nothing inside it takes any other lock, so it cannot take part in a
    deadlock with the transaction, presentation or library locks. If it cannot be obtained
    within a short bound, initialization FAILS with ``SessionIdentityError``: no caller ever
    invents an identity of its own.
    """
    if lock_path is None:
        if not injected_window:
            raise SessionIdentityError("session initialization lock is unavailable")
        with _SEAM_LOCK:
            yield
        return
    from resources.lib.transaction import TransactionLock, TransactionLockBusy
    lock = TransactionLock(lock_path)
    for attempt in range(_LOCK_ATTEMPTS):
        try:
            lock.acquire()
            break
        except TransactionLockBusy:
            if attempt == _LOCK_ATTEMPTS - 1:
                raise SessionIdentityError("session initialization is contended") from None
            time.sleep(_LOCK_PAUSE)
        except Exception as exc:
            raise SessionIdentityError("session initialization lock is unavailable") from exc
    try:
        yield
    finally:
        lock.release()


def peek_current_kodi_session_id(*, window=None) -> str:
    """Read-only: the session UUID if Kodi already holds one, else ``""``.

    Unlike ``get_current_kodi_session_id`` this never creates or stores an
    identity, so status observers cannot change Kodi window properties.
    """
    if window is None:
        try:
            import xbmcgui
            window = xbmcgui.Window(GLOBAL_WINDOW_ID)
        except (ImportError, AttributeError, RuntimeError):
            return ""
    try:
        existing = window.getProperty(SESSION_PROPERTY)
        if isinstance(existing, str) and existing:
            uuid.UUID(existing)
            return existing
    except Exception:
        pass
    return ""


def get_current_kodi_session_id(
    *, window=None, token_factory: Optional[Callable[[], str]] = None, lock_path: Optional[str] = None
) -> str:
    """Return the UUID held in Kodi's process-scoped global window property.

    The first caller of a Kodi process establishes it; every later caller, in any interpreter
    context, returns that same value. Initialization is a serialized check-then-set under a
    cross-context lock, so a racing caller re-reads inside the lock and can never overwrite an
    identity another context just established. A new Kodi process starts with an empty property
    and so gets a new identity.
    """
    injected = window is not None
    if window is None:
        try:
            import xbmcgui
            window = xbmcgui.Window(GLOBAL_WINDOW_ID)
        except (ImportError, AttributeError, RuntimeError) as exc:
            raise SessionIdentityError("Kodi global window is unavailable") from exc

    def established() -> str:
        try:
            existing = window.getProperty(SESSION_PROPERTY)
        except Exception as exc:  # Kodi runtime exceptions are intentionally bounded.
            raise SessionIdentityError("could not read Kodi session identity") from exc
        if isinstance(existing, str) and existing:
            try:
                uuid.UUID(existing)
                return existing
            except ValueError:
                pass  # A malformed value cannot safely identify a session; replace it (under the lock).
        return ""

    current = established()
    if current:
        return current
    with _initialization_lock(lock_path if lock_path is not None else (None if injected else _default_lock_path()),
                              injected):
        current = established()          # re-read INSIDE the lock: never overwrite a concurrent winner
        if current:
            return current
        factory = token_factory or (lambda: str(uuid.uuid4()))
        token = factory()
        try:
            uuid.UUID(token)
        except (ValueError, TypeError, AttributeError) as exc:
            raise SessionIdentityError("session identity generator returned an invalid token") from exc
        try:
            window.setProperty(SESSION_PROPERTY, token)
        except Exception as exc:
            raise SessionIdentityError("could not store Kodi session identity") from exc
        return token
