"""Plan state changes or classify one ticket for a hand-off without reading ticket text."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import MilestoneDecision, MilestoneFacts

_TRANSITIONS = {
    "planned": {"active", "done", "cancelled"},
    "active": {"planned", "done", "cancelled"},
    "done": {"active"},
    "cancelled": {"active"},
}


def register(ctx: Any) -> None:
    @hookimpl("plan_milestone")
    def plan_milestone(facts: MilestoneFacts) -> MilestoneDecision:
        if facts.operation == "change":
            wanted = facts.wanted or facts.current
            if wanted != facts.current and wanted not in _TRANSITIONS[facts.current]:
                return MilestoneDecision(refusal="transition")
            if facts.current in ("done", "cancelled") and wanted != "active" and facts.edits:
                return MilestoneDecision(refusal="milestone_closed")
            return MilestoneDecision(action=wanted)
        if facts.operation != "handoff" or facts.current not in ("planned", "active"):
            return MilestoneDecision(refusal="milestone_closed")
        if facts.archived:
            return MilestoneDecision(refusal="archived")
        if facts.ticket_status != "backlog":
            return MilestoneDecision(refusal=facts.ticket_status)
        if facts.assigned_elsewhere:
            return MilestoneDecision(refusal="assigned_other")
        if facts.waiting:
            return MilestoneDecision(refusal="waiting")
        if facts.carrier:
            return MilestoneDecision(refusal="carrier")
        return MilestoneDecision(action="handoff")

    ctx.hooks.register(plan_milestone)
