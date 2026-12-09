"""Regression: the background progress title names the running operation.

Create Build once showed "Install Build" because one fixed heading was used for
every operation. Offline; all Kodi calls are synthetic.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import default as entry
from resources.lib.ui.create_dialogs import CreateDialogs
from resources.lib.ui.native_dialogs import NativeDialogs
from tests.test_create_dialogs import Addon, ScriptedShow, session

CREATE, INSTALL, REPAIR = (Addon.strings[i] for i in (32100, 32101, 32102))


class RecordingBusy:
    """A busy callback with the production ``set_title`` hook; records each handle's title."""
    def __init__(self):
        self.pending, self.opened, self.events = None, [], []

    def set_title(self, text):
        self.pending = text

    def __call__(self, active):
        self.events.append(active)
        if active:
            self.opened.append(self.pending)


def ui(busy, **providers):
    return NativeDialogs(Addon(), Mock(), lambda _: None, busy=busy, **providers)


class ProgressHandleTitleTests(unittest.TestCase):
    def gui(self):
        handles = []
        def make():
            handle = Mock()
            handles.append(handle)
            return handle
        return SimpleNamespace(DialogProgressBG=make), handles

    def test_default_heading_without_a_title(self):
        gui, handles = self.gui()
        busy = entry.background_busy(gui, 'Build Manager')
        busy(True); busy(False)
        handles[0].create.assert_called_once_with('Build Manager')

    def test_title_applies_to_next_handle_and_resets_after_close(self):
        gui, handles = self.gui()
        busy = entry.background_busy(gui, 'Build Manager')
        busy.set_title(CREATE); busy(True); busy(False)
        busy(True); busy(False)
        busy.set_title(REPAIR); busy(True); busy(False)
        self.assertEqual([h.create.call_args[0][0] for h in handles],
                         [CREATE, 'Build Manager', REPAIR])

    def test_invalid_title_falls_back_to_default(self):
        gui, handles = self.gui()
        busy = entry.background_busy(gui, 'Build Manager')
        for bad in ('', None, 5):
            busy.set_title(bad); busy(True); busy(False)
        self.assertEqual({h.create.call_args[0][0] for h in handles}, {'Build Manager'})

    def test_failed_create_does_not_leak_title_state(self):
        gui, handles = self.gui()
        busy = entry.background_busy(gui, 'Build Manager')
        failing = Mock(); failing.create.side_effect = RuntimeError('native')
        gui.DialogProgressBG = lambda: failing
        busy.set_title(CREATE)
        with self.assertRaises(RuntimeError):
            busy(True)
        failing.close.assert_called_once_with()


class OperationTitleTests(unittest.TestCase):
    def test_install_progress_is_titled_install_build(self):
        busy = RecordingBusy()
        provider = Mock()
        provider.run.side_effect = lambda dialogs: dialogs.execute_install(lambda: 'done')
        ui(busy, install_provider=lambda: provider).install()
        self.assertEqual(busy.opened, [INSTALL])
        self.assertEqual(busy.events, [True, False])

    def test_repair_progress_is_titled_update_repair_then_install_default_returns(self):
        busy = RecordingBusy()
        provider = Mock()
        provider.run.side_effect = lambda dialogs: dialogs.execute_install(lambda: 'done')
        dialogs = ui(busy, repair_provider=lambda: provider,
                     install_provider=lambda: provider)
        dialogs.repair()
        self.assertEqual(busy.opened, [REPAIR])
        dialogs.install()
        self.assertEqual(busy.opened, [REPAIR, INSTALL])

    def test_repair_preparation_is_titled_update_repair(self):
        busy = RecordingBusy()
        provider = Mock()
        provider.run.side_effect = lambda dialogs: dialogs.repair_prepare(lambda: 'prepared')
        ui(busy, repair_provider=lambda: provider).repair()
        self.assertEqual(busy.opened, [REPAIR])

    def test_repair_title_does_not_leak_after_an_error(self):
        busy = RecordingBusy()
        provider = Mock()
        provider.run.side_effect = RuntimeError('boom')
        dialogs = ui(busy, repair_provider=lambda: provider)
        dialogs.repair()
        dialogs.execute_install(lambda: 'later')
        self.assertEqual(busy.opened, [INSTALL])

    def test_create_progress_is_titled_create_build(self):
        busy = RecordingBusy()
        workflow = Mock()
        workflow.open.return_value = session()
        workflow.suggest_version.return_value = '1.0.1'
        req = SimpleNamespace(build_name='BM-MANUAL-CREATE-01', build_version='1.0.0',
                              device_label='Current device', include_active_skin=False)
        workflow.preview.return_value = SimpleNamespace(request=req, counts=(1, 1, 3, 2, 0, 0),
            private_enabled=False, excluded_labels=())
        workflow.execute.return_value = SimpleNamespace(string_id=32736, addon_count=2,
            skin_included=False, private_included=False)
        show = ScriptedShow([(201, 0)], [(201, 0)], [('confirm', 0)], [('ok', 0)])
        NativeDialogs(Addon(), Mock(), lambda _: None, create_provider=lambda: workflow,
                      busy=busy, create_dialogs=CreateDialogs(Addon(), show)).create()
        self.assertEqual(busy.opened, [CREATE])
        self.assertEqual(busy.events, [True, False])

    def test_plain_callable_busy_without_set_title_still_works(self):
        events = []
        ui(events.append).execute_install(lambda: 'done')
        self.assertEqual(events, [True, False])


if __name__ == '__main__':
    unittest.main()
