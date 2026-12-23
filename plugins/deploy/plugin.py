"""Plan one request transition. The host checks ownership, leases and committed effects."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import DeployDecision, DeployFacts

_OUTCOMES: dict[str, set[str | None]] = {
    "done": {"check_ok"},
    "failed": {"check_red", "deploy_failed", "smoke_failed", "other"},
    "refused": {"drain", "sha_mismatch", "deploy_in_progress_on_host", "other"},
    "cancelled": {"cancelled"},
    "running": {None, "check_ok"},
}


def register(ctx: Any) -> None:
    @hookimpl("plan_deploy")
    def plan_deploy(facts: DeployFacts) -> DeployDecision:
        current = facts.current
        if facts.operation == "claim":
            if current != "requested":
                return DeployDecision(refusal="not_requested")
            return DeployDecision(state="running")
        if facts.operation == "cancel":
            if current == "requested":
                return DeployDecision(state="cancelled")
            if current == "running":
                return DeployDecision(state="cancelling")
            if current == "cancelling":
                return DeployDecision(refusal="deploy_cancelling")
            return DeployDecision(refusal="deploy_closed")
        target = facts.report_state
        if facts.operation != "report" or facts.outcome not in _OUTCOMES.get(target, set()):
            return DeployDecision(refusal="validation_error")
        if current not in ("requested", "running", "cancelling"):
            return DeployDecision(refusal="deploy_closed")
        if current == "requested" and target == "refused":
            return DeployDecision(state="refused")
        if current == "requested" or not facts.claimed_by_actor:
            return DeployDecision(refusal="not_claimer")
        if current == "cancelling" and target == "running":
            return DeployDecision(refusal="deploy_cancelling")
        if target == "cancelled" and current != "cancelling":
            return DeployDecision(refusal="not_cancelling")
        if target == "done" and not facts.matches_pin:
            return DeployDecision(refusal="sha_mismatch")
        return DeployDecision(state=target)

    ctx.hooks.register(plan_deploy)
