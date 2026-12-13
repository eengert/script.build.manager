"""Native modal progress for Build Manager operations.

Wraps one Kodi ``DialogProgress`` (modal, so no other operation can be started while it is open). Progress and
activity text come only from real operation events; nothing is simulated. Rules:

* A pressed Cancel is remembered (sticky) and survives ``suspend()``/``resume()``, where the native handle is
  closed and recreated for a consent dialog. It is honoured only until saving begins (the point of no
  return) and only for cancellable operations.
* If Kodi dismisses the dialog because Cancel was pressed while the operation continues (non-cancellable
  operations, or a cancellation that waits for a safe stopping point), ``keep_visible()`` recreates it with
  the same text so the screen never goes blank while work is still running. A small keeper thread calls it
  while the dialog is open; offline tests call it directly.
* Operation ownership is separate from dialog visibility: ``begin()`` takes ownership and only ``end()`` releases
  it, so a suspended (consent) operation still blocks competing operations. ``suspend()`` returns a single-use
  token bound to that suspension; stale, replayed, foreign or invalid tokens are ignored. Keeper steps are bound
  to their keeper under the lock.
* Cancellation is read fail closed: an unreadable dialog counts as a Cancel while stopping is still allowed, and
  ``begin_saving()`` (atomic decision plus transition into non-cancellable saving) refuses unless the Cancel
  state was read successfully.
* ``begin()``/``resume()`` roll back completely on any failure (native create, keeper thread start); a dialog
  lost to a native failure is restored by the next keeper step. ``end()`` is idempotent and always releases.
"""
from threading import Event, RLock, Thread


class _Suspension:
    """Opaque, single-use claim on one specific suspension of one specific operation."""
    __slots__ = ('owner', 'op', 'title_id', 'cancellable', 'locked', 'percent', 'line')

    def __init__(self, owner, op, title_id, cancellable, locked, percent, line):
        self.owner, self.op, self.title_id, self.cancellable = owner, op, title_id, cancellable
        self.locked, self.percent, self.line = locked, percent, line


