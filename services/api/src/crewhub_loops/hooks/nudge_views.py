"""CL-859 W1: the typed views of the four watchdog decision hooks (declared only until W3).

A decision hook is PURE: it is given one of these views, made of plain values (text, numbers, times
as text, `None`), and answers with one of the answer types below. It is given no connection, no
clock and no setting, so the same view always gives the same answer, and core can compare a plugin's
answer with its own at identical facts (the shadow of W3). Core validates every answer (type,
length, no control character) and sends nothing from one that fails: a failure is a denial.

TIMES are text in UTC in ONE format, `YYYY-MM-DDTHH:MM:SS.mmmZ` (milliseconds, a trailing `Z`: what
`timeutil.to_iso` writes and `parse_iso` reads). A reader parses it once; two readers that parse the
same text compare equal.

The views carry the RAW inputs of the pure rules of `domain/nudge_policy.py` (counts, caps, times),
never core's verdict on them, so the plugin that takes the decision over can evaluate the rules
itself, and the shadow can compare its answer with core's. The plugin owns the policy AND the words
(`compose_nudge`: wording, recipients and grouping); core executes and validates.

Nothing here reads the server. The views are what `watchdog.Facts`, `nudge_policy` and
`nudge_text` are made of today."""

import dataclasses
import types
import typing
from dataclasses import dataclass
from typing import Any, Literal

# The decision hooks, by name: no plugin registers one until the slice that calls them (W3), and
# then only the built-in `watchdog-nudge` (`plugins.hook_load.collect` refuses the rest). A test
# holds this set equal to the names of `specs.DECISION_SPECS`.
DECISION_HOOKS = frozenset({"on_observation", "on_planned_scan", "delivery_check", "compose_nudge"})


@dataclass(frozen=True)
class SendGate:
    """The raw inputs of `nudge_policy.send_block_reasons` for one ticket, now: why a nudge must
    wait is computed from these, by the plugin, not handed over as a result."""

    open_delivery: bool
    last_stall_nudge_at: str | None
    agent_nudges_last_hour: int
    tick_nudges: int
    agent_cap_per_hour: int
    tick_cap: int
    joins_group: bool  # the lead already has a nudge in this tick
    group_full: bool  # this ticket's key would not fit the message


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
    gate: SendGate
    max_nudges: int
    renudge_min: int
    escalate_after_nudge_min: int


class ObservationAnswer:
    """Base of what `on_observation` answers: exactly `Intervene` or `Decline` (core refuses a bare
    base, or any other subclass)."""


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
    """One ticket that sits in Planned and may be due a notice. A ticket can be a candidate for
    both notices in one pass, so the notice (`level`) is part of the candidate and of the answer."""

    ticket_key: str
    level: Literal["agent", "coordinator"]  # the notice kind: who is told
    recipient: str  # who that notice would go to
    waiting_min: int
    threshold_min: int  # how long in Planned before this notice is due
    window_min: int  # at most one such notice per recipient in this many minutes
    last_notice_at: str | None = None  # the recipient's LAST Planned notice (this level), if any


@dataclass(frozen=True)
class PlannedBatch:
    """The candidates of one installation-wide Planned pass."""

    now: str
    candidates: tuple[PlannedCandidate, ...]


@dataclass(frozen=True)
class EligibleItem:
    ticket_key: str
    level: Literal["agent", "coordinator"]


@dataclass(frozen=True)
class Eligibility:
    """What `on_planned_scan` answers: the (ticket, notice) pairs of the batch that are eligible."""

    items: tuple[EligibleItem, ...]


@dataclass(frozen=True)
class DeliveryFacts:
    """A queued nudge or notice that core is about to send, settle or show. `gate` is the same raw
    input of the send rules as for an observation (`None` where core has no ticket gate to hand,
    for example a notice that names several tickets)."""

    reason: str  # the delivery reason or notification code (stalled, attention, planned_stale, ...)
    ticket_key: str
    now: str
    mode: Literal["off", "observe", "nudge"]
    gate: SendGate | None


class DeliveryAnswer:
    """Base of what `delivery_check` answers: exactly `Allow` or `Deny`."""


@dataclass(frozen=True)
class Allow(DeliveryAnswer):
    """The delivery may go on."""


@dataclass(frozen=True)
class Deny(DeliveryAnswer):
    """It may not (a missing or failing implementation is a denial as well)."""

    reason: str


