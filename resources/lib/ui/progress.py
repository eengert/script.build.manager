"""Native modal progress for Build Manager operations.

Wraps one Kodi ``DialogProgress`` (modal, so no other operation can be started
while it is open). Progress and activity text come only from real operation
events; nothing is simulated. Cancellation is honoured only until
``lock_cancel()`` is called (the point of no return); a pressed Cancel after
that is ignored and the dialog says so. ``end()`` is idempotent and always
closes the native handle.
"""


class ModalProgress:
    def __init__(self, xbmcgui, localize):
        self._gui = xbmcgui
        self._text = localize
        self._dialog = None
        self._title_id = None
        self._cancellable = False
        self._locked = False
        self._percent = 0
        self._line = ''

    @property
    def active(self):
        return self._dialog is not None

    def begin(self, title_id, line_id, cancellable=True):
        """Open the dialog. Returns False, changing nothing, if one is already open."""
        if self._dialog is not None:
            return False
        dialog = self._gui.DialogProgress()
        self._line = self._text(line_id)
        try:
            dialog.create(self._text(title_id), self._line)
        except Exception:
            # close() refuses a null handle if create failed early; never retain it.
            try:
                dialog.close()
            except Exception:
                pass
            raise
        self._dialog = dialog
        self._title_id, self._cancellable, self._locked, self._percent = title_id, cancellable, False, 0
        return True

    def update(self, percent, line):
        if self._dialog is None:
            return
        self._percent = max(self._percent, min(100, int(percent)))   # never moves backwards
        self._line = line
        try:
            self._dialog.update(self._percent, line)
        except Exception:
            pass

    def cancelled(self):
        """True only when the user pressed Cancel at a point where stopping is safe."""
        if self._dialog is None or not self._cancellable or self._locked:
            return False
        try:
            return bool(self._dialog.iscanceled())
        except Exception:
            return False

    def announce_cancelling(self):
        self.update(self._percent, self._text(32924))

    def lock_cancel(self, line_id=32925):
        """Point of no return: later Cancel presses are ignored and the dialog says so."""
        self._locked = True
        self.update(self._percent, self._text(line_id))

    def suspend(self):
        """Close for a consent dialog; the answer must not be hidden behind this one."""
        if self._dialog is None:
            return None
        saved = (self._title_id, self._cancellable, self._locked, self._percent, self._line)
        self.end()
        return saved

    def resume(self, saved):
        if saved is None:
            return
        title_id, cancellable, locked, percent, line = saved
        dialog = self._gui.DialogProgress()
        dialog.create(self._text(title_id), line)
        self._dialog, self._title_id, self._cancellable, self._locked, self._percent = (
            dialog, title_id, cancellable, locked, percent)
        try:
            dialog.update(percent, line)
        except Exception:
            pass

    def end(self):
        dialog, self._dialog = self._dialog, None
        if dialog is not None:
            try:
                dialog.close()
            except Exception:
                pass


def create_progress_handler(progress, text):
    """Map real Create events onto percent and activity text."""
    def handle(event):
        kind = event[0]
        if kind == 'addon':
            _, addon_id, index, total = event
            percent = 5 + int(80 * (index - 1) / max(total, 1))
            progress.update(percent, text(32921) % (index, total, addon_id))
        elif kind == 'checking':
            progress.update(90, text(32922))
        elif kind == 'saving':
            progress.lock_cancel(32925)
            progress.update(95, text(32925))
    return handle
