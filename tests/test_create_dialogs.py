"""Offline dialog state, Kodi callback binding and XML contract checks."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from resources.lib.create_workflow import CreateComponent, CreateSession, CreateValidationError
from resources.lib.ui.create_dialogs import CreateDialogs, CreatePage, SettingsRow, create_window_type
from resources.lib.ui.native_dialogs import NativeDialogs
from tests.test_ui_foundation import _strings

ROOT = Path(__file__).resolve().parents[1]


class Addon:
    strings = _strings()
    def getLocalizedString(self, identifier): return self.strings[identifier]
    def getAddonInfo(self, key):
        assert key == 'path'
        return str(ROOT)


def session():
    return CreateSession((CreateComponent('script.keymap', 'Keymap Editor', '1.0.0'),
        CreateComponent('skin.arctic.fuse.3', 'Arctic Fuse 3', '1.0.0', True)),
        'macos', 'skin.arctic.fuse.3', name='BM-MANUAL-CREATE-01', device_label='Current device',
        selected=('script.keymap',), include_private=False)


class ScriptedShow:
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.pages = []
        self.values = []
    def __call__(self, page):
        self.pages.append(page)
        self.values.append(tuple(r.value for r in page.rows))
        for control, position in next(self.steps):
            if isinstance(control, str):
                control = 201 + next(i for i, (key, _) in enumerate(page.actions) if key == control)
            page.focus, page.position = control, position
            if control == -1:
                return 'cancel'
            if page.activate(control, position):
                return page.result
        raise AssertionError('page script must end with an action')


class PageTests(unittest.TestCase):
    def test_field_labels_values_and_action_order(self):
        show = ScriptedShow([('cancel', 0)])
        ui = CreateDialogs(Addon(), show)
        self.assertEqual(ui.edit(session()), 'cancel')
        p = show.pages[0]
        self.assertEqual([r.label for r in p.rows],
            ['Build name', 'Version', 'Device profile', 'Add-ons', 'Include private settings'])
        self.assertEqual([r.value for r in p.rows],
            ['BM-MANUAL-CREATE-01', '1.0.0', 'Current device', '1 of 2 included', ''])
        self.assertIs(p.rows[4].toggle, False)
        self.assertTrue(all(r.toggle is None for r in p.rows[:4]))
        self.assertEqual(p.actions, (('apply', 'Apply'), ('cancel', 'Cancel'), ('help', 'Help')))

    def test_addon_labels_current_skin_and_button_order(self):
        show = ScriptedShow([(201, 0)])
        self.assertEqual(CreateDialogs(Addon(), show).addons(session()), [0])
        p = show.pages[0]
        self.assertEqual([r.label for r in p.rows], ['Keymap Editor', 'Arctic Fuse 3 — Current skin'])
        self.assertEqual(p.actions, (('ok', 'OK'), ('all', 'Select All'),
                                    ('none', 'Deselect All'), ('cancel', 'Cancel')))

    def test_individual_toggle_is_independent(self):
        show = ScriptedShow([(100, 1), (100, 0), (201, 0)])
        self.assertEqual(CreateDialogs(Addon(), show).addons(session()), [1])

    def test_select_all_includes_current_skin(self):
        show = ScriptedShow([(202, 0), (201, 0)])
        self.assertEqual(CreateDialogs(Addon(), show).addons(session()), [0, 1])

    def test_deselect_all_stays_empty_through_ok_and_reopen(self):
        s = session()
        show = ScriptedShow([(203, 0), (201, 0)], [(201, 0)])
        ui = CreateDialogs(Addon(), show)
        s.choose(ui.addons(s))
        self.assertEqual(s.selected, ())
        self.assertEqual(ui.addons(s), [])

    def test_toggle_after_bulk_clear_does_not_restore_other_rows(self):
        show = ScriptedShow([(203, 0), (100, 1), (201, 0)])
        self.assertEqual(CreateDialogs(Addon(), show).addons(session()), [1])

    def test_cancel_rolls_back_bulk_and_individual_changes(self):
        for action in (204, -1):
            s = session()
            show = ScriptedShow([(202, 0), (100, 0), (action, 0)], [(201, 0)])
            ui = CreateDialogs(Addon(), show)
            s.choose(ui.addons(s))
            self.assertEqual(s.selected, ('script.keymap',))
            self.assertEqual(ui.addons(s), [0])

    def test_edit_focus_and_position_survive_child_dialog(self):
        show = ScriptedShow([(100, 3)], [(203, 0)])
        ui = CreateDialogs(Addon(), show)
        self.assertEqual(ui.edit(session()), 3)
        ui.edit(session())
        self.assertEqual((show.pages[1].focus, show.pages[1].position), (203, 0))
        # Captured initial values need a separate observer, before script edits.
        observed = []
        def inspect(p): observed.append((p.focus, p.position)); return 'cancel'
        ui.show = inspect
        ui.edit_focus, ui.edit_position = 100, 3
        ui.edit(session())
        self.assertEqual(observed, [(100, 3)])

    def test_review_immediately_has_body_and_requested_buttons(self):
        show = ScriptedShow([(202, 0)])
        ui = CreateDialogs(Addon(), show)
        self.assertEqual(ui.review('complete details'), 'cancel')
        p = show.pages[0]
        self.assertEqual(p.body, 'complete details')
        self.assertEqual(p.rows, ())
        self.assertEqual(p.actions, (('create', 'Create'), ('cancel', 'Cancel'), ('help', 'Help')))

    def test_main_close_and_back_return_negative_selection(self):
        for control in (201, -1):
            show = ScriptedShow([(control, 0)])
            self.assertEqual(CreateDialogs(Addon(), show).main('Build Manager', ['Create Build'], 0), -1)
            self.assertEqual(show.pages[0].actions, (('cancel', 'Close'),))

    def test_main_row_still_routes_by_index(self):
        show = ScriptedShow([(100, 4)])
        self.assertEqual(CreateDialogs(Addon(), show).main('Build Manager', ['a'] * 6, 4), 4)

    def test_global_help_order_in_owned_panes_preserves_semantics_and_focus(self):
        from resources.lib.build_library import LibraryEntry
        from resources.lib.ui.plan_view import ReviewViewModel
        from tests.test_install_workflow import plan
        from tests.test_update_repair_workflow import _summary, _changes_model
        pages = []
        adapter = CreateDialogs(Addon(), lambda p: pages.append(p) or 'cancel')
        adapter.edit(session())
        adapter.review('Create review')
        native = NativeDialogs(Addon(), Mock(), lambda ms: None, create_dialogs=adapter)
        native.confirm_install(LibraryEntry('a'*64, 'demo', '1.0.0', 'Friendly', ('desk',)),
                               'desk', ReviewViewModel.from_plan(plan()))
        native.repair_choose_action(_summary())
        native.repair_approve(_summary(), _changes_model())
        self.assertEqual([tuple(key for key, _ in p.actions) for p in pages], [
            ('apply', 'cancel', 'help'), ('create', 'cancel', 'help'),
            ('apply', 'cancel', 'help'), ('check', 'revision', 'cancel', 'help'),
            ('apply', 'cancel', 'help')])
        self.assertEqual([p.focus for p in pages], [100, 201, 202, 201, 202])

    def test_action_contract_rejects_bad_order_duplicates_and_unsafe_confirmation(self):
        invalid = [dict(actions=(('help', 'Help'), ('cancel', 'Back'))),
                   dict(actions=(('cancel', 'Back'), ('apply', 'Apply'))),
                   dict(actions=(('help', 'Help'), ('help', 'Help'))),
                   dict(actions=tuple((str(i), str(i)) for i in range(5))),
                   dict(actions=(('confirm', 'Apply'), ('cancel', 'Back')), focus=201),
                   dict(actions=(('confirm', 'Apply'), ('cancel', 'Back'), ('help', 'Help')), focus=202),
                   dict(actions=(('confirm', 'Apply'),), focus=202)]
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                CreatePage('Invalid', **kwargs)

    def test_all_confirmation_variants_use_identical_owned_contract(self):
        for title, affirmative in ((32805, 32807), (32100, 32717), (32906, 32905)):
            pages = []
            def show(page):
                pages.append(page)
                return 'cancel'
            self.assertFalse(CreateDialogs(Addon(), show).confirmation('original warning/details',
                             title_id=title, affirmative_id=affirmative))
            p = pages[0]
            self.assertEqual((p.title, p.body), (Addon.strings[title], 'original warning/details'))
            self.assertEqual(p.actions, (('confirm', Addon.strings[affirmative]), ('cancel', 'Back')))
            self.assertEqual((p.focus, p.rows, p.selected, p.result),
                             (202, (), None, 'cancel'))

    def test_invalid_control_or_row_does_not_accept(self):
        p = CreatePage('title', [SettingsRow('field', 'value')], [('cancel', 'Cancel')])
        for control, index in ((0, 0), (204, 0), (100, -1), (100, 1)):
            self.assertFalse(p.activate(control, index))
        self.assertEqual(p.result, 'cancel')


class WorkflowDialogTests(unittest.TestCase):
    def setUp(self):
        self.session = session()
        self.workflow = Mock()
        self.workflow.open.return_value = self.session
        self.workflow.suggest_version.return_value = '1.0.1'
        req = SimpleNamespace(build_name=self.session.name, build_version='1.0.0',
            device_label='Current device', include_active_skin=False)
        self.preview = SimpleNamespace(request=req, counts=(1, 1, 3, 2, 0, 0),
            private_enabled=False, excluded_labels=('Arctic Fuse 3',))
        self.workflow.preview.return_value = self.preview
        self.workflow.execute.return_value = SimpleNamespace(string_id=32736, addon_count=2,
            skin_included=False, private_included=False)
        self.dialog = Mock()
        self.dialog.yesno.side_effect = AssertionError('native confirmation forbidden')
        self.busy = []

    def run_ui(self, *steps):
        self.show = ScriptedShow(*steps)
        adapter = CreateDialogs(Addon(), self.show)
        ui = NativeDialogs(Addon(), self.dialog, lambda _: None,
            create_provider=lambda: self.workflow, busy=self.busy.append, create_dialogs=adapter)
        ui.create()
        return ui

    def test_apply_review_cancel_preserves_every_edit_without_execute(self):
        self.dialog.input.side_effect = ['New Build', '2.3.4', 'Bedroom']
        self.run_ui([(100, 0)], [(100, 1)], [(100, 2)], [(100, 3)],
                    [(202, 0), (201, 0)], [(100, 4)], [(201, 0)], [(202, 0)], [('cancel', 0)])
        s = self.session
        self.assertEqual((s.name, s.version, s.device_label), ('New Build', '2.3.4', 'Bedroom'))
        self.assertEqual(s.selected, ('script.keymap', 'skin.arctic.fuse.3'))
        self.assertTrue(s.include_private)
        self.assertEqual(self.show.values[-1], ('New Build', '2.3.4', 'Bedroom', '2 of 2 included', ''))
        self.assertIs(self.show.pages[-1].rows[4].toggle, True)
        self.workflow.preview.assert_called_once_with(s)
        self.workflow.execute.assert_not_called()
        self.dialog.yesno.assert_not_called()
        self.assertEqual(self.busy, [])

    def test_review_complete_details_without_intermediate_menu(self):
        self.run_ui([(201, 0)], [(202, 0)], [('cancel', 0)])
        body = self.show.pages[1].body
        for phrase in ('BM-MANUAL-CREATE-01', '1.0.0', 'Current device',
            '1 add-ons included; 1 excluded', 'Current skin excluded',
            '3 settings, 2 files', 'Private settings excluded',
            'Include private settings: Off', 'Excluded add-ons\nArctic Fuse 3'):
            self.assertIn(phrase, body)
        self.dialog.textviewer.assert_not_called()
        self.workflow.execute.assert_not_called()

    def test_full_excluded_list_is_not_truncated(self):
        self.preview.excluded_labels = tuple('Addon %s' % i for i in range(150))
        self.run_ui([(201, 0)], [(202, 0)], [('cancel', 0)])
        for label in self.preview.excluded_labels:
            self.assertIn(label, self.show.pages[1].body)

    def test_empty_excluded_list_has_localized_none(self):
        self.preview.excluded_labels = ()
        self.run_ui([(201, 0)], [(202, 0)], [('cancel', 0)])
        self.assertIn('Excluded add-ons\nNone', self.show.pages[1].body)

    def test_zero_selection_validation_does_not_reselect_or_execute(self):
        def preview(s):
            if not s.selected: raise CreateValidationError(32725)
            raise AssertionError('must remain empty')
        self.workflow.preview.side_effect = preview
        self.run_ui([(100, 3)], [(203, 0), (201, 0)], [(201, 0)], [('cancel', 0)])
        self.assertEqual(self.session.selected, ())
        self.dialog.ok.assert_called_once_with('Create Build', Addon.strings[32725])
        self.workflow.execute.assert_not_called()

    def test_final_confirmation_negative_never_executes(self):
        self.run_ui([(201, 0)], [(201, 0)], [('cancel', 0)], [('cancel', 0)])
        self.dialog.yesno.assert_not_called()
        self.assertEqual(self.show.pages[2].focus, 202)
        self.workflow.execute.assert_not_called()
        self.assertEqual(self.busy, [])

    def test_final_confirmation_executes_exact_preview_once(self):
        self.run_ui([(201, 0)], [(201, 0)], [('confirm', 0)], [('ok', 0)])
        self.workflow.execute.assert_called_once_with(self.preview)
        self.dialog.yesno.assert_not_called()
        self.assertEqual(self.busy, [True, False])
        # The completion identity lines live in the scrollable page, not Kodi's clipped OK dialog.
        self.dialog.ok.assert_not_called()
        self.assertIn('saved and selected', self.show.pages[3].body)
        self.assertEqual([key for key, _ in self.show.pages[3].actions], ['ok'])
        self.assertEqual(self.show.pages[3].focus, 201)
        # Preserve the original compact final body; long details remain in review.
        self.assertNotIn('Excluded add-ons', self.show.pages[2].body)
        self.assertEqual(self.show.pages[2].actions, (('confirm', 'Create Build'), ('cancel', 'Back')))

    def test_completion_keeps_every_identity_line_and_the_local_copy_disclosure_visible(self):
        self.workflow.execute.return_value = SimpleNamespace(string_id=32736, addon_count=14,
            skin_included=True, private_included=False, local_copy_count=3)
        self.run_ui([(201, 0)], [(201, 0)], [('confirm', 0)], [('ok', 0)])
        body = self.show.pages[3].body
        self.dialog.ok.assert_not_called()
        self.assertIn('BM-MANUAL-CREATE-01 1.0.0', body)
        self.assertIn(Addon.strings[32737] % 14, body)
        self.assertIn(Addon.strings[32712], body)
        self.assertIn(Addon.strings[32739], body)
        # D-033 disclosure: the count and the not-original wording are both on the page.
        self.assertIn(Addon.strings[32751] % 3, body)
        self.assertIn('not original', Addon.strings[32751])
        # Only identity counts and fixed text; no add-on identifiers are shown.
        self.assertNotIn('script.keymap', body)

    def test_completion_reports_repository_add_ons_packaged_automatically(self):
        self.workflow.execute.return_value = SimpleNamespace(string_id=32736, addon_count=4,
            skin_included=False, private_included=False, local_copy_count=2, repository_copy_count=2)
        self.run_ui([(201, 0)], [(201, 0)], [('confirm', 0)], [('ok', 0)])
        body = self.show.pages[3].body
        self.assertIn(Addon.strings[32751] % 2, body)
        self.assertIn(Addon.strings[32941] % 2, body)
        self.assertNotIn('repository.', body)

    def test_completion_without_local_copies_omits_the_disclosure(self):
        self.run_ui([(201, 0)], [(201, 0)], [('confirm', 0)], [('ok', 0)])
        self.assertNotIn(Addon.strings[32751] % 0, self.show.pages[3].body)
        self.assertNotIn('local copies', self.show.pages[3].body)

    def test_help_retains_the_same_preview_and_review_body(self):
        self.run_ui([('help', 0)], [(201, 0)], [('help', 0)], [(201, 0)], [('confirm', 0)], [('ok', 0)])
        self.assertEqual(self.dialog.textviewer.call_count, 2)
        self.workflow.preview.assert_called_once()
        self.assertEqual(self.show.pages[2].body, self.show.pages[3].body)
        self.workflow.execute.assert_called_once_with(self.preview)

    def test_back_from_review_then_back_from_edit_never_executes(self):
        self.run_ui([(201, 0)], [(-1, 0)], [(-1, 0)])
        self.workflow.execute.assert_not_called()
        self.dialog.yesno.assert_not_called()

    def test_create_owned_second_confirmation_dismissal_failure_and_input_release(self):
        for leave in ('back', 'removed_header', 'escape', 'remote', 'dismiss', 'failure', 'confirm'):
            with self.subTest(leave=leave):
                self.setUp()
                windows, waits = [], []
                def show(page):
                    w = create_window_type(WindowBase, ListItem)(page=page, text=Addon().getLocalizedString)
                    w.onInit()
                    windows.append(w)
                    if len(windows) <= 2:
                        w.onClick(201)  # settings Apply, then review Create
                        w.onClick(201)  # queued old event is fenced
                    elif len(windows) == 3:
                        self.assertEqual(waits, [200, 200])
                        self.workflow.execute.assert_not_called()
                        self.assertEqual(w.getFocusId(), 202)
                        self.assertEqual(page.actions, (('confirm', 'Create Build'), ('cancel', 'Back')))
                        self.assertIn('BM-MANUAL-CREATE-01', page.body)
                        windows[1].onClick(201)
                        self.assertEqual(page.result, 'cancel')
                        if leave == 'failure':
                            raise RuntimeError('private-value-not-for-ui')
                        if leave == 'back':
                            w.onClick(w.getFocusId())
                        elif leave == 'removed_header':
                            w.onClick(205)  # removed header events are inert
                            self.assertEqual((page.result, w.closed), ('cancel', 0))
                            w.onAction(SimpleNamespace(getId=lambda: 92))
                        elif leave in ('escape', 'remote'):
                            w.onAction(SimpleNamespace(getId=lambda: 10 if leave == 'escape' else 92))
                        elif leave == 'dismiss':
                            w.close()
                            return page.result
                        else:
                            w.setFocusId(201)
                            w.onClick(201)  # independent final affirmative
                        w.onClick(201)
                        self.assertEqual(w.closed, 1)
                    else:
                        w.onClick(202)  # return to Create settings, then leave
                    return page.result
                ui = NativeDialogs(Addon(), self.dialog, waits.append,
                    create_provider=lambda: self.workflow, busy=self.busy.append,
                    create_dialogs=CreateDialogs(Addon(), show))
                ui.create()
                self.workflow.preview.assert_called_once_with(self.session)
                if leave == 'confirm':
                    self.workflow.execute.assert_called_once_with(self.preview)
                else:
                    self.workflow.execute.assert_not_called()
                self.dialog.yesno.assert_not_called()
                self.assertNotIn('private-value-not-for-ui', str(self.dialog.ok.call_args_list))

    def test_error_remains_redacted_and_busy_is_cleared(self):
        self.workflow.execute.side_effect = RuntimeError('private-token')
        self.run_ui([(201, 0)], [(201, 0)], [('confirm', 0)], [('cancel', 0)])
        self.assertEqual(self.busy, [True, False])
        self.dialog.ok.assert_called_once_with('Create Build', Addon.strings[32732])


    def test_presentation_failure_after_successful_create_keeps_the_success(self):
        # The scrollable completion page fails after Create succeeded: the OK text carries the
        # same summary, Create runs once, and no failure text or second execution appears.
        self.workflow.execute.return_value = SimpleNamespace(string_id=32736, addon_count=2,
            skin_included=False, private_included=False)
        inner = ScriptedShow([(201, 0)], [(201, 0)], [('confirm', 0)])
        def show(page):
            if [key for key, _ in page.actions] == ['ok']:
                raise RuntimeError('private-presentation-detail')
            return inner(page)
        ui = NativeDialogs(Addon(), self.dialog, lambda _: None,
            create_provider=lambda: self.workflow, busy=self.busy.append,
            create_dialogs=CreateDialogs(Addon(), show))
        ui.create()
        self.workflow.execute.assert_called_once_with(self.preview)
        self.assertEqual(self.busy, [True, False])
        self.dialog.yesno.assert_not_called()
        self.assertEqual(self.dialog.ok.call_count, 1)
        self.assertEqual(self.dialog.ok.call_args.args[0], 'Create Build')
        self.assertIn(Addon.strings[32736], self.dialog.ok.call_args.args[1])
        self.assertIn('BM-MANUAL-CREATE-01 1.0.0', self.dialog.ok.call_args.args[1])
        self.assertNotIn(Addon.strings[32732], str(self.dialog.ok.call_args_list))
        self.assertNotIn('private-presentation-detail', str(self.dialog.ok.call_args_list))

    def test_both_completion_presentations_failing_still_reports_success_once(self):
        self.workflow.execute.return_value = SimpleNamespace(string_id=32736, addon_count=2,
            skin_included=False, private_included=False)
        self.dialog.ok.side_effect = RuntimeError('ok dialog unavailable')
        inner = ScriptedShow([(201, 0)], [(201, 0)], [('confirm', 0)])
        def show(page):
            if [key for key, _ in page.actions] == ['ok']:
                raise RuntimeError('page unavailable')
            return inner(page)
        ui = NativeDialogs(Addon(), self.dialog, lambda _: None,
            create_provider=lambda: self.workflow, busy=self.busy.append,
            create_dialogs=CreateDialogs(Addon(), show))
        ui.create()
        self.workflow.execute.assert_called_once_with(self.preview)
        self.assertEqual(self.busy, [True, False])
        self.assertNotIn(Addon.strings[32732], str(self.dialog.ok.call_args_list))

    def test_genuine_create_failure_still_reports_the_failure_text(self):
        self.workflow.execute.side_effect = RuntimeError('private-token')
        self.run_ui([(201, 0)], [(201, 0)], [('confirm', 0)], [('cancel', 0)])
        self.workflow.execute.assert_called_once()
        self.dialog.ok.assert_called_once_with('Create Build', Addon.strings[32732])

class Control:
    def __init__(self): self.items = []; self.position = 0
    def setLabel(self, label): self.label = label
    def setVisible(self, visible): self.visible = visible
    def setText(self, text): self.text = text
    def reset(self): self.items = []
    def addItems(self, items): self.items.extend(items)
    def selectItem(self, position): self.position = position
    def getSelectedPosition(self): return self.position
    def controlLeft(self, other): self.left = other
    def controlRight(self, other): self.right = other
    def controlUp(self, other): self.up = other
    def controlDown(self, other): self.down = other


class ListItem:
    def __init__(self, label, label2):
        self.label, self.label2 = label, label2
        self.properties, self.selected = {}, False
    def setProperty(self, key, value): self.properties[key] = value
    def setLabel2(self, label): self.label2 = label
    def select(self, selected): self.selected = selected


class WindowBase:
    def __new__(cls, *args, **kwargs):
        w = super().__new__(cls)
        w.arguments = args
        w.controls = {i: Control() for i in (10, 100, 110, 120, 121, 201, 202, 203, 204)}
        w.closed = 0
        w.properties = {}
        return w
    def getControl(self, ident):
        # Kodi 21.3 Window::GetControlById has no scrollbar wrapper.
        if ident in (120, 121):
            raise RuntimeError('Unknown control type for python')
        return self.controls[ident]
    def setProperty(self, key, value): self.properties[key] = value
    def setFocusId(self, ident): self.focus = ident
    def getFocusId(self): return self.focus
    def close(self): self.closed += 1


class KodiBindingTests(unittest.TestCase):
    def window(self, page):
        w = create_window_type(WindowBase, ListItem)(page=page, text=Addon().getLocalizedString)
        w.onInit()
        return w

    def toggle_page(self):
        return CreatePage('Add-ons', [SettingsRow('one', ''), SettingsRow('skin', '')],
            [('ok', 'OK'), ('all', 'Select All'), ('none', 'Deselect All'), ('cancel', 'Cancel')], selected={0})

    def test_kodi21_main_initializes_all_routes_and_only_close_without_scrollbar_wrappers(self):
        labels = [Addon.strings[i] for i in range(32100, 32106)]
        p = CreatePage('Build Manager', [SettingsRow(label, '') for label in labels],
                       [('cancel', 'Close')])
        w = self.window(p)
        self.assertEqual(w.getControl(10).label, 'Build Manager')
        self.assertEqual([item.label for item in w.getControl(100).items], labels)
        visible = [w.getControl(i) for i in range(201, 205) if w.getControl(i).visible]
        self.assertEqual([button.label for button in visible], ['Close'])
        self.assertEqual(w.getFocusId(), 100)
        w.onClick(201)
        self.assertEqual((p.result, w.closed), ('cancel', 1))

    def test_status_initialization_text_is_inert_and_buttons_have_requested_order(self):
        pages = []
        CreateDialogs(Addon(), show=lambda p: pages.append(p) or 'cancel').status('all diagnostics')
        p = pages[0]
        w = self.window(p)
        self.assertEqual(w.getControl(110).text, 'all diagnostics')
        self.assertFalse(w.getControl(100).visible)
        self.assertEqual([w.getControl(i).label for i in range(201, 205)
                          if w.getControl(i).visible], ['Check Again', 'Back'])
        self.assertNotIn('bm.native_close', w.properties)
        self.assertEqual(w.getFocusId(), 201)
        for ident in (100, 110, 121, 203, 204):
            w.onClick(ident)
            self.assertEqual((p.result, w.closed), ('cancel', 0))
        w.onClick(201)
        w.onClick(201)  # a queued duplicate cannot produce a second refresh
        self.assertEqual((p.result, w.closed), ('check_again', 1))

    def test_status_action_back_and_escape_keep_cancellation_result(self):
        for action in (10, 92, None):
            pages = []
            CreateDialogs(Addon(), show=lambda p: pages.append(p) or 'cancel').status('details')
            w = self.window(pages[0])
            if action is None:
                w.onClick(202)  # explicit action-pane Back
            else:
                w.onAction(SimpleNamespace(getId=lambda: action))
            self.assertEqual((w.page.result, w.closed), ('cancel', 1))

    def test_separate_confirmation_requires_fresh_affirmative_and_rejects_queued_events(self):
        from tests.test_install_workflow import plan
        from resources.lib.ui.plan_view import ReviewViewModel
        from resources.lib.build_library import LibraryEntry
        for leave in ('confirm', 'back', 'removed_header', 'escape', 'remote', 'dismiss'):
            with self.subTest(leave=leave):
                windows, waits, order = [], [], []
                def show(page):
                    w = self.window(page)
                    windows.append(w)
                    if len(windows) == 1:
                        order.append('review')
                        self.assertEqual(page.actions[0][0], 'apply')
                        w.onClick(201)
                        w.onClick(201)
                        self.assertEqual(w.closed, 1)
                    else:
                        order.append('confirmation')
                        self.assertEqual(waits, [200])  # review release settled before construction
                        self.assertEqual(w.getFocusId(), 202)
                        self.assertEqual(page.actions, (('confirm', 'Apply Build'), ('cancel', 'Back')))
                        self.assertEqual(page.rows, ())
                        self.assertFalse(hasattr(page, 'native_close'))
                        self.assertEqual(w.getControl(110).text, page.body)
                        windows[0].onClick(201)  # old queued event stays on old window
                        self.assertEqual(page.result, 'cancel')
                        if leave == 'confirm':
                            w.setFocusId(201)
                            w.onClick(201)  # independent second affirmative event
                        elif leave == 'back':
                            w.onClick(w.getFocusId())  # queued Select at safe default cancels
                        elif leave == 'removed_header':
                            w.onClick(205)  # removed header events are inert
                            self.assertEqual((page.result, w.closed), ('cancel', 0))
                            w.onAction(SimpleNamespace(getId=lambda: 92))
                        elif leave in ('escape', 'remote'):
                            w.onAction(SimpleNamespace(getId=lambda: 10 if leave == 'escape' else 92))
                        else:
                            w.close()  # direct dismissal retains the default cancel result
                            return page.result
                        w.onClick(201)  # duplicate or queued Apply after terminal event is ignored
                        self.assertEqual(w.closed, 1)
                    return page.result
                entry = LibraryEntry('a'*64, 'internal', '1.0.0', 'Friendly Build', ('desk',))
                ui = NativeDialogs(Addon(), Mock(), waits.append,
                                   create_dialogs=CreateDialogs(Addon(), show))
                self.assertEqual(ui.confirm_install(entry, 'desk', ReviewViewModel.from_plan(plan())),
                                 leave == 'confirm')
                self.assertEqual(order, ['review', 'confirmation'])
                self.assertEqual(waits, [200, 200])

    def test_repair_review_and_readonly_dismissal_fence_queued_apply(self):
        from tests.test_update_repair_workflow import _summary, _changes_model, _blocked_model
        for kind in ('review', 'blocked', 'healthy'):
            for leave in ('back', 'removed_header', 'escape', 'remote'):
                with self.subTest(kind=kind, leave=leave):
                    def show(page):
                        w = self.window(page)
                        self.assertFalse(hasattr(page, 'native_close'))
                        self.assertFalse(w.getControl(100).visible)
                        self.assertTrue(w.getControl(110).visible)
                        if leave == 'back':
                            w.onClick(202 if kind == 'review' else 201)
                        elif leave == 'removed_header':
                            w.onClick(205)  # removed header events are inert
                            self.assertEqual((page.result, w.closed), ('cancel', 0))
                            w.onAction(SimpleNamespace(getId=lambda: 92))
                        else:
                            w.onAction(SimpleNamespace(getId=lambda: 10 if leave == 'escape' else 92))
                        w.onClick(201)
                        # The healthy page's one button is an explicit OK; Back/Escape/remote never are.
                        explicit_ok = kind == 'healthy' and leave == 'back'
                        self.assertEqual((page.result, w.closed), ('ok' if explicit_ok else 'cancel', 1))
                        return page.result
                    dialog = Mock()
                    ui = NativeDialogs(Addon(), dialog, lambda ms: None,
                                       create_dialogs=CreateDialogs(Addon(), show))
                    if kind == 'review':
                        self.assertFalse(ui.repair_approve(_summary(), _changes_model()))
                    elif kind == 'blocked':
                        ui.repair_show(_blocked_model())
                    else:
                        ui.repair_show_healthy(_changes_model())
                    dialog.yesno.assert_not_called()

    def test_confirmation_only_accepts_its_own_result_and_retains_long_content(self):
        body = 'WARNING\n' + 'Long build and change information ' * 500
        for result in ('apply', 'cancel', None, False, 0, 'confirm'):
            pages = []
            def show(page):
                pages.append(page)
                return result
            self.assertEqual(CreateDialogs(Addon(), show).confirmation(body), result == 'confirm')
            self.assertEqual(pages[0].body, body)
            self.assertEqual(pages[0].focus, 202)
            self.assertFalse(hasattr(pages[0], 'native_close'))

    def test_each_confirmation_variant_cancels_and_fences_queued_events(self):
        for title, affirmative in ((32805, 32807), (32100, 32717), (32906, 32905)):
            for leave in ('back', 'removed_header', 'escape', 'remote', 'confirm'):
                with self.subTest(title=title, leave=leave):
                    def show(page):
                        w = self.window(page)
                        self.assertEqual(w.getFocusId(), 202)
                        self.assertFalse(w.getControl(100).visible)
                        self.assertEqual(w.getControl(110).text, 'original warning/details')
                        if leave == 'back':
                            w.onClick(202)
                        elif leave == 'removed_header':
                            w.onClick(205)  # removed header events are inert
                            self.assertEqual((page.result, w.closed), ('cancel', 0))
                            w.onAction(SimpleNamespace(getId=lambda: 92))
                        elif leave in ('escape', 'remote'):
                            w.onAction(SimpleNamespace(getId=lambda: 10 if leave == 'escape' else 92))
                        else:
                            w.setFocusId(201)
                            w.onClick(201)
                        w.onClick(201)
                        w.onClick(201)
                        self.assertEqual(w.closed, 1)
                        return page.result
                    self.assertEqual(CreateDialogs(Addon(), show).confirmation('original warning/details',
                                     title_id=title, affirmative_id=affirmative), leave == 'confirm')

    def test_information_back_help_and_escape_never_accept_apply(self):
        actions = (('apply', 'Apply Build'), ('cancel', 'Back'), ('help', 'Help'))
        for control, expected in ((202, 'cancel'), (203, 'help')):
            pages = []
            CreateDialogs(Addon(), lambda p: pages.append(p) or 'cancel').information(
                'Install Build', 'complete review', actions, focus=202)
            p = pages[0]
            w = self.window(p)
            self.assertFalse(w.getControl(100).visible)
            self.assertTrue(w.getControl(110).visible)
            self.assertEqual(w.getFocusId(), 202)
            self.assertNotIn('bm.native_close', w.properties)
            w.onClick(110)
            w.onClick(121)
            self.assertEqual(w.closed, 0)
            w.onClick(control)
            self.assertEqual(p.result, expected)
            w.onClick(201)  # queued Apply after Back/Help is ignored
            self.assertEqual(p.result, expected)
        for action in (10, 92):
            p = CreatePage('Install Build', body='details', actions=actions, focus=202)
            w = self.window(p)
            w.onAction(SimpleNamespace(getId=lambda: action))
            w.onClick(201)
            self.assertEqual((p.result, w.closed), ('cancel', 1))

    def test_status_explicit_back_closes_without_accepting_refresh(self):
        show = ScriptedShow([(202, 0)])
        self.assertEqual(CreateDialogs(Addon(), show).status('all details'), 'cancel')
        p = show.pages[0]
        w = self.window(p)
        w.onClick(202)
        w.onClick(201)
        self.assertEqual((p.result, w.closed), ('cancel', 1))

    def test_help_uses_all_ten_ordinary_rows_and_restores_topic_position(self):
        from resources.lib.ui.help_content import SECTIONS
        topics = [Addon.strings[s.title_id] for s in SECTIONS]
        seen = []
        def show(page):
            w = self.window(page)
            seen.append(w)
            self.assertEqual([i.label for i in w.items], topics)
            self.assertTrue(all(i.properties['bm.toggle'] == 'false' and not i.selected
                                for i in w.items))
            if len(seen) == 1:
                w.getControl(100).selectItem(7)
                w.onClick(100)
            else:
                self.assertEqual(w.getControl(100).getSelectedPosition(), 7)
                w.onAction(SimpleNamespace(getId=lambda: 92))
            return page.result
        dialog = Mock()
        ui = NativeDialogs(Addon(), dialog, lambda ms: None,
                           main_select=CreateDialogs(Addon(), show=show).main)
        ui.help()
        dialog.textviewer.assert_called_once_with(Addon.strings[SECTIONS[7].title_id],
                                                  Addon.strings[SECTIONS[7].body_id])
        self.assertEqual(len(seen), 2)

    def test_individual_and_bulk_actions_immediately_refresh_visible_items(self):
        w = self.window(self.toggle_page())
        def values(): return [(i.label2, i.selected) for i in w.items]
        self.assertEqual(values(), [('', True), ('', False)])
        w.getControl(100).selectItem(1)
        w.onClick(100)
        self.assertEqual(values(), [('', True), ('', True)])
        w.onClick(203)
        self.assertEqual(values(), [('', False), ('', False)])
        w.onClick(202)
        self.assertEqual(values(), [('', True), ('', True)])
        self.assertEqual(w.closed, 0)
        w.onClick(201)
        self.assertEqual(w.page.result, 'ok')
        self.assertEqual(w.closed, 1)

    def test_private_toggle_uses_visual_state_while_regular_values_stay_text(self):
        for selected in (False, True):
            page = CreatePage('Create', [SettingsRow('Name', 'Example'),
                SettingsRow('Private', '', toggle=selected)], [('cancel', 'Cancel')])
            w = self.window(page)
            self.assertEqual(w.items[0].properties['bm.toggle'], 'false')
            self.assertEqual(w.items[1].properties['bm.toggle'], 'true')
            self.assertEqual(w.items[1].selected, selected)
            self.assertEqual(w.items[1].label2, '')
            self.assertEqual(w.items[0].label2, 'Example')

    def test_bulk_clear_keeps_off_checkboxes_visible_and_cancel_discards_edits(self):
        p = self.toggle_page()
        original = set(p.selected)
        w = self.window(p)
        w.onClick(203)
        self.assertTrue(all(i.properties['bm.toggle'] == 'true' and not i.selected for i in w.items))
        w.onClick(204)
        self.assertEqual(p.result, 'cancel')
        self.assertEqual(original, {0})

    def test_action_buttons_have_no_python_icon_properties(self):
        p = CreatePage('Create', [], [('apply', 'Apply'), ('cancel', 'Cancel'), ('help', 'Help')])
        w = self.window(p)
        self.assertFalse(any('icon' in key for key in w.properties))
        self.assertEqual([w.getControl(i).label for i in (201, 202, 203)], ['Apply', 'Cancel', 'Help'])

    def test_review_scrollbar_click_does_not_require_list_items(self):
        p = CreatePage('Review', actions=[('create', 'Create'), ('cancel', 'Cancel'), ('help', 'Help')],
                       body='details', focus=121)
        w = self.window(p)
        w.onClick(121)
        self.assertEqual(w.closed, 0)
        self.assertEqual(p.result, 'cancel')

    def test_terminal_click_ignores_duplicate_and_queued_events(self):
        p = CreatePage('Review', actions=[('create', 'Create'), ('cancel', 'Cancel')], body='details', focus=201)
        w = self.window(p)
        w.onClick(201); w.onClick(201); w.onClick(202)
        w.onAction(SimpleNamespace(getId=lambda: 92))
        self.assertEqual((p.result, w.closed), ('create', 1))

    def test_back_escape_discard_unaccepted_selection(self):
        for action in (10, 92):
            w = self.window(self.toggle_page())
            w.onClick(203)
            w.onAction(SimpleNamespace(getId=lambda: action))
            self.assertEqual((w.page.result, w.closed), ('cancel', 1))

    def test_review_text_is_visible_with_wrapped_action_navigation(self):
        p = CreatePage('Review', actions=[('create', 'Create'), ('cancel', 'Cancel'), ('help', 'Help')], body='all details', focus=201)
        w = self.window(p)
        self.assertFalse(w.getControl(100).visible)
        self.assertTrue(w.getControl(110).visible)
        self.assertEqual(w.getControl(110).text, 'all details')
        self.assertFalse(w.getControl(204).visible)
        self.assertIs(w.getControl(201).up, w.getControl(203))
        self.assertIs(w.getControl(203).down, w.getControl(201))

    def test_settings_navigation_and_focus_restoration(self):
        p = CreatePage('Create', [SettingsRow('name', 'entered')], [('apply', 'Apply'), ('cancel', 'Cancel'), ('help', 'Help')], position=0)
        w = self.window(p)
        self.assertEqual(w.getFocusId(), 100)
        self.assertTrue(w.getControl(100).visible)
        self.assertFalse(w.getControl(110).visible)
        w.onClick(100)
        self.assertEqual((p.result, p.focus, p.position), (0, 100, 0))

    def test_review_can_restore_scrollbar_focus_without_a_python_wrapper(self):
        p = CreatePage('Review', actions=[('create', 'Create'), ('cancel', 'Cancel'), ('help', 'Help')],
                       body='details', focus=121)
        w = self.window(p)
        self.assertEqual(w.getFocusId(), 121)
        w.onAction(SimpleNamespace(getId=lambda: 92))
        self.assertEqual((p.result, p.focus, w.closed), ('cancel', 121, 1))

    def test_main_row_selection_and_back_with_kodi21_control_types(self):
        for back in (10, 92):
            p = CreatePage('Build Manager', [SettingsRow(str(i), '') for i in range(6)],
                           [('cancel', 'Close')], position=4)
            w = self.window(p)
            self.assertEqual(w.getControl(100).getSelectedPosition(), 4)
            w.onAction(SimpleNamespace(getId=lambda: back))
            self.assertEqual((p.result, w.closed), ('cancel', 1))
        p = CreatePage('Build Manager', [SettingsRow(str(i), '') for i in range(6)],
                       [('cancel', 'Close')])
        w = self.window(p)
        w.getControl(100).selectItem(5)
        w.onClick(100)
        self.assertEqual((p.result, w.closed), (5, 1))

    def test_default_main_close_exits_without_dispatching_a_workflow(self):
        windows = []
        class Base(WindowBase):
            def doModal(self):
                windows.append(self)
                self.onInit()
                self.onClick(201)
        provider = Mock(side_effect=AssertionError('must not dispatch'))
        gui = SimpleNamespace(WindowXMLDialog=Base, ListItem=ListItem)
        with patch.dict(sys.modules, xbmcgui=gui):
            NativeDialogs(Addon(), Mock(), lambda _: None, create_provider=provider,
                          install_provider=provider, repair_provider=provider).run()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].getControl(201).label, 'Close')
        self.assertEqual([row.label for row in windows[0].page.rows],
            ['Create Build', 'Install Build', 'Update / Repair Build', 'Build Status',
             'Settings', 'Help / Information', 'Export Build', 'Import Build'])
        provider.assert_not_called()

    def test_lazy_kodi_construction_uses_supported_xml_fallback_and_resolution(self):
        captures = []
        class Base(WindowBase):
            def doModal(self):
                captures.append(self)
                self.onInit()
                self.onClick(201)
        gui = SimpleNamespace(WindowXMLDialog=Base, ListItem=ListItem)
        with patch.dict(sys.modules, xbmcgui=gui):
            self.assertEqual(CreateDialogs(Addon()).main('Build Manager', ['Create Build'], 0), -1)
        self.assertEqual(captures[0].arguments,
            ('script-build-manager-create.xml', str(ROOT), 'Default', '1080i'))
        self.assertEqual(captures[0].getControl(201).label, 'Close')


class ReviewFocusTests(unittest.TestCase):
    """N2: Review remembers only visible action buttons between openings."""

    def reviews(self, steps):
        """Return the focus each Review page opened with, in order."""
        opened, queue = [], iter(steps)
        def show(page):
            opened.append(page.focus)
            focus, result = next(queue)
            page.focus = focus  # where D-pad focus was when the page closed
            return result
        ui = CreateDialogs(Addon(), show)
        for _ in steps:
            ui.review('plan body')
        return opened

    def test_back_from_text_focus_reopens_on_create(self):
        opened = self.reviews([(110, 'cancel'), (201, 'cancel')])
        self.assertEqual(opened[1], 201)

    def test_back_from_scrollbar_focus_reopens_on_create(self):
        opened = self.reviews([(121, 'cancel'), (201, 'cancel')])
        self.assertEqual(opened[1], 201)

    def test_visible_cancel_focus_is_preserved(self):
        opened = self.reviews([(202, 'cancel'), (201, 'cancel')])
        self.assertEqual(opened[1], 202)

    def test_help_round_trip_keeps_help_focus(self):
        opened = self.reviews([(203, 'help'), (203, 'cancel')])
        self.assertEqual(opened[1], 203)

    def test_focus_outside_the_visible_actions_resets_to_create(self):
        opened = self.reviews([(204, 'cancel'), (201, 'cancel')])
        self.assertEqual(opened[1], 201)

    def test_text_focus_after_a_preserved_action_does_not_persist(self):
        opened = self.reviews([(202, 'cancel'), (110, 'cancel'), (201, 'cancel')])
        self.assertEqual(opened[1], 202)
        self.assertEqual(opened[2], 201)


class XmlTests(unittest.TestCase):
    def resources(self):
        return sorted((ROOT / 'resources/skins').rglob('*.xml'))

    def contracts(self):
        import json
        return json.loads((ROOT / 'tests/fixtures/native_skin_contracts.json').read_text())

    def controls(self, path):
        """Declared IDs plus the pinned native include contracts (no GUI emulation)."""
        root = ET.parse(path)
        controls = {int(c.get('id')): c.get('type') for c in root.findall('.//control[@id]')}
        native = self.contracts().get(path.parent.parent.name, {}).get('includes', {})
        for call in root.findall('.//include'):
            name = call.get('content') or call.text
            self.assertIn(name, native, path)
            params = {p.get('name'): p.get('value', p.text) for p in call.findall('param')}
            for parameter, kind in native[name]['produces'].items():
                if parameter in params:
                    ident = int(params[parameter])
                    self.assertNotIn(ident, controls, path)
                    controls[ident] = kind
        return controls

    def test_skin_variants_and_required_kodi_controls(self):
        self.assertEqual({p.parent.parent.name for p in self.resources()},
                         {'Default', 'skin.estuary', 'skin.arctic.fuse.3'})
        required = {10: 'label', 100: 'list', 110: 'textbox', 120: 'scrollbar', 121: 'scrollbar',
                    201: 'button', 202: 'button', 203: 'button', 204: 'button'}
        for path in self.resources():
            self.assertEqual(path.parent.name, '1080i')
            controls = self.controls(path)
            self.assertEqual({i: controls[i] for i in required}, required)
            root = ET.parse(path)
            self.assertEqual(root.findtext('.//control[@id="100"]/pagecontrol'), '120')
            self.assertEqual(root.findtext('.//control[@id="110"]/pagecontrol'), '121')
            self.assertEqual(root.findtext('.//control[@id="110"]/autoscroll'), 'false')
            self.assertFalse(root.findall('.//onload'))

    def test_all_skin_frames_omit_header_close_controls(self):
        for path in self.resources():
            with self.subTest(skin=path.parent.parent.name):
                root = ET.parse(path)
                self.assertNotIn(205, self.controls(path))
                self.assertNotIn('bm.native_close', path.read_text())
                names = {n.get('content') or n.text for n in root.findall('.//include')}
                self.assertFalse({'Part_CloseButton', 'DialogBackgroundCommons'} & names)
                self.assertFalse(root.findall('.//control[@type="radiobutton"]'))
                self.assertFalse(root.findall('.//texturefocus[.="dialogs/close.png"]'))
                buttons = root.findall('.//control[@type="button"]')
                for button in buttons:
                    # Only action-pane buttons and Estuary's invisible outside-click
                    # dismissal / inside-click shield may remain; no header action.
                    if button.get('id') not in ('201', '202', '203', '204'):
                        self.assertEqual(path.parent.parent.name, 'skin.estuary')
                        self.assertEqual(button.findtext('texturefocus'), '')
                        self.assertEqual(button.findtext('texturenofocus'), '')
                        self.assertIn(button.findtext('onclick'), ('Action(close)', 'noop'))

    def test_estuary_retains_pinned_native_frame_without_implicit_close(self):
        import hashlib
        import json
        path = ROOT / 'resources/skins/skin.estuary/1080i/script-build-manager-create.xml'
        frame = ET.parse(path).find('./controls/control')
        nodes = frame.findall('control')[:3]
        def semantic(node):
            return [node.tag, sorted(node.attrib.items()), (node.text or '').strip(),
                    [semantic(child) for child in node]]
        digest = hashlib.sha256(json.dumps([semantic(n) for n in nodes],
                               separators=(',', ':')).encode()).hexdigest()
        contract = self.contracts()['skin.estuary']['headerless_background']
        self.assertEqual(digest, contract['projection_sha256'])
        self.assertEqual(contract['omitted_header_controls'], 2)
        self.assertEqual(frame.findtext('.//control[@id="10"]/font'), 'font32_title')

    def test_native_mappings_use_the_skin_definitions(self):
        contracts = self.contracts()
        af3 = ET.parse(ROOT / 'resources/skins/skin.arctic.fuse.3/1080i/script-build-manager-create.xml')
        names = {n.get('content') or n.text for n in af3.findall('.//include')}
        self.assertLessEqual({'Part_Background_Panel', 'Dimension_DialogHugeMenu', 'Part_List_Highlight',
            'Part_List_Checkmark', 'Button_Control', 'Part_Scrollbar_Max'}, names)
        self.assertEqual(contracts['skin.arctic.fuse.3']['revision'], '660a05c35546718e90a88be7798bb0a92632abce')
        for row in contracts.values():
            for contract in row['includes'].values():
                self.assertRegex(contract['source_sha256'], r'^[0-9a-f]{64}$')
        estuary = ET.parse(ROOT / 'resources/skins/skin.estuary/1080i/script-build-manager-create.xml')
        names = {n.get('content') or n.text for n in estuary.findall('.//include')}
        self.assertLessEqual({'DefaultDialogButton'}, names)
        self.assertEqual(contracts['skin.estuary']['revision'], '21.3-Omega')
        self.assertTrue(estuary.findall('.//texture[.="lists/focus.png"]'))
        self.assertTrue(estuary.findall('.//texture[.="buttons/radio-button-on.png"]'))
        self.assertTrue(estuary.findall('.//texture[.="buttons/radio-button-off.png"]'))

    def test_fields_and_toggle_labels_have_separate_space_and_scroll(self):
        for path in self.resources():
            root = ET.parse(path)
            layout = root.find('.//control[@id="100"]/focusedlayout')
            labels = layout.findall('./control[@type="label"]')
            self.assertEqual([n.findtext('label') for n in labels],
                ['$INFO[ListItem.Label]', '$INFO[ListItem.Label]', '$INFO[ListItem.Label2]'])
            self.assertEqual(labels[0].findtext('right'), '52%')
            self.assertEqual(labels[2].findtext('left'), '52%')
            self.assertEqual(labels[2].findtext('align'), 'right')
            self.assertTrue(all(n.findtext('scroll') == 'true' for n in labels))
            self.assertEqual(labels[1].findtext('visible'), 'String.IsEqual(ListItem.Property(bm.toggle),true)')
            self.assertEqual(labels[2].findtext('visible'), '!String.IsEqual(ListItem.Property(bm.toggle),true)')
            self.assertGreaterEqual(int(layout.get('width')), 840)

    def test_scrollbars_and_horizontal_navigation_stay_in_xml(self):
        for path in self.resources():
            root = ET.parse(path)
            if path.parent.parent.name == 'skin.arctic.fuse.3':
                bars = root.findall('.//include[@content="Part_Scrollbar_Max"]')
            else:
                bars = [root.find('.//control[@id="%s"]' % i) for i in (120, 121)]
            self.assertEqual([n.findtext('visible') for n in bars],
                             ['Control.IsVisible(100)', 'Control.IsVisible(110)'])
            # Body pages: buttons reach the text, text reaches the scrollbar, scrollbar returns to buttons.
            self.assertEqual(bars[1].findtext('onleft'), '110')
            self.assertEqual(bars[1].findtext('onright'), '201')
            self.assertEqual(root.find('.//control[@id="110"]').findtext('onright'), '121')
            self.assertTrue(all(n.findtext('showonepage') == 'true' or
                n.findtext('param[@name="showonepage"]') == 'true' for n in bars))
            if path.parent.parent.name == 'skin.estuary':
                actions = [root.find('.//control[@id="9000"]')]
            elif path.parent.parent.name == 'skin.arctic.fuse.3':
                actions = root.findall('.//include[@content="Button_Control"]')
            else:
                actions = [root.find('.//control[@id="%s"]' % i) for i in range(201, 205)]
            for action in actions:
                expected = {'onleft': '110', 'onright': '121'}
                for direction in ('onleft', 'onright'):
                    self.assertEqual([(n.get('condition'), n.text) for n in action.findall(direction)],
                        [('Control.IsVisible(110)', expected[direction]), ('!Control.IsVisible(110)', '100')])

    def test_shared_buttons_are_centered_single_line_without_overlay_or_icons(self):
        for skin, include in (('skin.arctic.fuse.3', 'Button_Control'), ('skin.estuary', 'DefaultDialogButton')):
            root = ET.parse(ROOT / 'resources/skins' / skin / '1080i/script-build-manager-create.xml')
            buttons = root.findall('.//include[@content="%s"]' % include)
            self.assertEqual([n.findtext('param[@name="id"]') for n in buttons], ['201', '202', '203', '204'])
            if skin == 'skin.arctic.fuse.3':
                self.assertFalse(root.findall('.//include[@content="Button_Label"]'))
                self.assertFalse(root.findall('.//include[@content="Button_Dialog"]'))
                for n in buttons:
                    self.assertEqual(n.findtext('align'), 'center')
                    self.assertEqual(n.findtext('aligny'), 'center')
                    self.assertEqual(n.findtext('font'), 'font_mini_bold')
                    self.assertEqual(n.findtext('textoffsetx'), '0')
                    self.assertEqual(n.findtext('textoffsety'), '0')
                    self.assertEqual(n.findtext('wrapmultiline'), 'false')
                    self.assertEqual(n.findtext('textcolor'), 'dialog_fg_70')
                    self.assertEqual(n.findtext('focusedcolor'), '$VAR[ColorSelected]')
                    self.assertIsNone(n.find('param[@name="icon"]'))
                    self.assertIsNone(n.find('param[@name="label"]'))
                self.assertNotIn('$INFO[Control.GetLabel', Path(ROOT / 'resources/skins' / skin / '1080i/script-build-manager-create.xml').read_text())
            else:
                self.assertEqual(self.contracts()[skin]['button_defaults']['aligny'], 'center')
                self.assertTrue(all(n.findtext('param[@name="wrapmultiline"]') == 'false' for n in buttons))
        fallback = ET.parse(ROOT / 'resources/skins/Default/1080i/script-build-manager-create.xml')
        for ident in range(201, 205):
            button = fallback.find('.//control[@id="%s"]' % ident)
            self.assertEqual(button.findtext('align'), 'center')
            self.assertEqual(button.findtext('aligny'), 'center')
            self.assertEqual(button.findtext('wrapmultiline'), 'false')

    def test_confirmation_reuses_tall_frame_with_wrapping_and_scrollbar(self):
        geometry = self.contracts()['skin.arctic.fuse.3']['confirmation_geometry']
        self.assertEqual((geometry['frame_width'], geometry['frame_height_1080i']), (1280, 880))
        self.assertGreater(geometry['frame_height_1080i'], geometry['native_confirm_frame_height'])
        self.assertEqual((geometry['textbox_width'], geometry['textbox_height']), (800, 618))
        for path in self.resources():
            tree = ET.parse(path)
            box = tree.find('.//control[@id="110"]')
            self.assertEqual(box.findtext('pagecontrol'), '121')
            self.assertEqual(box.findtext('autoscroll'), 'false')
            self.assertIsNone(box.find('scroll'))  # normal textbox wrapping, not a scrolling label
            self.assertIsNone(box.find('singleline'))
        af3 = ET.parse(ROOT / 'resources/skins/skin.arctic.fuse.3/1080i/script-build-manager-create.xml')
        self.assertTrue(af3.findall('.//include[.="Dimension_DialogHugeMenu"]'))
        self.assertEqual(af3.findtext('.//control[@id="110"]/font'), 'font_main_plot')

    def test_fallback_is_self_contained_and_toggle_states_are_distinct(self):
        import struct
        path = ROOT / 'resources/skins/Default/1080i/script-build-manager-create.xml'
        root = ET.parse(path)
        self.assertFalse(root.findall('.//include'))
        text = path.read_text()
        self.assertNotIn('$VAR[', text)
        self.assertNotIn('special://skin/', text)
        for node in root.findall('.//texture') + root.findall('.//texturefocus') + root.findall('.//texturenofocus'):
            asset = path.parent.parent / 'media' / node.text
            content = asset.read_bytes()
            self.assertTrue(content.startswith(b'\x89PNG\r\n\x1a\n'), asset)
            width, height = struct.unpack('>II', content[16:24])
            self.assertGreater(width, 0); self.assertGreater(height, 0)
        media = path.parent.parent / 'media'
        self.assertNotEqual((media/'bm-check-on.png').read_bytes(), (media/'bm-check-off.png').read_bytes())
        self.assertTrue(root.findall('.//texturesliderbarfocus'))
        self.assertTrue(root.findall('.//texturefocus'))

    def test_all_strings_remain_localized(self):
        for identifier in range(32740, 32749): self.assertIn(identifier, Addon.strings)
        self.assertEqual(Addon.strings[32441], 'Close')
