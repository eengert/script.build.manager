"""Native modal progress for Build Manager operations.

Wraps one Kodi ``DialogProgress`` (modal, so no other operation can be started while it is open). Progress and
activity text come only from real operation events; nothing is simulated. Rules:

* A pressed Cancel is remembered (sticky) and survives ``suspend()``/``resume()``, where the native handle is
  closed and recreated for a consent dialog. It is honoured only until ``lock_cancel()`` (the point of no
  return) and only for cancellable operations.
* If Kodi dismisses the dialog because Cancel was pressed while the operation continues (non-cancellable
  operations, or a cancellation that waits for a safe stopping point), ``keep_visible()`` recreates it with
  the same text so the screen never goes blank while work is still running. A small keeper thread calls it
  while the dialog is open; offline tests call it directly.
* Operation ownership is separate from dialog visibility: ``begin()`` takes ownership and only ``end()`` releases
  it, so a suspended (consent) operation still blocks competing operations. Each ``begin()`` starts a new
  operation; ``resume()`` and keeper steps carry the operation/keeper they belong to and are ignored, under
  the lock, if that operation has ended or the dialog they were made for is gone.
* ``begin_saving()`` makes the decision "no cancel was accepted" and the transition to non-cancellable saving one
  step under the lock, and reports failure instead of being best-effort.
* ``end()`` is idempotent and always closes the native handle.
"""
from threading import Event, RLock, Thread


class ModalProgress:
    def __init__(self, xbmcgui, localize, keeper=True, interval=0.25):
        self._gui = xbmcgui
        self._text = localize
        self._use_keeper = keeper
        self._interval = interval
        self._lock = RLock()
        self._owned = False
        self._op = 0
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

    def begin(self, title_id, line_id, cancellable=True):
        """Open the dialog. Returns False, changing nothing, if one is already open."""
        with self._lock:
            if self._owned or self._dialog is not None:
                return False
            line = self._text(line_id)
            self._dialog = self._create(title_id, line)
            self._owned = True
            self._op += 1
            self._line, self._title_id, self._cancellable = line, title_id, cancellable
            self._locked, self._cancel_requested, self._percent, self.ignored_cancels = False, False, 0, 0
            self._start_keeper()
            return True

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

    def _poll(self):
        if self._dialog is None:
            return False
        try:
            return bool(self._dialog.iscanceled())
        except Exception:
            return False

    def cancelled(self):
        """True only when the user pressed Cancel at a point where stopping is safe (sticky)."""
        with self._lock:
            if self._dialog is not None and self._poll():
                self._note_cancel()
            return self._cancel_requested and self._cancellable and not self._locked

    def _note_cancel(self):
        if self._cancellable and not self._locked:
            self._cancel_requested = True
            self._line = self._text(32924)
        else:
            self.ignored_cancels += 1
            self._line = self._text(32925 if self._locked else 32926)

    def keep_visible(self, keeper=None):
        """One keeper step: if Cancel was pressed, remember or ignore it and recreate the dialog so it stays up.

        A keeper thread passes its own token; the step is dropped if that keeper is no longer the current one
        (its dialog was suspended, resumed or ended, or another operation began)."""
        with self._lock:
            if keeper is not None and (self._stop is not keeper or keeper.is_set()):
                return False
            if self._dialog is None or not self._poll():
                return False
            self._note_cancel()
            self._reopen()
            return True

    def _reopen(self):
        old, self._dialog = self._dialog, None
        try:
            old.close()
        except Exception:
            pass
        self._dialog = self._create(self._title_id, self._line)
        self._push()

    def announce_cancelling(self):
        self.update(self._percent, self._text(32924))

    def begin_saving(self, line_id=32925):
        """Atomically decide there is no accepted Cancel and enter the non-cancellable saving phase.

        Returns False (and stays cancellable, cancel sticky) when a Cancel has been accepted; the caller must
        then save nothing. Raises when this operation has no open dialog (fail closed)."""
        with self._lock:
            if not self._owned or self._dialog is None:
                raise RuntimeError('no open progress dialog to enter saving')
            if self._poll():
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
        """Close for a consent dialog; a pending cancel is read first and kept."""
        with self._lock:
            if self._dialog is None:
                return None
            if self._poll():
                self._note_cancel()
            saved = (self._op, self._title_id, self._cancellable, self._locked, self._percent, self._line)
            self._close_dialog()
            return saved

    def resume(self, saved):
        with self._lock:
            if saved is None or not self._owned or saved[0] != self._op or self._dialog is not None:
                return          # stale: that operation ended (or already resumed)
            _, title_id, cancellable, locked, percent, line = saved
            self._title_id, self._cancellable, self._locked, self._percent = title_id, cancellable, locked, percent
            self._line = self._text(32924) if self._cancel_requested and cancellable and not locked else line
            self._dialog = self._create(title_id, self._line)
            self._push()
            self._start_keeper()

    def _close_dialog(self):
        self._stop_keeper()
        dialog, self._dialog = self._dialog, None
        if dialog is not None:
            try:
                dialog.close()
            except Exception:
                pass

    def end(self):
        with self._lock:
            self._close_dialog()
            self._cancel_requested = False
            self._owned = False

    def _start_keeper(self):
        if not self._use_keeper or self._stop is not None:
            return
        stop = self._stop = Event()
        def run():
            while not stop.wait(self._interval):
                try:
                    self.keep_visible(stop)
                except Exception:
                    pass
        Thread(target=run, daemon=True).start()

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
