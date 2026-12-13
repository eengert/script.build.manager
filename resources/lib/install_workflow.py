"""Confirmed library Install orchestration; lifecycle remains with frozen owners."""
from dataclasses import replace
from resources.lib.failure_diagnostics import call, emit

from resources.lib.build_library import LibraryInstallTarget
from resources.lib.frozen_install import operation_scope
from resources.lib.frozen_resolution import ResolutionChoice
from resources.lib.plan_model import DecisionChoice, PlanState
from resources.lib.repository_preparation import PreparationCode
from resources.lib.status_model import OperationKind
from resources.lib.ui.plan_view import ReviewViewModel


def check_preview(ui, work):
    presenter = getattr(type(ui), 'check_preview', None)
    return presenter(ui, work) if presenter else work(lambda _line: False)


def settle_library_plan(ui, service, preparation, target, *, load_target=None):
    """Fresh previews until no missing-package decision or unprepared package remains.

    Returns ``(target, plan, model)`` for a plan the user may review, or ``None``
    once the user stopped or a provider answer could not be honored; the message
    for that outcome has already been shown. Decisions narrow only the choices the
    plan permits, and preparation only retrieves a package. Neither applies
    anything, and the caller must review the resulting fresh plan.
    """
    while True:
        def preview(stage):
            current = load_target() if load_target is not None else target
            if stage(33079):
                return None
            plan = call('install.preview', lambda: service.preview(current))
            if stage(33080):
                return None

            def convert_plan():
                repository_current = call('install.plan_conversion.repository_current', lambda: tuple(
                    aid for aid, choice in current.choices if choice is DecisionChoice.INSTALL_CURRENT))
                return ReviewViewModel.from_plan(plan, fully_listed=True,
                                                 repository_current=repository_current, diagnostic=emit)
            return current, plan, call('install.plan_conversion', convert_plan)

        checked = check_preview(ui, preview)
        if checked is None:
            return None
        target, plan, model = checked
        load_target = None
        if plan.state is PlanState.DECISION_REQUIRED:
            if not model.decisions:
                ui.install_message(32814)
                return None
            for prompt in model.decisions:
                # A provider ignoring a prior answer cannot spin or bypass review.
                if prompt.addon_id in dict(target.choices):
                    ui.install_message(32814)
                    return None
                choice = call('install.decision', lambda: ui.choose_install_decision(prompt))
                if choice is None or choice is DecisionChoice.CANCEL:
                    return None
                if choice not in prompt.choices:
                    ui.install_message(32814)
                    return None
                target = target.with_choice(prompt.addon_id, choice)
            continue
        if plan.state is PlanState.RESOLUTION_REQUIRED:
            emit('install.resolution_required')
            if target.prepared_resolution is not None or not any(
                    c is DecisionChoice.INSTALL_CURRENT for _, c in target.choices):
                ui.install_message(32804)
                return None
            result = call('install.preparation', lambda: ui.prepare_install(lambda: preparation.prepare(target)))
            if result.code is not PreparationCode.READY:
                ui.install_message(32804)
                return None
            target = replace(target, prepared_resolution=result.prepared)
            continue
        return target, plan, model