class ModalProgress:
    """State: idle (not owned) -> visible (owned, dialog open) <-> suspended (owned, dialog closed, one live
    token) -> idle via ``end()``. A visible dialog may be momentarily lost (native failure); the keeper
    restores it. Every public method runs under one re-entrant lock and never leaves a half-made state."""

    def __init__(self, xbmcgui, localize, keeper=True, interval=0.25):
        self._gui = xbmcgui
        self._text = localize
        self._use_keeper = keeper
        self._interval = interval
        self._lock = RLock()
        self._owned = False
        self._op = 0
        self._suspension = None       # the one live resume token, while suspended
        self._stop = None
        self._dialog = None
        self._title_id = None
        self._cancellable = False
        self._locked = False
        self._cancel_requested = False
        self.ignored_cancels = 0
        self._percent = 0
        self._line = ''

    @property
    def active(self):
        return self._dialog is not None

    def _create(self, title_id, line):
        dialog = self._gui.DialogProgress()
        try:
            dialog.create(self._text(title_id), line)
        except Exception:
            try:
                dialog.close()          # close() refuses a null handle if create failed early
            except Exception:
                pass
            raise
        return dialog

    def begin(self, title_id, line_id, cancellable=True, *, indeterminate=False):
        """Open the dialog and take ownership. Returns False, changing nothing, if an operation owns the modal.
        If anything fails, no dialog, keeper or ownership is left behind."""
        with self._lock:
            if self._owned or self._dialog is not None:
                return False
            line = self._text(line_id)
            dialog = self._create(title_id, line)
            self._dialog, self._owned = dialog, True
            self._op += 1
            self._suspension = None
            self._line, self._title_id, self._cancellable = line, title_id, cancellable
            self._locked, self._cancel_requested, self.ignored_cancels = False, False, 0
            self._percent = -1 if indeterminate else 0
            try:
                if indeterminate:
                    self._push()
                self._start_keeper()
            except BaseException:
                self._close_dialog()
                self._owned = False
                raise
            return True

    def activity(self, line_id):
        """Update the description while preserving the current progress mode."""
        with self._lock:
            if self._dialog is not None and not self._cancel_requested:
                self._line = self._text(line_id)
                self._push()

    def update(self, percent, line):
        with self._lock:
            if self._dialog is None:
                return
            self._percent = max(self._percent, min(100, int(percent)))      # never moves backwards
            self._line = line
            self._push()

    def _push(self):
        try:
            self._dialog.update(self._percent, self._line)
        except Exception:
            pass

    def _read(self):
        """(pressed, readable). An unreadable dialog is never reported as "not cancelled"."""
        if self._dialog is None:
            return False, True
        try:
            return bool(self._dialog.iscanceled()), True
        except Exception:
            return False, False

    def _observe(self):
        """Read the native Cancel state and remember what it means. Returns True if Cancel was pressed.
        A failed read cannot prove nobody pressed Cancel, so while stopping is still allowed it counts as a
        Cancel (fail closed); where Cancel is ignored anyway it changes nothing."""
        pressed, readable = self._read()
        if not readable:
            if self._cancellable and not self._locked:
                self._cancel_requested = True
                self._line = self._text(32924)
            return False
        if pressed:
            self._note_cancel()
        return pressed

    def cancelled(self):
        """True only when the user pressed Cancel at a point where stopping is safe (sticky)."""
        with self._lock:
            self._observe()
            return self._cancel_requested and self._cancellable and not self._locked

    def _note_cancel(self):
        if self._cancellable and not self._locked:
            self._cancel_requested = True
            self._line = self._text(32924)
        else:
            self.ignored_cancels += 1
            self._line = self._text(32925 if self._locked else 32926)

    def keep_visible(self, keeper=None):
        """One keeper step. If Cancel was pressed, remember or ignore it and recreate the dialog so it stays up;
        if the dialog was lost, try to bring it back. A keeper passes its own token; the step is dropped unless
        that keeper is still the current one (not suspended, ended, replaced or superseded)."""
        with self._lock:
            if keeper is not None and (self._stop is not keeper or keeper.is_set()):
                return False
            if not self._owned or self._suspension is not None:
                return False
            if self._dialog is None:
                return self._restore()
            if not self._observe():
                return False
            self._reopen()
            return True

    def _restore(self):
        try:
            self._dialog = self._create(self._title_id, self._line)
        except Exception:
            self._dialog = None
            return False
        self._push()
        return True

    def _reopen(self):
        old, self._dialog = self._dialog, None
        try:
            old.close()
        except Exception:
            pass
        self._restore()                 # on failure the dialog stays lost; the next keeper step retries

    def announce_cancelling(self):
        self.update(self._percent, self._text(32924))

    def begin_saving(self, line_id=32925):
        """Atomically decide there is no accepted Cancel and enter the non-cancellable saving phase.

        Returns False (staying cancellable, Cancel sticky) when a Cancel has been accepted; the caller must then
        save nothing. Raises when saving cannot be proven safe: no open dialog, or the Cancel state cannot be
        read. Nothing is locked in either case."""
        with self._lock:
            if not self._owned or self._suspension is not None:
                raise RuntimeError('no running operation to enter saving')
            if self._dialog is None and not self._restore():
                raise RuntimeError('no open progress dialog to enter saving')
            pressed, readable = self._read()
            if not readable:
                raise RuntimeError('cancellation state unreadable; refusing to start saving')
            if pressed:
                self._note_cancel()
            if self._cancel_requested and self._cancellable and not self._locked:
                return False
            self._locked = True
            self.update(self._percent, self._text(line_id))
            return True

    def lock_cancel(self, line_id=32925):
        """Point of no return: later Cancel presses are ignored and the dialog says so."""
        with self._lock:
            self._locked = True
            self.update(self._percent, self._text(line_id))

    def suspend(self):
        """Close for a consent dialog. Returns a single-use token for ``resume()`` (None if there is nothing to
        suspend). A pending or unreadable Cancel is read first and kept."""
        with self._lock:
            if not self._owned or self._dialog is None or self._suspension is not None:
                return None
            self._observe()
            token = _Suspension(self, self._op, self._title_id, self._cancellable, self._locked,
                                self._percent, self._line)
            self._close_dialog()
            self._suspension = token
            return token

    def resume(self, token):
        """Reopen the dialog for exactly the suspension ``token`` came from, once. Stale, replayed, foreign and
        invalid tokens change nothing. If reopening fails the token stays valid and the failure is raised."""
        with self._lock:
            if (type(token) is not _Suspension or token is not self._suspension or token.owner is not self
                    or not self._owned or token.op != self._op or self._dialog is not None):
                return False
            line = self._text(32924) if self._cancel_requested and token.cancellable and not token.locked \
                else token.line
            dialog = self._create(token.title_id, line)
            self._dialog = dialog
            try:
                self._line, self._percent = line, token.percent
                self._push()
                self._start_keeper()
            except BaseException:
                self._close_dialog()
                raise
            self._suspension = None
            return True

    def _close_dialog(self):
        self._stop_keeper()
        dialog, self._dialog = self._dialog, None
        if dialog is not None:
            try:
                dialog.close()
            except Exception:
                pass

    def end(self):
        """Close everything and release ownership. Idempotent; ownership is released even if closing fails."""
        with self._lock:
            try:
                self._close_dialog()
            finally:
                self._suspension = None
                self._cancel_requested = False
                self._owned = False

    def _start_keeper(self):
        if not self._use_keeper or self._stop is not None:
            return
        stop = Event()
        def run():
            while not stop.wait(self._interval):
                try:
                    self.keep_visible(stop)
                except Exception:
                    pass
        self._stop = stop               # published BEFORE the thread exists, so any rollback can signal it
        try:
            Thread(target=run, daemon=True).start()
        except BaseException:
            self._stop_keeper()         # sets the event: a worker that did start exits, none is leaked
            raise

    def _stop_keeper(self):
        if self._stop is not None:
            self._stop.set()
            self._stop = None


def create_progress_handler(progress, text):
    """Map real Create events onto percent and activity text.

    Percent bands (never decreasing): discovery 0-5, dependency analysis 5-10, first-pass acquisition 10-60,
    acquisition after artifact consent 60-85, checking 90, saving 95. The second band is only used after the
    workflow reports ``('second_pass',)``; otherwise the first pass owns 10-60 and the bar skips ahead at
    checking rather than inventing work that did not happen.
    """
    state = {'again': False}

    def handle(event):
        kind = event[0]
        if kind == 'second_pass':
            state['again'] = True
            progress.update(58, text(32940))
        elif kind == 'discover':
            progress.update(2, text(32935))
        elif kind == 'analyze':
            progress.update(7, text(32936) % event[1])
        elif kind == 'addon':
            _, addon_id, index, total = event
            again = state['again']
            low, span = (60, 25) if again else (10, 50)
            percent = low + int(span * (index - 1) / max(total, 1))
            progress.update(percent, (text(32938) if again else text(32921)) % (index, total, addon_id))
        elif kind == 'checking':
            progress.update(90, text(32922))
        elif kind == 'saving':
            progress.update(95, text(32925))        # the lock itself is taken earlier, atomically, by begin_saving
    return handle
