"""CL-861: who judges a due slot of a scheduled task, core or the built-in `scheduled-tasks`.

`Settings.scheduled_decider` is read ONCE, at the start:
- `core` (the default): the rules in `domain/scheduled_tasks.py`; the plugin is not asked;
- `compare`: core decides, the plugin is asked the same question when the write is over
  (`domain/beside.py`) and a difference is logged;
- `plugin`: the plugin decides. Core still owns the slot, the pauses, the limits and every write,
  and refuses an answer that the facts do not support.

A task that is saved or proposed is checked by core; with `compare` and `plugin` the plugin is asked
the same rules, after the save, and a difference is logged.

With `plugin` and a package that is broken, missing or removed, no new run starts; tasks, history
and started runs go on (the owner's choice). A server with a plugins folder of its own that never
had the package goes on with core's rules."""

import logging
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_enablement import KnownContext, ReaderContext
from crewhub_loops.domain.scheduled_tasks import (
    Decider,
    ProposalFacts,
    SlotFacts,
    SlotRefusedError,
    TaskFacts,
)
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.hooks.nudge_views import (
    ScheduledDecision,
    ScheduledFacts,
    ScheduledProposalFacts,
    ScheduledTaskCheck,
    ScheduledTaskFacts,
)
from crewhub_loops.plugins.bundled import program_plugins_dir, same_folder
from crewhub_loops.plugins.loader import plugins_dir
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

FEATURE = "scheduled-tasks"
HOOK = "plan_scheduled_slot"
CHECK_HOOK = "check_scheduled_task"
SERVICE_KEY = "hooks"  # as `shadow_setup.SERVICE_KEY`


def _view(facts: SlotFacts) -> ScheduledFacts:
    return ScheduledFacts(
        interval_seconds=facts.interval_s,
        grace_seconds=facts.grace_s,
        target_problem=facts.problem,
        target_state=facts.target_state,
        open_run=facts.open_run,
        hour_count=facts.hour_count,
        hour_limit=facts.hour_limit,
        day_count=facts.day_count,
        day_limit=facts.day_limit,
    )


def _asker(
    dispatcher: Dispatcher, state: Any, graph: Any
) -> tuple[
    Callable[[Reader, str, SlotFacts], str | None],
    Callable[[Reader, str, SlotFacts], Callable[[], str | None]],
]:
    states = state.feature_states

    def put(
        unit: ReaderContext | KnownContext, project_id: str, view: ScheduledFacts
    ) -> str | None:
        with dispatcher.session(unit) as session:
            answer = session.run_targeted(HOOK, FEATURE, project_id=project_id, facts=view)
        if type(answer.value) is not ScheduledDecision:
            raise SlotRefusedError(answer.reason or "malformed")
        return answer.value.skip

    def ask(reader: Reader, project_id: str, facts: SlotFacts) -> str | None:
        # A reader over the sweep's own transaction: it can write nothing and start no command.
        return put(ReaderContext(reader, states, graph), project_id, _view(facts))

    def later(reader: Reader, project_id: str, facts: SlotFacts) -> Callable[[], str | None]:
        # The reader is not kept: by the time of the question it is somebody else's transaction.
        unit = KnownContext(project_id, ReaderContext(reader, states, graph).enabled(project_id))
        view = _view(facts)
        return lambda: put(unit, project_id, view)

    return ask, later


def _checker(
    dispatcher: Dispatcher,
) -> Callable[[TaskFacts | ProposalFacts], Callable[[], tuple[str, ...]]]:
    def put(view: ScheduledTaskFacts | ScheduledProposalFacts) -> tuple[str, ...]:
        with dispatcher.session(KnownContext("", ())) as session:  # this hook has no project
            answer = session.run_targeted(CHECK_HOOK, FEATURE, facts=view)
        if type(answer.value) is not ScheduledTaskCheck:
            raise SlotRefusedError(answer.reason or "malformed")
        return answer.value.broken

    def check(facts: TaskFacts | ProposalFacts) -> Callable[[], tuple[str, ...]]:
        made = ScheduledTaskFacts if isinstance(facts, TaskFacts) else ScheduledProposalFacts
        view = made(**asdict(facts))
        return lambda: put(view)

    return check


def make_decider(state: Any, settings: Settings) -> Decider | None:
    """None: core judges alone."""
    mode = settings.scheduled_decider
    if mode == "core":
        return None
    dispatcher = state.services.get(SERVICE_KEY)
    graph = getattr(dispatcher, "enablement_graph", None)
    if isinstance(dispatcher, Dispatcher) and graph is not None:
        impls = dispatcher.registry.table.impls.get(HOOK, ())
        if any(i.feature_id == FEATURE for i in impls):
            log.info("scheduled tasks: the built-in plugin is asked (%s)", mode)
            ask, later = _asker(dispatcher, state, graph)
            return Decider(ask, decides=mode == "plugin", check=_checker(dispatcher), later=later)
    if mode == "compare":
        log.warning("scheduled tasks: nothing to compare with, the plugin is not there")
        return None
    known = {b.id for b in getattr(state.services.get("plugins"), "builtins", ())}
    if FEATURE not in known and not same_folder(plugins_dir(settings), program_plugins_dir()):
        log.warning("scheduled tasks: this plugins folder has no such package, core decides")
        return None
    log.error("scheduled tasks: the built-in plugin is not available, no new run starts")
    return Decider(None, decides=True)
