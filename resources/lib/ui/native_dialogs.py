"""Skin-owned dialogs. Create uses an injected confirmed workflow; Status and
Review Changes retain their read-only providers."""
from resources.lib.create_workflow import CreateCancelled, LocalCaptureDecision
from resources.lib.ui.progress import create_progress_handler
from resources.lib.ui.controller import ROUTES, TITLE_IDS, CONTEXT_HELP, Route
from resources.lib.ui.help_content import SECTIONS
from resources.lib.ui.models import PageModel, Semantic, SEMANTIC_LABELS
from resources.lib.ui.plan_view import CHOICE_LABEL, ReviewViewModel, S_CONFIRMATION_SUMMARY
from resources.lib.ui.plan_view import Text as PlanText
from resources.lib.ui import recovery_view as recovery
from resources.lib.ui import repair_view as repair
from resources.lib.ui.status_view import (
    S_CHECKED_AT, S_ROW, StatusViewModel,
)
from resources.lib.failure_catalog import safe_addon_id, safe_version
from resources.lib.failure_diagnostics import call, emit
from resources.lib.plan_model import PlanState
S_RESTART_PENDING = 32810    # "Kodi must be fully closed and reopened to continue this operation."

class _AlreadyRunning:
    string_id = 32927


class NativeDialogs:
    def __init__(self, addon, dialog, settle, status_provider=None, create_provider=None, busy=None, install_provider=None, repair_provider=None, create_dialogs=None, main_select=None,
                 restart_service=None, result_recorder=None, progress=None, transfer_provider=None,
                 recovery_provider=None):
        self.addon = addon
        self.dialog = dialog
        self.settle = settle
        self.status_provider = status_provider
        self.create_provider = create_provider
        self.busy = busy
        self.progress = progress      # native modal progress (ui.progress.ModalProgress); preferred over ``busy``
        self._operation_title = 32101
        self.install_provider = install_provider
        self.repair_provider = repair_provider
        self.transfer_provider = transfer_provider      # callable -> build_transfer.TransferService
        self.recovery_provider = recovery_provider      # callable -> replacement_recovery.ReplacementRecovery (D-054)
        self.main_select = main_select
        self.create_dialogs = create_dialogs
        self.main_selection = 0
        self.help_selection = 0
        self.restart_service = restart_service      # injected: capability() / capture() / request()
        self.result_recorder = result_recorder      # injected: reserve / settle / release / present
        self._reservation = None      # reserved before execution; settled by record_terminal_result
        self._inflight = None         # the settled, pending result its own dialog will present
        self._persist_failed = False

    def text(self, identifier):
        return self.addon.getLocalizedString(identifier)

    def select(self, heading, labels, preselect):
        selected = self.dialog.select(heading, labels, preselect=preselect)
        # Let the closing native dialog consume key/mouse release before
        # opening another one; otherwise an event can reach the new dialog.
        self.settle(200)
        return selected

    def viewer(self, heading, body):
        self.dialog.textviewer(heading, body)
        self.settle(200)

    def detail(self, section):
        item = SECTIONS[section]
        model = PageModel(item.title_id, item.body_id)
        self.viewer(self.text(model.title_id), self.text(model.body_id))

    def navigation(self, heading, labels, preselect):
        """Ordinary action rows shared by Main and Help; no selection marks."""
        if self.main_select is None:
            from resources.lib.ui.create_dialogs import CreateDialogs
            self.main_select = CreateDialogs(self.addon).main
        selected = self.main_select(heading, labels, preselect=preselect)
        self.settle(200)
        return selected

    def help(self):
        while True:
            selected = self.navigation(self.text(32105),
                [self.text(s.title_id) for s in SECTIONS], preselect=self.help_selection)
            if not 0 <= selected < len(SECTIONS):
                return
            self.help_selection = selected
            self.detail(selected)

    def foundation(self, route):
        index = ROUTES.index(route)
        model = PageModel(TITLE_IDS[index], 32120 + index, Semantic.UNAVAILABLE)
        # A native choice menu exposes contextual Help without a mutation prompt.
        heading = self.text(model.title_id) + ' — ' + self.text(SEMANTIC_LABELS[model.semantic])
        selection = 0
        while True:
            selected = self.select(heading,
                [self.text(32150), self.text(32113), self.text(32112)], preselect=selection)
            if selected == 0:
                self.viewer(self.text(model.title_id), self.text(model.body_id))
            elif selected == 2:
                self.detail(CONTEXT_HELP[route])
            else:
                return
            selection = selected

    def render(self, text):
        """Localized text with its constrained arguments; never raises."""
        template = self.text(text.string_id)
        args = ([text.name] if text.name else []) + list(getattr(text, 'versions', ())) + [self.text(r) for r in text.refs]
        if text.count >= 0:
            args.append(text.count)
        if not args:
            return template
        try:
            return template % tuple(args)
        except (TypeError, ValueError):
            return template

    def row_text(self, row):
        label, state = self.render(row.label), self.render(row.state)
        try:
            return self.text(S_ROW) % (label, state)
        except (TypeError, ValueError):
            return label + ': ' + state

    def check_status(self):
        """One fresh read-only check; any failure becomes the not-checked view."""
        try:
            status = call('status.provider', self.status_provider)
        except Exception:
            return StatusViewModel.unavailable()
        try:
            return call('status.view_model', lambda: StatusViewModel.from_status(status, diagnostic=emit))
        except Exception:
            return StatusViewModel.unavailable()

    def status_body(self, model):
        """Render the existing safe summaries and every available detail inline."""
        return '\n\n'.join('\n'.join([self.row_text(row)] +
            [self.render(line) for line in row.detail]) for row in model.rows)

    def status(self):
        if self.create_dialogs is None:
            from resources.lib.ui.create_dialogs import CreateDialogs
            self.create_dialogs = CreateDialogs(self.addon)
        model = self.check_status()
        offer = self.recovery_offer()
        while True:
            body = self.status_body(model)
            if offer is not None:
                hint = recovery.S_CONTINUE_HINT if getattr(offer, 'continue_install', False) else recovery.S_STATUS_HINT
                body = body + '\n\n' + self.text(hint)
            action = self.create_dialogs.status(body, recover=offer is not None)
            self.settle(200)
            if action == 'recover' and offer is not None:
                self.recover_replacement(offer)
            elif action != 'check_again':
                return
            model = self.check_status()
            offer = self.recovery_offer()

    # -- Recover (D-054): finish a replacement that did not complete ------------------------------------------

    def recovery_offer(self):
        """The recovery on offer, or None. A failure to find out is never an offer."""
        if self.recovery_provider is None:
            return None
        try:
            return call('status.recovery_offer', lambda: self.recovery_provider().offer())
        except Exception:
            return None

    def recovery_text(self, line):
        template = self.text(line.string_id)
        try:
            return template % line.args if line.args else template
        except (TypeError, ValueError):
            return template

    def recover_replacement(self, offer):
        """Say what will be restored and what may remain, then ask once more in a separate final modal.

        Back and Escape change nothing, at either step; only the final modal's explicit Restore proceeds. The
        coordinator re-proves the same transaction before it does anything, so a stale offer does nothing.
        """
        try:
            body = '\n\n'.join(self.recovery_text(line) for line in recovery.review_lines(offer))
        except Exception:
            self._present_ok(self.text(recovery.S_TITLE),
                             self.text(recovery.RESULT_TEXT[recovery.RecoveryOutcome.FAILED]))
            return
        continuing = getattr(offer, 'continue_install', False)
        action_id = recovery.S_CONTINUE if continuing else recovery.S_RESTORE
        title_id = recovery.S_CONTINUE if continuing else recovery.S_TITLE
        action, _focus = self.information(
            self.text(title_id), body,
            (('recover', self.text(action_id)), ('cancel', self.text(recovery.S_BACK))), focus=202)
        if action != 'recover':
            return
        confirmation = recovery.S_CONFIRM_BODY
        if continuing:
            confirmation = recovery.S_CONTINUE_CONFIRM
        elif getattr(offer, 'held', False):
            confirmation = recovery.S_HELD_CONFIRM
        confirmed = self.create_dialogs.confirmation(
            self.text(confirmation), title_id=title_id, affirmative_id=action_id)
        self.settle(200)
        if confirmed is not True:
            return
        previous, self._operation_title = self._operation_title, title_id
        try:
            service = self.recovery_provider()
            outcome = self.execute_install(lambda: service.recover(offer))
        except Exception:
            outcome = recovery.RecoveryOutcome.FAILED
        finally:
            self._operation_title = previous
        if not isinstance(outcome, recovery.RecoveryOutcome):
            outcome = recovery.RecoveryOutcome.FAILED
        self._present_ok(self.text(title_id), self.text(recovery.RESULT_TEXT[outcome]))

    # -- Review Changes (read-only) -------------------------------------------------------

    def check_plan(self, plan_provider, choices):
        """One fresh read-only plan; any failure becomes the not-checked view."""
        try:
            return ReviewViewModel.from_plan(plan_provider(dict(choices)))
        except Exception:
            return ReviewViewModel.unavailable()

    def review_body(self, model):
        parts = []
        for section in model.sections:
            if section.heading is not None:
                parts.append(self.render(section.heading))
            parts.extend('\u2022 ' + self.render(line) for line in section.lines)
            parts.append('')
        if model.check_time:
            parts.append(self.render(PlanText(S_CHECKED_AT, name=model.check_time)))
        return '\n'.join(parts).strip()

    def review(self, plan_provider):
        """Review Changes. It shows what would change and what is in the way, asks
        for any missing-package choice, and offers nothing that starts work: the
        page ends with the native viewer's own close action."""
        choices = {}
        while True:
            model = self.check_plan(plan_provider, choices)
            if not model.decisions or model.decisions[0].addon_id in choices:
                break           # nothing to decide, or a provider that ignores a choice already made
            prompt = model.decisions[0]
            selected = self.select(self.render(prompt.heading),
                [self.text(CHOICE_LABEL[c]) for c in prompt.choices], preselect=0)
            if not 0 <= selected < len(prompt.choices):
                return          # Back: nothing was decided and nothing was started
            choices[prompt.addon_id] = prompt.choices[selected]
        self.viewer(self.render(model.title), self.review_body(model))

    def create(self):
        from resources.lib.create_workflow import CreateValidationError
        try:
            workflow = self.create_provider()
            session = workflow.open(self.text(32703))
        except Exception as exc:
            self.dialog.ok(self.text(32100), self.text(exc.string_id if isinstance(exc, CreateValidationError) else 32722))
            return
        if self.create_dialogs is None:
            from resources.lib.ui.create_dialogs import CreateDialogs
            self.create_dialogs = CreateDialogs(self.addon)
        while True:
            choice = self.create_dialogs.edit(session)
            self.settle(200)
            if choice == 'cancel':
                return
            try:
                if choice in (0, 1, 2):
                    prior = (session.name, session.version, session.device_label)[choice]
                    value = self.dialog.input(self.text((32700, 32701, 32702)[choice]), defaultt=prior)
                    self.settle(200)
                    if not value:
                        continue
                    if choice == 0:
                        version = workflow.suggest_version(value)
                        session.name, session.version = value, version
                    elif choice == 1:
                        from resources.lib.create_workflow import version_tuple
                        version_tuple(value)
                        session.version = value
                    else:
                        from resources.lib.create_workflow import identity
                        identity(value)
                        session.device_label = value
                elif choice == 3:
                    indices = self.create_dialogs.addons(session)
                    self.settle(200)
                    session.choose(indices)
                elif choice == 4:
                    session.include_private = not session.include_private
                elif choice == 'help':
                    self.detail(CONTEXT_HELP[Route.CREATE])
                elif choice == 'apply':
                    preview = workflow.preview(session)
                    request = preview.request
                    roots, excluded, public_settings, public_files, private_settings, private_resources = preview.counts
                    body = '\n'.join([self.text(32700) + ': ' + request.build_name,
                        self.text(32701) + ': ' + request.build_version,
                        self.text(32702) + ': ' + request.device_label,
                        self.text(32711) % (roots, excluded),
                        self.text(32712 if request.include_active_skin else 32713),
                        self.text(32714) % (public_settings, public_files),
                        self.text(32715) % (private_settings, private_resources) if preview.private_enabled else self.text(32716)])
                    confirmation_body = body
                    body += '\n' + self.text(32705) + ': ' + self.text(32706 if preview.private_enabled else 32707)
                    body += '\n\n' + self.text(32719) + '\n' + (
                        '\n'.join(preview.excluded_labels) if preview.excluded_labels else self.text(32748))
                    while True:
                        action = self.create_dialogs.review(body)
                        self.settle(200)
                        if action == 'help':
                            self.detail(CONTEXT_HELP[Route.CREATE])
                        elif action == 'create':
                            confirmed = self.create_dialogs.confirmation(confirmation_body,
                                title_id=32100, affirmative_id=32717)
                            self.settle(200)
                            if not confirmed:
                                break
                            terminal = self.run_create(workflow, preview)
                            message = self.text(terminal.string_id)
                            if terminal.string_id in (32735, 32736):
                                message += '\n' + request.build_name + ' ' + request.build_version
                                message += '\n' + self.text(32737) % terminal.addon_count
                                message += '\n' + self.text(32712 if terminal.skin_included else 32713)
                                message += '\n' + self.text(32738 if terminal.private_included else 32739)
                                local_copies = getattr(terminal, 'local_copy_count', 0)
                                if local_copies:
                                    message += '\n' + self.text(32751) % local_copies
                                    repository_copies = getattr(terminal, 'repository_copy_count', 0)
                                    if repository_copies:
                                        message += '\n' + self.text(32941) % repository_copies
                                left_out = getattr(terminal, 'excluded_ids', ())
                                if left_out:
                                    message += '\n' + self.text(32933) % ', '.join(left_out)
                                self.present_completion(message)
                                self.offer_export(terminal.entry_id if hasattr(terminal, 'entry_id') else '',
                                                  request.build_name, request.build_version)
                            else:
                                failures = getattr(terminal, 'failures', ())
                                if failures:
                                    message += self.failure_lines(failures, getattr(terminal, 'failure_total', None))
                                    self.present_failure(message)
                                else:
                                    self.dialog.ok(self.text(32100), message)
                            self.settle(200)
                            return
                        else:
                            break
            except Exception as exc:
                self.dialog.ok(self.text(32100), self.text(exc.string_id if isinstance(exc, CreateValidationError) else 32732))
                self.settle(200)

    _FAILURE_TEXT = {'ORIGINAL_UNAVAILABLE': 32944, 'NOT_IN_OFFICIAL_INDEX': 32945, 'CONTENT_MISMATCH': 32946,
                     'INVALID_ARCHIVE': 32947, 'NETWORK': 32948, 'SOURCE_REFUSED': 32949,
                     'LOCAL_CAPTURE_REFUSED': 32950, 'LOCAL_COPY_NOT_APPROVED': 32951,
                     'PLATFORM_RESTRICTED': 32952, 'NOT_INSTALLED': 32953, 'METADATA_INVALID': 32954,
                     'EXCLUDED_REQUIRED': 32961, 'DEPENDENCY_CYCLE': 32962, 'APPLICATION_ROOT_REFUSED': 32963,
                     'BUILTIN_UNAVAILABLE': 32964, 'BUILTIN_INCOMPATIBLE': 32965}
    _FAILURE_LIMIT = 50           # the summary is a scrollable page; the workflow bounds the rows it carries

    def failure_lines(self, failures, total=None):
        """Per-add-on failure text for an incomplete capture: id, exact version, reason, exclusion statement.

        Everything shown is a validated identifier or a fixed, localized phrase; whatever the caller supplies is
        normalized again here. ``total`` is the true failure count: the overflow line reports ``total`` minus the rows
        actually listed, however many rows the caller bounded."""
        try:
            if not failures:
                return ''
            from resources.lib.failure_catalog import normalize_failure, safe_addon_id, safe_detail
            shown = tuple(failures[:self._FAILURE_LIMIT])
            lines = ['', self.text(32942)]
            for row in shown:
                addon_id, version, reason, _detail = normalize_failure(*row[:4])
                offer, graph, affected = row[4], row[5], tuple(safe_addon_id(a) for a in row[6])
                lines.append(self.text(32943) % (addon_id, version or '-',
                                                 self.text(self._FAILURE_TEXT.get(reason, 32955))))
                detail = safe_detail(_detail)
                if detail:
                    lines.append('  ' + detail[:1].upper() + detail[1:] + '.')
                if offer == 'unknown':
                    lines.append('  ' + self.text(32967))
                elif offer == 'eligible':
                    lines.append('  ' + self.text(32966))
                elif offer != 'presented':
                    lines.append('  ' + self.text(32960))
                elif graph == 'dependents':
                    lines.append('  ' + self.text(32957) % ', '.join(affected))
                elif graph == 'blocked':
                    lines.append('  ' + self.text(32958))
                elif graph == 'possible':
                    lines.append('  ' + self.text(32956))
            count = total if isinstance(total, int) and total >= len(shown) else len(failures)
            if count > len(shown):
                lines.append(self.text(32959) % (count - len(shown)))
            return '\n'.join(lines)
        except Exception:
            return ''       # the headline result already stands; never turn it into a different failure

    def present_failure(self, message):
        """Show a Create failure summary on the scrollable page; a long list never overflows the native OK dialog.

        If the page cannot open, the same text falls back to the OK dialog. Nothing here changes the result."""
        try:
            self.create_dialogs.information(self.text(32100), message, actions=(('ok', self.text(32744)),))
            return
        except Exception:
            pass
        self.dialog.ok(self.text(32100), message)

    def present_completion(self, message):
        """Show a completed Create's summary; presentation can never turn success into failure.

        The scrollable page keeps every identity line, including the D-033 disclosure, visible.
        If it cannot open, the same text falls back to the OK dialog. Nothing here re-runs Create
        or changes its saved result, and exceptions are not reported as a failed capture.
        """
        try:
            self.create_dialogs.information(self.text(32100), message,
                actions=(('ok', self.text(32744)),))
            return
        except Exception:
            pass
        try:
            self.dialog.ok(self.text(32100), message)
        except Exception:
            pass

    def run_create(self, workflow, preview):
        """Run Create inside the modal progress dialog; always closes it before returning."""
        if self.progress is None:
            try:
                self.busy_start(32100)
                workflow.confirm_local_capture = self.confirm_local_capture
                workflow.confirm_exclusion_only = self.confirm_exclusion_only
                workflow.confirm_exclusions = self.confirm_exclusions
                return workflow.execute(preview)
            finally:
                if self.busy:
                    self.busy(False)
        if not self.progress.begin(32100, 32920, cancellable=True):
            return _AlreadyRunning()       # another operation owns the modal; nothing ran
        try:
            workflow.confirm_local_capture = self.confirm_local_capture_visible
            workflow.confirm_exclusion_only = self.confirm_exclusion_only_visible
            workflow.confirm_exclusions = self.confirm_exclusions_visible
            return workflow.execute(preview, progress=create_progress_handler(self.progress, self.text),
                                    should_cancel=self.create_cancel_requested,
                                    begin_saving=self.progress.begin_saving)
        finally:
            self.progress.end()

    def create_cancel_requested(self):
        if self.progress.cancelled():
            self.progress.announce_cancelling()
            return True
        return False

    def confirm_local_capture_visible(self, candidates):
        """The D-033 consent must be answerable: close the progress dialog for it, then restore it."""
        self._refuse_if_cancel_pending()
        saved = self.progress.suspend()
        cancelled = False
        try:
            self._refuse_if_cancel_pending()        # a Cancel noticed while suspending wins before any dialog opens
            return self.confirm_local_capture(candidates)
        except CreateCancelled:
            cancelled = True          # never reopen the progress dialog just to close it again
            raise
        finally:
            if not cancelled:
                self.progress.resume(saved)

    def confirm_exclusion_only_visible(self, candidates):
        """Same visibility rules as the local-copy consent: progress hidden for the question, then restored."""
        self._refuse_if_cancel_pending()
        saved = self.progress.suspend()
        cancelled = False
        try:
            self._refuse_if_cancel_pending()
            return self.confirm_exclusion_only(candidates)
        except CreateCancelled:
            cancelled = True
            raise
        finally:
            if not cancelled:
                self.progress.resume(saved)

    def confirm_exclusions_visible(self, excluded_ids, dependent_ids):
        """Ask about dependent exclusions with progress hidden. A pending Cancel wins before the question is
        shown; a decline never reopens the progress dialog (the workflow then cancels Create)."""
        self._refuse_if_cancel_pending()
        saved = self.progress.suspend()
        confirmed = False
        try:
            self._refuse_if_cancel_pending()
            confirmed = self.confirm_exclusions(excluded_ids, dependent_ids)
            return confirmed
        finally:
            if confirmed:
                self.progress.resume(saved)

    def _refuse_if_cancel_pending(self):
        if self.progress.cancelled():
            self.progress.announce_cancelling()
            raise CreateCancelled()

    def confirm_local_capture(self, candidates):
        """D-033: explicit per-add-on consent. Returns only the (id, version) pairs approved."""
        approved, excluded = [], []
        for addon_id, version in candidates:
            # Cancel Build, Escape and remote Back all answer "cancel": the whole Create stops here and
            # no further consent is asked. Excluding leaves the package out; nothing is uninstalled.
            answer = self.create_dialogs.consent(self.text(32749) % (safe_addon_id(addon_id), safe_version(version)))
            self.settle(200)
            if answer == 'package':
                approved.append((addon_id, version))
            elif answer == 'exclude':
                excluded.append((addon_id, version))
            else:
                raise CreateCancelled()
        if excluded:
            return LocalCaptureDecision(tuple(approved), tuple(excluded))
        return tuple(approved)

    def confirm_exclusion_only(self, candidates):
        """D-045: platform-specific binary add-ons are never packaged. Returns the pairs the user chose to leave out;
        Cancel Build, Escape and remote Back stop the whole Create."""
        excluded = []
        for addon_id, version in candidates:
            answer = self.create_dialogs.exclusion_choice(self.text(32968) % (safe_addon_id(addon_id), safe_version(version)))
            self.settle(200)
            if answer != 'exclude':
                raise CreateCancelled()
            excluded.append((addon_id, version))
        return tuple(excluded)

    def confirm_exclusions(self, excluded_ids, dependent_ids):
        """Explain what excluding a package also leaves out; True only on an explicit Exclude."""
        confirmed = self.create_dialogs.confirmation(
            self.text(32930) % (', '.join(excluded_ids), ', '.join(dependent_ids)),
            title_id=32100, affirmative_id=32931, negative_id=32928)
        self.settle(200)
        return bool(confirmed)

    # Install presentation keeps all target/review/lifecycle state in the workflow.
    def install_message(self, string_id):
        if string_id == S_RESTART_PENDING:
            return self.restart_required('install')
        self._present_ok(self.text(32101), self.text(string_id))

    def reserve_result(self, entry_id, device_profile_id):
        """Reserve presentation capacity BEFORE a confirmed operation executes.

        A reservation is not evidence of success; it only ensures the eventual outcome cannot
        silently vanish. Returns the operation id for the caller to hand to the coordinator. If it cannot be made, the operation still proceeds and the result is
        shown with an honest notice that it was not saved for later.
        """
        self._reservation, self._inflight, self._persist_failed = None, None, False
        if self.result_recorder is None:
            return None
        token = self.result_recorder.reserve(entry_id, device_profile_id)
        self._reservation, self._persist_failed = token, token is None
        # The operation id its transaction must carry, binding durable evidence to this operation.
        return self.result_recorder.operation_id(token)

    def release_result_reservation(self):
        """The attempt ended without a terminal result (restart required, cancelled, ...)."""
        token, self._reservation, self._persist_failed = self._reservation, None, False
        if token is not None and self.result_recorder is not None:
            self.result_recorder.release(token)

    def record_terminal_result(self, outcome):
        """Settle the reservation (or append) with the confirmed outcome BEFORE its dialog.

        If Kodi exits before an explicit OK, the result is presented at the next startup. A
        storage problem never blocks, changes or repeats the finished operation.
        """
        if self.result_recorder is None:
            return
        token = self.result_recorder.settle(self._reservation, outcome)
        self._reservation, self._inflight, self._persist_failed = None, token, token is None

    def _take_inflight(self):
        token, failed = self._inflight, self._persist_failed
        self._inflight, self._persist_failed = None, False
        return token, failed

    def _present_ok(self, heading, body):
        token, failed = self._take_inflight()
        if token is not None and self.result_recorder is not None:
            # One owner at a time across Kodi contexts; the result is re-checked as pending first,
            # so one the startup service already had acknowledged is never shown again.
            self.result_recorder.present(token, lambda: self.dialog.ok(heading, body))
        else:
            if failed:
                body = body + '\n\n' + self.text(33042)
            self.dialog.ok(heading, body)
        self.settle(200)

    def restart_required(self, kind):
        """Actionable Restart Required dialog for Install (``install``), Update / Repair
        (``repair``) or a further restart during continuation (``continue``).

        The choice is bound to the exact durable restart boundary captured when the dialog
        opens; the injected service re-proves that same boundary (and locks it) at
        confirmation. Restart Later, Back, a stale boundary and any failure change nothing and
        dispatch nothing; Restart Later holds the initial focus.
        """
        heading = self.text(33020)
        service = self.restart_service
        try:
            capability = service.capability() if service is not None else 'manual'
            boundary = service.capture() if service is not None else None
        except Exception:
            capability, boundary = 'manual', None
        if boundary is None:
            self.dialog.ok(heading, self.text(33043))
            self.settle(200)
            return
        if capability not in ('restart_app', 'exit_kodi'):
            self.dialog.ok(heading, self.text(33027))
            self.settle(200)
            return
        body = self.text({'install': 33021, 'repair': 33022}.get(kind, 33029))
        if capability == 'exit_kodi':
            body = body + ' ' + self.text(33026)
        dialogs = self.create_dialogs
        if dialogs is None:
            from resources.lib.ui.create_dialogs import CreateDialogs
            dialogs = self.create_dialogs = CreateDialogs(self.addon)
        action = self.text(33024 if capability == 'restart_app' else 33025)
        result, _ = dialogs.information(heading, body, (('restart', action), ('cancel', self.text(33023))), focus=202)
        self.settle(200)
        if result != 'restart':
            return
        try:
            code = service.request(capability, boundary)
        except Exception:
            code = 'ACTION_FAILED'
        if code == 'REQUESTED':
            return
        self.dialog.ok(heading, self.text(33043 if code in ('RESTART_NOT_PENDING', 'RESTART_STALE') else 33028))
        self.settle(200)

    @staticmethod
    def install_label(value):
        from resources.lib.status_model import is_plain_name
        # Catalog identity is internal. Only bounded plain friendly metadata is shown.
        return value if is_plain_name(value) and value else '—'

    def choose_install_build(self, entries):
        labels = [self.install_label(e.display_name) + ' ' + self.install_label(e.build_version)
                  + ' — ' + ', '.join(self.install_label(p) for p in e.device_profiles)
                  for e in entries]
        selected = self.select(self.text(32800), labels, 0)
        return entries[selected] if 0 <= selected < len(entries) else None

    def choose_install_profile(self, profiles):
        selected = self.select(self.text(32801), [self.install_label(p) for p in profiles], 0)
        return profiles[selected] if 0 <= selected < len(profiles) else None

    def choose_install_decision(self, prompt):
        selected = self.select(self.render(prompt.heading),
            [self.text(CHOICE_LABEL[c]) for c in prompt.choices], 0)
        return prompt.choices[selected] if 0 <= selected < len(prompt.choices) else None

    def check_preview(self, work):
        if self.progress is None:
            return work(lambda _line: False)
        if not self.progress.begin(32000, 33078, indeterminate=True):
            raise RuntimeError('another operation owns the progress dialog')

        def stage(line_id):
            if self.progress.cancelled():
                return True
            self.progress.activity(line_id)
            return False

        try:
            if self.progress.cancelled():
                return None
            result = work(stage)
            return None if self.progress.cancelled() else result
        finally:
            self.progress.end()
            self.settle(200)

    def prepare_install(self, prepare):
        # Visible preparation label; this is retrieval, never an installation claim.
        self.viewer(self.text(32101), self.text(32803))
        return self.execute_install(prepare)

    def busy_start(self, title_id):
        """Open the progress handle, titled for the running operation when the callback supports it."""
        if self.busy:
            set_title = getattr(self.busy, 'set_title', None)
            if callable(set_title):
                set_title(self.text(title_id))
            self.busy(True)

    def execute_install(self, execute):
        if self.progress is not None:
            # Install and Update / Repair have no safe cancellation point, so the modal is not cancellable.
            if not self.progress.begin(self._operation_title, 32926, cancellable=False):
                raise RuntimeError('another operation owns the progress dialog')
            try:
                return execute()
            finally:
                self.progress.end()
        try:
            self.busy_start(self._operation_title)
            return execute()
        finally:
            if self.busy:
                self.busy(False)

    def show_install_review(self, model):
        if model.state is PlanState.NO_CHANGES:
            self.information(self.render(model.title), self.review_body(model),
                             (('cancel', self.text(32113)),))
        else:
            self.viewer(self.render(model.title), self.review_body(model))

    def information(self, title, body, actions, focus=201):
        if self.create_dialogs is None:
            from resources.lib.ui.create_dialogs import CreateDialogs
            self.create_dialogs = CreateDialogs(self.addon)
        result = self.create_dialogs.information(title, body, actions, focus=focus)
        self.settle(200)
        return result

    def install_confirmation_body(self, entry, profile, model):
        summary = model.confirmation_summary
        if summary.single_change is not None:
            change_line = self.render(summary.single_change)
        else:
            change_line = self.text(S_CONFIRMATION_SUMMARY) % (
                summary.change_count, summary.accepted_skip_count)
        return '\n'.join((
            '[B]' + self.text(32818) + '[/B]',
            '',
            self.install_label(entry.display_name) + ' ' + self.install_label(entry.build_version),
            self.text(32801) + ': ' + self.install_label(profile),
            change_line,
            self.text(32815),
        ))

    def confirm_install(self, entry, profile, model):
        if model.state is not PlanState.CHANGES_READY:
            self.show_install_review(model)
            return False
        body = self.install_confirmation_body(entry, profile, model)
        review = self.review_body(model)
        focus = 202  # Both separate pages start on Back.
        while True:
            action, focus = self.information(self.text(32101), review,
                (('apply', self.text(32807)), ('cancel', self.text(32113)),
                 ('help', self.text(32112))), focus=focus)
            if action == 'apply':
                # information() settled the review's input release before this
                # separate modal. Its own callbacks reject queued terminal events.
                confirmed = self.create_dialogs.confirmation(body)
                self.settle(200)
                return bool(confirmed)
            elif action == 'help':
                self.detail(CONTEXT_HELP[Route.INSTALL])
            else:
                return False

    # Update / Repair presentation. The workflow owns every decision and transition.

    def repair(self):
        self._operation_title = 32102
        try:
            self.repair_provider().run(self)
        except Exception:
            self.repair_message(repair.S_NOT_APPLIED)
        finally:
            self._operation_title = 32101

    def repair_message(self, string_id):
        if string_id == S_RESTART_PENDING:
            return self.restart_required('repair')
        self._present_ok(self.text(repair.S_TITLE), self.text(string_id))

    def repair_prepare(self, prepare):
        # Visible preparation label; retrieval only, never an Update or Repair claim.
        self.viewer(self.text(repair.S_TITLE), self.text(repair.S_PREPARE))
        return self.execute_install(prepare)

    def repair_choose_action(self, summary):
        """Read-only applied and desired revisions, then the next step.

        Returns 'check' or 'revision'; None means the user went back.
        """
        details = [self.text(repair.S_APPLIED_DETAIL) % (
            summary.applied_name, summary.applied_version, summary.profile)]
        if summary.changed:
            details.append(self.text(repair.S_DESIRED_DETAIL) % (
                summary.desired_name, summary.desired_version))
        actions = (('check', self.text(repair.S_CHECK_FOR_CHANGES)),
                   ('revision', self.text(repair.S_CHOOSE_REVISION)),
                   ('cancel', self.text(repair.S_BACK)), ('help', self.text(repair.S_HELP)))
        focus = 201
        while True:
            action, focus = self.information(self.text(repair.S_TITLE), '\n\n'.join(details),
                                              actions, focus=focus)
            if action in ('check', 'revision'):
                return action
            if action == 'help':
                self.detail(CONTEXT_HELP[Route.REPAIR])
            else:
                return None

    def choose_repair_revision(self, entries, applied_entry_id):
        labels = [self.install_label(e.display_name) + ' ' + self.install_label(e.build_version)
                  + (' ' + self.text(repair.S_APPLIED_MARK) if e.entry_id == applied_entry_id else '')
                  for e in entries]
        selected = self.select(self.text(repair.S_REVISION_HEADING), labels, 0)
        return entries[selected] if 0 <= selected < len(entries) else None

    def repair_show(self, model, notes=()):
        """A review with no Apply: blocked, incomplete, or a limit that stops Apply."""
        parts = [self.review_body(model)] + [self.text(string_id) for string_id in notes]
        self.information(self.render(model.title), '\n\n'.join(part for part in parts if part),
                         (('cancel', self.text(repair.S_BACK)),))

    def repair_show_healthy(self, model):
        parts = (self.text(repair.S_HEALTHY_BODY), self.review_body(model))
        body = '\n\n'.join(part for part in parts if part)
        token, failed = self._take_inflight()
        show = lambda: self.information(self.text(repair.S_HEALTHY_TITLE), body,
                                        (('ok', self.text(32744)),))[0] == 'ok'
        if token is not None and self.result_recorder is not None:
            self.result_recorder.present(token, show)       # explicit OK acknowledges; Back never does
        else:
            show()

    def repair_approve(self, summary, model):
        """Reviewed changes only. Apply Changes must be chosen, then explicitly confirmed."""
        if model.state is not PlanState.CHANGES_READY:
            self.repair_show(model)
            return False
        body, focus = self.review_body(model), 202
        while True:
            action, focus = self.information(self.render(model.title), body,
                (('apply', self.text(repair.S_APPLY_CHANGES)), ('cancel', self.text(repair.S_BACK)),
                 ('help', self.text(repair.S_HELP))), focus=focus)
            if action == 'help':
                self.detail(CONTEXT_HELP[Route.REPAIR])
            elif action == 'apply':
                break
            else:
                return False
        confirmed = self.create_dialogs.confirmation(
            self.repair_confirmation_body(summary, model),
            title_id=repair.S_CONFIRM_APPLY, affirmative_id=repair.S_APPLY_CHANGES)
        self.settle(200)
        return bool(confirmed)

    def repair_confirmation_body(self, summary, model):
        change = model.confirmation_summary
        if change.single_change is not None:
            change_line = self.render(change.single_change)
        else:
            change_line = self.text(S_CONFIRMATION_SUMMARY) % (change.change_count, change.accepted_skip_count)
        return '\n'.join((summary.desired_name + ' ' + summary.desired_version, summary.profile,
                          change_line, self.text(repair.S_CONFIRM_RESTART)))

    def install(self):
        self._operation_title = 32101
        try:
            self.install_provider().run(self)
        except Exception as exc:
            emit('install.workflow', exc)
            self.install_message(32814)

    # ---- build transfer (0.1.7) -------------------------------------------------------------------------------
    _TRANSFER_TEXT = {
        'destination_missing': 32974, 'destination_unavailable': 32979, 'incomplete_build': 32977,
        'write_failed': 32978, 'not_found': 32985, 'invalid_package': 32985, 'conflict': 32984,
        'read_failed': 32986, 'too_large': 32989, 'internal': 32990,
    }

    def _transfer(self):
        try:
            return self.transfer_provider() if self.transfer_provider is not None else None
        except Exception as exc:
            emit('transfer.service', exc)
            return None

    def _transfer_work(self, title_id, work):
        """Run one transfer step behind the modal progress (or the busy callback); always closes it."""
        if self.progress is not None:
            if not self.progress.begin(title_id, 32926, cancellable=False):
                raise RuntimeError('another operation owns the progress dialog')
            try:
                return work()
            finally:
                self.progress.end()
        self.busy_start(title_id)
        try:
            return work()
        finally:
            if self.busy:
                self.busy(False)

    def _transfer_failure(self, title_id, exc):
        # The presentation layer never imports the transfer engine: its refusals are recognised by their fixed ``code``.
        code = getattr(exc, 'code', None)
        if code not in self._TRANSFER_TEXT:
            code = 'internal'
            emit('transfer.unexpected', exc)
        self.dialog.ok(self.text(title_id), self.text(self._TRANSFER_TEXT.get(code, 32990)))
        self.settle(200)

    def offer_export(self, entry_id, name, version):
        """After a successful Create: one optional question; declining or failing never affects the saved build."""
        if not entry_id or self.transfer_provider is None:
            return
        try:
            if self.create_dialogs is None:
                from resources.lib.ui.create_dialogs import CreateDialogs
                self.create_dialogs = CreateDialogs(self.addon)
            wanted = self.create_dialogs.confirmation(
                self.text(32987) % (name, version), title_id=32970, affirmative_id=32970, negative_id=32988)
            self.settle(200)
        except Exception as exc:
            emit('transfer.offer', exc)
            return
        if wanted:
            self._export_entry(entry_id, name, version)

    def _export_entry(self, entry_id, name, version):
        service = self._transfer()
        if service is None:
            self.dialog.ok(self.text(32970), self.text(32990))
            self.settle(200)
            return
        try:
            result = self._transfer_work(32970, lambda: service.export(entry_id))
        except Exception as exc:
            self._transfer_failure(32970, exc)
            return
        template = 32976 if result.status == 'identical' else 32975
        message = self.text(template) % (result.name, result.version, result.filename)
        if getattr(result, 'local_copies', 0):
            message += '\n' + self.text(32991) % result.local_copies
        self.dialog.ok(self.text(32970), message)
        self.settle(200)

    def export_build(self):
        service = self._transfer()
        if service is None:
            self.dialog.ok(self.text(32970), self.text(32990))
            self.settle(200)
            return
        try:
            builds = service.builds()
        except Exception as exc:
            self._transfer_failure(32970, exc)
            return
        if not builds:
            self.dialog.ok(self.text(32970), self.text(32972))
            self.settle(200)
            return
        labels = [b.display_name + ' ' + b.build_version for b in builds]
        selected = self.select(self.text(32973), labels, 0)
        if not 0 <= selected < len(builds):
            return
        self._export_entry(builds[selected].entry_id, builds[selected].display_name, builds[selected].build_version)

    def import_build(self):
        service = self._transfer()
        if service is None:
            self.dialog.ok(self.text(32971), self.text(32990))
            self.settle(200)
            return
        try:
            names = self._transfer_work(32971, service.packages)
        except Exception as exc:
            self._transfer_failure(32971, exc)
            return
        if not names:
            self.dialog.ok(self.text(32971), self.text(32980))
            self.settle(200)
            return
        selected = self.select(self.text(32981), list(names), 0)
        if not 0 <= selected < len(names):
            return
        try:
            result = self._transfer_work(32971, lambda: service.import_named(names[selected]))
        except Exception as exc:
            self._transfer_failure(32971, exc)
            return
        template = 32983 if result.status == 'already_present' else 32982
        self.dialog.ok(self.text(32971), self.text(template) % (result.name, result.version))
        self.settle(200)

    def run(self):
        while True:
            selected = self.navigation(self.text(32000),
                [self.text(i) for i in TITLE_IDS], preselect=self.main_selection)
            if not 0 <= selected < len(ROUTES):
                return
            self.main_selection = selected
            route = ROUTES[selected]
            if route == Route.HELP:
                self.help()
            elif route == Route.SETTINGS:
                self.addon.openSettings()
                self.settle(200)
            elif route == Route.CREATE and self.create_provider is not None:
                self.create()
            elif route == Route.INSTALL and self.install_provider is not None:
                self.install()
            elif route == Route.REPAIR and self.repair_provider is not None:
                self.repair()
            elif route == Route.STATUS:
                self.status()
            elif route == Route.EXPORT:
                self.export_build()
            elif route == Route.IMPORT:
                self.import_build()
            else:
                self.foundation(route)