class InstallWorkflow:
    def __init__(self, library, plan, preparation, coordinator_provider, operation_provider):
        self.library = library
        self.plan = plan
        self.preparation = preparation
        self.coordinator_provider = coordinator_provider
        self.operation_provider = operation_provider

    def run(self, ui):
        operation = call('install.operation_gate', self.operation_provider)
        if operation.kind is not OperationKind.NONE:
            ui.install_message({OperationKind.RESTART_REQUIRED: 32810,
                                OperationKind.NEEDS_ATTENTION: 32812}.get(operation.kind, 32811))
            return
        entries = call('install.library', self.library.list_builds)
        if not entries:
            ui.install_message(32802)
            return
        entry = call('install.build_selection', lambda: ui.choose_install_build(entries))
        if entry is None:
            return
        profile = call('install.profile_selection', lambda: ui.choose_install_profile(entry.device_profiles))
        if profile is None:
            return
        target = None
        load_target = lambda: call('install.target', lambda: self.library.plan_target(entry.entry_id, profile))
        while True:
            settled = settle_library_plan(ui, self.plan, self.preparation, target, load_target=load_target)
            if settled is None:
                return
            target, plan, model = settled
            load_target = None
            if plan.state is not PlanState.CHANGES_READY:
                ui.show_install_review(model)
                return
            if plan.review is None:
                ui.install_message(32814)
                return
            if not call('install.confirmation', lambda: ui.confirm_install(entry, profile, model)):
                return
            check = check_preview(ui, lambda _stage: call(
                'install.validation', lambda: self.plan.validate(target, plan.review)))
            if check is None:
                return
            if not check.is_current:
                ui.install_message(32808)
                continue  # fresh preview and a new explicit confirmation, never silent approval
            install_target = call('install.execution_target', lambda: LibraryInstallTarget.from_plan_target(target))
            def execute():
                coordinator = call('install.coordinator_factory', self.coordinator_provider)
                # Resolve method and arguments before marking the invocation boundary.
                method = coordinator.install_target
                choices = {aid: ResolutionChoice(c.value) for aid, c in target.choices}
                with operation_scope(operation_id):
                    approval = ({"reviewed_retained": plan.retained_fingerprint}
                                if plan.retained_fingerprint is not None else {})
                    result = call('install.coordinator_invoke', lambda: method(
                        install_target, prepared_resolution=target.prepared_resolution,
                        resolution_choices=choices, interactive=False, **approval))
                emit('install.coordinator_result')
                return result
            operation_id = call('install.result_reserve', lambda: reserve_result(ui, target))
            result = call('install.execution_wrapper', lambda: ui.execute_install(execute))
            outcome = terminal_outcome(result, target)
            if outcome is not None:
                call('install.result_record', lambda: ui.record_terminal_result(outcome))
            else:
                call('install.result_release', ui.release_result_reservation)
            call('install.result_presentation', lambda: ui.install_message(result_message(result, target)))
            return


def reserve_result(ui, target):
    """Reserve presentation capacity BEFORE a confirmed operation runs (not evidence of success).

    Returns the operation id the coordinator's transaction should carry, or None.
    """
    source = getattr(target, 'library_source', None)
    if source is None:
        return None
    operation_id = ui.reserve_result(source.entry_id, target.device_profile_id)
    return operation_id if isinstance(operation_id, str) else None


def terminal_outcome(result, target, *, exceptions=False):
    """The durable presentation outcome of a finished attempt, or None while it is not terminal.

    Restart-required, cancelled and user-resolution results are not terminal and are never
    recorded as a result.
    """
    if result.outcome == 'complete':
        return 'partial' if (target.choices or exceptions) else 'complete'
    if result.outcome in ('needs_attention', 'failed'):
        return result.outcome
    return None


def result_message(result, target):
    if result.outcome == 'complete':
        return 32816 if target.choices else 32809
    if result.outcome == 'user_resolution_required':
        emit('install.resolution_required')
    return {'awaiting_restart': 32810, 'active': 32811,
            'needs_attention': 32817, 'cancelled': 32813,
            'user_resolution_required': 32814}.get(result.outcome, 32814)


def runtime_library_services():
    """Read-only plan owners plus lazily composed execution owners.

    Only the plan owners are built here. The coordinator is a factory and the
    preparation owner is created when a preparation is requested, so nothing
    mutates until Apply.
    """
    from resources.lib.plan import BuildPlanService, default_plan_owners
    from resources.lib.repository_preparation import RepositoryPreparationService
    from resources.lib.frozen_install import (FrozenInstallCoordinator, FrozenInstallStore,
        KodiRuntimeFrozenArtifactBackend, default_frozen_install_root, _default_policy_backend)
    from resources.lib.artifacts import ArtifactStore
    from resources.lib.restart_coordinator import RestartCoordinator
    owners = default_plan_owners()
    def coordinator():
        return FrozenInstallCoordinator(store=FrozenInstallStore(),
            artifact_store=ArtifactStore(default_frozen_install_root() / 'frozen-artifacts'),
            policy_backend=_default_policy_backend(), installer=KodiRuntimeFrozenArtifactBackend(),
            configuration_runner=RestartCoordinator().reconcile)
    class Preparation:
        def prepare(self, target):
            return RepositoryPreparationService(
                ArtifactStore(default_frozen_install_root() / 'frozen-artifacts')).prepare(target)
    return owners, BuildPlanService(owners), Preparation(), coordinator


def runtime_install_workflow():
    """Called only when Install opens; constructing execution owners waits for Apply."""
    from resources.lib.build_library import default_build_library
    from resources.lib.status import BuildStatusService
    owners, plan, preparation, coordinator = runtime_library_services()
    return InstallWorkflow(default_build_library(), plan, preparation, coordinator,
        lambda: BuildStatusService(owners.status).inspect_operation([]))