@dataclass(frozen=True)
class NoticeMember:
    """One ticket a notice carries, with the numbers its line is made of."""

    ticket_key: str
    reminder: int  # nudges of this ticket so far (a line says "reminder N" from the second)
    quiet_since: str | None
    subtasks: str | None  # the open-subtask text of a parent, or None
    recipient: str = (
        ""  # who THIS ticket's line goes to by default (the explicit mapping a grouping is held to)
    )


@dataclass(frozen=True)
class ComposeInput:
    """Everything the words of one intervention or notice are made of (`nudge_text` today): the
    kind of line, the tickets it carries and the numbers and names it prints. The plugin answers
    with the grouping and the text of each message."""

    kind: Literal[
        "stall", "attention", "unanswered", "alert", "planned_agent", "planned_coordinator"
    ]
    now: str
    prefix: str  # the line's start for a stall (`postman: [ev N]`)
    link: str  # the link a stall line ends with
    recipient: str  # who it goes to unless the plugin groups it differently
    members: tuple[NoticeMember, ...]
    who: str  # attention: the blocked lanes; unanswered and alert: the lead
    delivery_id: str | None
    code: str | None  # an alert's code (`uncertain`, `unroutable`)
    detail: str | None  # an alert's detail
    minutes: int  # how long it has been quiet or waiting
    threshold_min: int  # a Planned notice: how long in Planned
    holders: tuple[str, ...]  # a coordinator's Planned notice: who holds the tickets
    max_keys_chars: int  # characters of keys one message may hold


@dataclass(frozen=True)
class ComposedGroup:
    """One message: who it goes to, which of the input's tickets it carries, and its text."""

    recipient: str
    ticket_keys: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Composition:
    """What `compose_nudge` answers: the messages, grouping included. Core validates the text and
    the recipients and sends nothing from a group that fails."""

    groups: tuple[ComposedGroup, ...]


# ---- the published shape of the views (CL-859 W3a) ----------------------------------------------

# Every class of this module that a plugin reads or builds, in the order they are published.
VIEW_CLASSES: tuple[type, ...] = (
    SendGate,
    ObservationFacts,
    Intervene,
    Decline,
    PlannedCandidate,
    PlannedBatch,
    EligibleItem,
    Eligibility,
    DeliveryFacts,
    Allow,
    Deny,
    NoticeMember,
    ComposeInput,
    ComposedGroup,
    Composition,
)
# The classes a PLUGIN builds (its answers): a new REQUIRED field there would break a plugin that
# builds one; a new field of a class core builds (a fact the plugin only reads) is an addition.
PLUGIN_BUILT: frozenset[str] = frozenset(
    {
        "Intervene",
        "Decline",
        "EligibleItem",
        "Eligibility",
        "Allow",
        "Deny",
        "ComposedGroup",
        "Composition",
    }
)


def type_text(tp: Any) -> str:
    """ONE text for a type, however it is spelled: `Optional[X]`, `X | None` and `Union[X, None]`
    are the same text; the members of a union and of a `Literal` are sorted (`None` last)."""
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is Literal:
        return "Literal[" + ", ".join(sorted(repr(a) for a in args)) + "]"
    if origin is typing.Union or origin is types.UnionType:
        parts = sorted({type_text(a) for a in args if a is not type(None)})
        return " | ".join(parts + (["None"] if type(None) in args else []))
    if origin is tuple:
        return "tuple[" + ", ".join("..." if a is Ellipsis else type_text(a) for a in args) + "]"
    if tp is type(None):
        return "None"
    return getattr(tp, "__name__", str(tp))


def describe_views() -> dict[str, Any]:
    """`{Class: {"built_by": "core"|"plugin", "fields": {name: {"type": text, "required": bool}}}}`
    for every view class: what `hook-api.json` publishes under `views`, so the compatibility check
    can hold the shapes to additions only. A base class with no fields is published with none."""
    out: dict[str, Any] = {}
    for cls in VIEW_CLASSES:
        hints = typing.get_type_hints(cls)
        fields = {
            f.name: {
                "type": type_text(hints[f.name]),
                "required": f.default is dataclasses.MISSING
                and f.default_factory is dataclasses.MISSING,
            }
            for f in dataclasses.fields(cls)
        }
        out[cls.__name__] = {
            "built_by": "plugin" if cls.__name__ in PLUGIN_BUILT else "core",
            "fields": fields,
        }
    return out
