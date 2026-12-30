"""Plan the request and publication lifecycle after the host verifies the actor."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import ReleaseDecision, ReleaseFacts


def register(ctx: Any) -> None:
    @hookimpl("plan_release")
    def plan_release(facts: ReleaseFacts) -> ReleaseDecision:
        if facts.published:
            if facts.operation == "publish":
                return ReleaseDecision(action="unchanged")
            return ReleaseDecision(refusal="release_published")
        if facts.operation == "request":
            if facts.open_request:
                return ReleaseDecision(action="unchanged")
            if facts.silent:
                return ReleaseDecision(action="request_silently")
            if not facts.can_deliver:
                return ReleaseDecision(refusal="no_release_lead")
            return ReleaseDecision(action="request")
        if facts.operation == "withdraw":
            return ReleaseDecision(action="withdraw" if facts.open_request else "unchanged")
        if facts.operation != "publish" or not (facts.open_request or facts.admin_force):
            return ReleaseDecision(refusal="publish_not_requested")
        if not facts.has_notes:
            return ReleaseDecision(refusal="notes_required")
        if not facts.has_members:
            return ReleaseDecision(refusal="nothing_to_release")
        if facts.version_required and not facts.has_version:
            return ReleaseDecision(refusal="version_required")
        return ReleaseDecision(action="publish")

    ctx.hooks.register(plan_release)
