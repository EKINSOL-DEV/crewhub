"""Whether a due slot of a scheduled task runs, and which rules a task breaks when it is saved. It
reads no clock and no database, and starts nothing: the server owns the slot, checks the answer and
does the work."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import (
    ScheduledDecision,
    ScheduledFacts,
    ScheduledProposalFacts,
    ScheduledTaskCheck,
    ScheduledTaskFacts,
)


def reason(facts: ScheduledFacts) -> str | None:
    """The first rule that applies wins."""
    if facts.target_problem is not None:
        return facts.target_problem
    if facts.open_run:
        return "previous_run_open"
    if facts.hour_count >= facts.hour_limit:
        return "hourly_cap"
    if facts.day_count >= facts.day_limit:
        return "daily_cap"
    if facts.target_state != "free" and facts.interval_seconds < facts.grace_seconds:
        # the next slot is near, so this one does not wait for the agent
        return "agent_not_running" if facts.target_state == "not_running" else "agent_busy"
    return None


def broken_rules(facts: ScheduledTaskFacts) -> list[str]:
    broken = []
    if not facts.name_plain or facts.name_length < 1 or facts.name_length > facts.name_max:
        broken.append("name_invalid")
    if facts.instruction_length == 0:
        broken.append("instruction_missing")
    elif facts.instruction_length > facts.instruction_max:
        broken.append("instruction_too_long")
    elif not facts.instruction_plain:
        broken.append("instruction_not_plain")
    if facts.on_builder and facts.may_produce:
        broken.append("builder_produces_nothing")
    if facts.runs_per_hour:  # without a schedule there is no load to judge
        if facts.other_tasks >= facts.tasks_max:
            broken.append("too_many_tasks")
        if facts.runs_per_hour > facts.hour_max:
            broken.append("task_hourly_cap")
        if facts.runs_per_day > facts.day_max:
            broken.append("project_daily_cap")
    return broken


def full(facts: ScheduledProposalFacts) -> list[str]:
    counts = (
        ("open", facts.open_of_lead, facts.open_of_lead_max),
        ("day", facts.today_of_lead, facts.today_of_lead_max),
        ("project", facts.open_in_project, facts.open_in_project_max),
    )
    return [name for name, count, limit in counts if count >= limit]


def register(ctx: Any) -> None:
    @hookimpl("plan_scheduled_slot")
    def plan_scheduled_slot(facts: ScheduledFacts) -> ScheduledDecision:
        return ScheduledDecision(skip=reason(facts))

    @hookimpl("check_scheduled_task")
    def check_scheduled_task(
        facts: ScheduledTaskFacts | ScheduledProposalFacts,
    ) -> ScheduledTaskCheck:
        broken = full(facts) if isinstance(facts, ScheduledProposalFacts) else broken_rules(facts)
        return ScheduledTaskCheck(broken=tuple(broken))

    ctx.hooks.register(plan_scheduled_slot)
    ctx.hooks.register(check_scheduled_task)
