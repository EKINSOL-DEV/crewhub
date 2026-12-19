"""CL-859 W1: the typed views of the four watchdog decision hooks (declared only until W3).

A decision hook is PURE: it is given one of these views, made of plain values (text, numbers, ISO
times in UTC, `None`), and answers with one of the answer types below. It is given no connection,
no clock and no setting, so the same view always gives the same answer, and core can compare a
plugin's answer with its own at identical facts (the shadow of W3). Core validates every answer
(type, length, no control character) and sends nothing from one that fails: a failure is a denial.

Nothing here reads the server. The views are what `watchdog.Facts` and the notice lines are made
of today, so the plugin that takes the decision over starts from the same inputs."""

from dataclasses import dataclass
from typing import Literal

# The decision hooks, by name: no plugin registers one until the slice that calls them (W3), and
# then only the built-in `watchdog-nudge` (`plugins.hook_load.collect` refuses the rest).
DECISION_HOOKS = frozenset({"on_observation", "on_planned_scan", "delivery_check", "compose_nudge"})


@dataclass(frozen=True)
class ObservationFacts:
    """One OBSERVED decision of the watchdog for one ticket, and the facts it was made from."""

    ticket_key: str
    now: str
    observed: Literal["none", "resume", "onset_attention", "onset_stalled", "nudge", "escalate"]
    mode: Literal["off", "observe", "nudge"]
    state: Literal["stalled", "attention"] | None
    verdict: Literal["unavailable", "attended", "attention", "unattended"]
    last_activity: str
    unattended_since: str | None
    detected_at: str | None
    nudges: int
    last_nudge_at: str | None
    nudge_delivery_state: str | None
    nudge_delivery_updated_at: str | None
    escalated: bool
    send_block_reasons: tuple[str, ...]  # why a nudge must wait now (core's gates, as facts)
    max_nudges: int
    renudge_min: int
    escalate_after_nudge_min: int


class ObservationAnswer:
    """Base of what `on_observation` answers: `Intervene` or `Decline`."""


class DeliveryAnswer:
    """Base of what `delivery_check` answers: `Allow` or `Deny`."""


class Eligible(tuple[str, ...]):
    """What `on_planned_scan` answers: the ticket keys of the batch that are eligible."""


@dataclass(frozen=True)
class Intervene(ObservationAnswer):
    """The watchdog should tell the lead: the next nudge, or the escalation to the coordinator."""

    kind: Literal["nudge", "escalate"]


@dataclass(frozen=True)
class Decline(ObservationAnswer):
    """It should not; `reason` is a short word for the evidence, never shown to a person."""

    reason: str


@dataclass(frozen=True)
class PlannedCandidate:
    """One ticket that sits in Planned and is due a notice (`level`: who is told)."""

    ticket_key: str
    level: Literal["agent", "coordinator"]
    waiting_min: int


@dataclass(frozen=True)
class PlannedBatch:
    """The candidates of one installation-wide Planned pass; the answer is the eligible keys."""

    now: str
    candidates: tuple[PlannedCandidate, ...]


@dataclass(frozen=True)
class DeliveryFacts:
    """A queued nudge or notice that core is about to send, settle or show."""

    reason: str  # the delivery reason or notification code (stalled, attention, ...)
    ticket_key: str
    now: str


@dataclass(frozen=True)
class Allow(DeliveryAnswer):
    """The delivery may go on."""


@dataclass(frozen=True)
class Deny(DeliveryAnswer):
    """It may not (a missing or failing implementation is a denial as well)."""

    reason: str = ""


@dataclass(frozen=True)
class Composition:
    """The words of an intervention: the whole line, and who it goes to (grouping stays core's)."""

    text: str
    recipient: str
