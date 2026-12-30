"""The watchdog's nudges as a bundled built-in (CL-859 W3d): the four decision hooks, and nothing
else. No route, no timer, no command, no table; core observes and executes, this package only
DECIDES (whether a lead is told, whether a queued message may go, the words and the grouping).

Dormant until the slice that wires it in: nothing calls these hooks yet, and the watchdog keeps
using core's own copy of the rules."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import (
    Allow,
    ComposeInput,
    Composition,
    Decline,
    DeliveryFacts,
    Deny,
    Eligibility,
    Intervene,
    ObservationFacts,
    PlannedBatch,
)

from . import decide


def register(ctx: Any) -> None:
    @hookimpl("on_observation")
    def on_observation(facts: ObservationFacts) -> Intervene | Decline:
        return decide.observe(facts)

    @hookimpl("on_planned_scan")
    def on_planned_scan(batch: PlannedBatch) -> Eligibility:
        return decide.planned(batch)

    @hookimpl("delivery_check")
    def delivery_check(facts: DeliveryFacts) -> Allow | Deny:
        return decide.delivery(facts)

    @hookimpl("compose_nudge")
    def compose_nudge(input: ComposeInput) -> Composition:  # noqa: A002 - the spec's argument name
        return decide.compose(input)

    for impl in (on_observation, on_planned_scan, delivery_check, compose_nudge):
        ctx.hooks.register(impl)
