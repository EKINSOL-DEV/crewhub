"""Typed views for watchdog, release report and automation decisions.

A decision hook is PURE: it is given one of these views, made of plain values (text, numbers, times
as text, `None`), and answers with one of the answer types below. It is given no connection, no
clock and no setting, so the same view always gives the same answer, and core can compare a plugin's
answer with its own at identical facts (the shadow of W3). Core validates every answer (type,
length, no control character) and sends nothing from one that fails: a failure is a denial.

Watchdog times use UTC text with milliseconds and a trailing Z in `YYYY-MM-DDTHH:MM:SS.mmmZ`
format, as written by `timeutil.to_iso` and read by `parse_iso`. Release reports use the UTC day.

The watchdog views carry the inputs of `domain/nudge_policy.py` (counts, caps, times).
The plugin evaluates the rules itself and the shadow compares its answer with core's.
The plugin chooses the wording, recipients and grouping in `compose_nudge`. Core validates
and executes each decision. The report views carry only display facts and plain text."""

import collections.abc
import dataclasses
import enum
import sys
import types
import typing
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

# Every decision name is reserved.
# The loader and dispatcher use the explicit pairs below to decide which ones can run.
DECISION_HOOKS = frozenset(
    {
        "on_observation",
        "on_planned_scan",
        "delivery_check",
        "compose_nudge",
        "compose_release_report",
        "plan_automations",
        "plan_scheduled_slot",
        "check_scheduled_task",
        "plan_deploy",
        "plan_release",
        "plan_milestone",
    }
)
# Each genuine built-in may implement only its own decisions. Tests pin both lists.
DECISION_OWNERS = frozenset(
    {
        "watchdog-nudge",
        "release-report",
        "automations",
        "scheduled-tasks",
        "deploy",
        "releases",
        "milestones",
    }
)
# Being eligible for one decision never authorises another. Keep the names above reserved even
# if a pair is omitted, so neither the generic caller nor a plugin can take an unowned decision.
DECISION_OWNER_BY_HOOK = types.MappingProxyType(
    {
        "on_observation": "watchdog-nudge",
        "on_planned_scan": "watchdog-nudge",
        "delivery_check": "watchdog-nudge",
        "compose_nudge": "watchdog-nudge",
        "compose_release_report": "release-report",
        "plan_automations": "automations",
        "plan_scheduled_slot": "scheduled-tasks",
        "check_scheduled_task": "scheduled-tasks",
        "plan_deploy": "deploy",
        "plan_release": "releases",
        "plan_milestone": "milestones",
    }
)


def owns_decision(hook: str, feature_id: str) -> bool:
    """The loader and targeted caller require the same explicit pair."""
    return (
        hook in DECISION_HOOKS
        and feature_id in DECISION_OWNERS
        and DECISION_OWNER_BY_HOOK.get(hook) == feature_id
    )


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
    """Core reports onsets and resolutions. For an ongoing stall `observed` is `none`:
    the hook chooses between holding, nudging and escalating without core's answer."""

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


@dataclass(frozen=True, kw_only=True)
class Intervene(ObservationAnswer):
    """The watchdog should tell the lead: the next nudge, or the escalation to the coordinator."""

    kind: Literal["nudge", "escalate"]


@dataclass(frozen=True, kw_only=True)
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
    # the recipient's LAST Planned notice of EITHER level, if any: when it was last tried to be said
    # (`COALESCE(claimed_at, created_at)`); the window is one per recipient, whatever the level
    last_notice_at: str | None = None
    # the recipient has a Planned notice that is still waiting to be said (unsent and unclaimed): it
    # blocks another one however old it is (a recipient that cannot be reached gets no queue)
    notice_waiting: bool = False


@dataclass(frozen=True)
class PlannedBatch:
    """The candidates of one installation-wide Planned pass."""

    now: str
    candidates: tuple[PlannedCandidate, ...]


@dataclass(frozen=True, kw_only=True)
class EligibleItem:
    ticket_key: str
    level: Literal["agent", "coordinator"]


@dataclass(frozen=True, kw_only=True)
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


@dataclass(frozen=True, kw_only=True)
class Allow(DeliveryAnswer):
    """The delivery may go on."""


@dataclass(frozen=True, kw_only=True)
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
    recipient: str | None = (
        None  # who THIS ticket's line goes to by default (the mapping a grouping is held to)
    )
    project: str | None = None  # the project of the ticket: a message never mixes two projects
    # an attention notice, per ticket (each lead has its own blocked lanes and agent): the blocked
    # lanes' names, and the agent when none is blocked; unset: the input's own
    blocked_names: tuple[str, ...] = ()
    who: str | None = None
    delivery_id: str | None = None  # unanswered notices are grouped by their original delivery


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
    # a stall: when the DELIVERY was made; the quiet minutes are counted to it, so a retry later
    # repeats the same line. None: counted to `now`.
    created_at: str | None = None
    # an attention notice: the blocked lanes' names (the notice names the first three); empty: it
    # names `who` (the agent), and `who` empty: "lane"
    blocked_names: tuple[str, ...] = ()
    # the conditions under which core says nothing, decided by the caller from the stored rows:
    # an attention notice whose dedupe key is not `t:<ticket>:<episode>:attention`, and an alert
    # of a delivery that is not a stall's
    episode_valid: bool = True
    stalled_delivery: bool = True
    # Before rendering, group the flat candidates and return recipients and ordered keys with
    # empty text. The ordinary rendering question still compares every word of each line.
    grouping_only: bool = False


@dataclass(frozen=True, kw_only=True)
class ComposedGroup:
    """One message: who it goes to, which of the input's tickets it carries, and its text."""

    recipient: str
    ticket_keys: tuple[str, ...]
    text: str


@dataclass(frozen=True, kw_only=True)
class Composition:
    """What `compose_nudge` answers: the messages, grouping included. Core validates the text and
    the recipients and sends nothing from a group that fails."""

    groups: tuple[ComposedGroup, ...]


def _report_text(value: str, limit: int) -> bool:
    """Bound each plain text field before reading its characters."""
    return (
        type(value) is str
        and len(value) <= limit
        and all(
            unicodedata.category(c)[0] != "C" and unicodedata.category(c) not in ("Zl", "Zp")
            for c in value
        )
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseReportFacts:
    """Display facts prepared by core after redaction, in published order."""

    label: str
    day: str
    count: int
    members: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if not _report_text(self.label, 80):
            raise ValueError("Invalid release report label")
        if type(self.day) is not str or len(self.day) != 10:
            raise ValueError("Invalid release report day")
        try:
            day = date.fromisoformat(self.day)
        except ValueError:
            raise ValueError("Invalid release report day") from None
        if day.isoformat() != self.day:
            raise ValueError("Invalid release report day")
        if (
            type(self.count) is not int
            or not 0 <= self.count <= sys.maxsize
            or type(self.members) is not tuple
            or len(self.members) != min(self.count, 50)
        ):
            raise ValueError("Invalid release report preview")
        for member in self.members:
            if (
                type(member) is not tuple
                or len(member) != 2
                or not _report_text(member[0], 40)
                or not _report_text(member[1], 120)
            ):
                raise ValueError("Invalid release report member")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseReportComposition:
    """Plain report text. Core builds the rich document and chooses the keys-only fallback."""

    title: str
    summary: str
    lines: tuple[str, ...]
    bullets: tuple[str, ...]
    keys_only: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not _report_text(self.title, 120)
            or not self.title.strip()
            or not _report_text(self.summary, 500)
            or not self.summary.strip()
            or type(self.lines) is not tuple
            or not 1 <= len(self.lines) <= 2
            or any(not _report_text(line, 500) or not line.strip() for line in self.lines)
        ):
            raise ValueError("Invalid release report text")
        if (
            type(self.bullets) is not tuple
            or type(self.keys_only) is not tuple
            or len(self.bullets) != len(self.keys_only)
            or len(self.bullets) > 50
            or any(not _report_text(item, 161) for item in self.bullets)
            or any(not _report_text(key, 40) for key in self.keys_only)
        ):
            raise ValueError("Invalid release report list")


@dataclass(frozen=True, kw_only=True)
class AutomationAction:
    """The index in the rule identifies the stored action. Only local references cross the hook.

    None means the ticket's creator for ask_person and an unavailable lead for ask or send_to.
    """

    kind: str
    target: int | None
    skill: int | None


@dataclass(frozen=True, kw_only=True)
class AutomationRule:
    """The index in the incoming tuple breaks ties in position, in stored ID order."""

    position: int
    when: tuple[int, ...]
    filters: tuple[int, ...]
    actions: tuple[AutomationAction, ...]
    stop_after: bool
    has_checklist: bool


@dataclass(frozen=True, kw_only=True)
class AutomationFacts:
    """One event, up to 50 enabled rules and only the resources those rules reference.

    A condition has the same positive integer in a rule and in the current facts iff the
    field and value are identical. A missing from-status condition matches any source.
    Resource references only have meaning within this call. Each agent entry holds its
    reference, enabled, lead, external and project membership flags, in that order.
    """

    conditions: tuple[int, ...]
    rules: tuple[AutomationRule, ...]
    allowed_labels: tuple[int, ...]
    ticket_labels: tuple[int, ...]
    agents: tuple[tuple[int, bool, bool, bool, bool], ...]
    skills: tuple[int, ...]
    people: tuple[int, ...]
    creator: int | None
    waiting_on: int | None
    waiting_on_person: bool
    ticket_open: bool


@dataclass(frozen=True, kw_only=True)
class AutomationDecision:
    """Ordered rule indices, results and one bit per stored action of a matching rule.

    No action can be added, edited or reordered. Core checks indices, count, order,
    results and all bits against the plan for the original event before accepting parity.
    """

    rules: tuple[tuple[int, str, tuple[bool, ...]], ...]

    def __post_init__(self) -> None:
        if type(self.rules) is not tuple or len(self.rules) > 50:
            raise ValueError("Invalid automation plan")
        seen: set[int] = set()
        for item in self.rules:
            if type(item) is not tuple or len(item) != 3:
                raise ValueError("Invalid rule decision")
            index, result, actions = item
            if (
                type(index) is not int
                or not 0 <= index < 50
                or index in seen
                or type(result) is not str
                or result not in ("would_act", "not_touched", "stopped")
                or type(actions) is not tuple
                or len(actions) > 5
                or (result == "would_act") != bool(actions)
                or any(type(a) is not bool for a in actions)
            ):
                raise ValueError("Invalid rule decision")
            seen.add(index)


@dataclass(frozen=True, kw_only=True)
class ScheduledFacts:
    """One due slot of a scheduled task, without its name, instruction, agent or time."""

    interval_seconds: int
    grace_seconds: int  # an interval this long or longer can wait for a busy agent
    target_problem: str | None  # why the agent or lane cannot be the target
    target_state: str  # `free`, `busy` or `not_running`
    open_run: bool
    hour_count: int
    hour_limit: int
    day_count: int
    day_limit: int


@dataclass(frozen=True, kw_only=True)
class ScheduledDecision:
    """`None` runs the slot; a reason skips it. Core refuses a reason that is not true."""

    skip: str | None

    def __post_init__(self) -> None:
        if self.skip is not None and (type(self.skip) is not str or not 1 <= len(self.skip) <= 40):
            raise ValueError("Invalid slot skip reason")


@dataclass(frozen=True, kw_only=True)
class ScheduledTaskFacts:
    """The lengths and numbers of a task that is saved. No name, instruction or agent."""

    name_length: int  # 0: there is no name
    name_plain: bool
    instruction_length: int  # 0: there is none
    instruction_plain: bool
    on_builder: bool
    may_produce: int
    other_tasks: int
    runs_per_hour: int  # in its busiest hour; 0: the schedule itself is refused
    runs_per_day: int  # with every other task that is on; 0: this one is not on
    name_max: int
    instruction_max: int
    tasks_max: int
    hour_max: int
    day_max: int


@dataclass(frozen=True, kw_only=True)
class ScheduledProposalFacts:
    """How many proposals there are when a lead makes one more."""

    open_of_lead: int
    today_of_lead: int
    open_in_project: int
    open_of_lead_max: int
    today_of_lead_max: int
    open_in_project_max: int


@dataclass(frozen=True, kw_only=True)
class ScheduledTaskCheck:
    """The codes of the rules that are broken; none is a good task."""

    broken: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.broken) is not tuple or len(self.broken) > 20:
            raise ValueError("Invalid list of broken rules")
        if any(type(code) is not str or not 1 <= len(code) <= 40 for code in self.broken):
            raise ValueError("Invalid code of a broken rule")


@dataclass(frozen=True, kw_only=True)
class DeployFacts:
    """One existing request. The host checks actor, revision and lease separately."""

    operation: Literal["claim", "cancel", "report"]
    current: str
    report_state: str = ""
    outcome: str | None = None
    claimed_by_actor: bool = False
    matches_pin: bool = False


def _one_result(
    action: str | None, refusal: str | None, allowed: set[str], errors: set[str]
) -> None:
    if action is None and type(refusal) is str and refusal in errors:
        return
    if refusal is None and type(action) is str and action in allowed:
        return
    raise ValueError("Expected one known transition or refusal")


@dataclass(frozen=True, kw_only=True)
class DeployDecision:
    """The next deploy state or one refusal. Only the host can move tickets."""

    state: str | None = None
    refusal: str | None = None

    def __post_init__(self) -> None:
        _one_result(
            self.state,
            self.refusal,
            {"running", "cancelling", "cancelled", "done", "failed", "refused"},
            {
                "not_requested",
                "deploy_cancelling",
                "deploy_closed",
                "validation_error",
                "not_claimer",
                "not_cancelling",
                "sha_mismatch",
            },
        )


@dataclass(frozen=True, kw_only=True)
class ReleaseFacts:
    """Publication prerequisites without notes, version text, contacts or repository details."""

    operation: Literal["request", "withdraw", "publish"]
    published: bool
    open_request: bool
    silent: bool = False
    can_deliver: bool = False
    admin_force: bool = False
    has_notes: bool = False
    has_members: bool = False
    version_required: bool = False
    has_version: bool = False


@dataclass(frozen=True, kw_only=True)
class ReleaseDecision:
    """One request or publication action. A repeated request can be unchanged."""

    action: str | None = None
    refusal: str | None = None

    def __post_init__(self) -> None:
        _one_result(
            self.action,
            self.refusal,
            {"request", "request_silently", "withdraw", "publish", "unchanged"},
            {
                "release_published",
                "no_release_lead",
                "publish_not_requested",
                "notes_required",
                "nothing_to_release",
                "version_required",
            },
        )


@dataclass(frozen=True, kw_only=True)
class MilestoneFacts:
    """A state change or one hand-off candidate after the host checks project and actor."""

    operation: Literal["change", "handoff"]
    current: str
    wanted: str | None = None
    edits: bool = False
    archived: bool = False
    ticket_status: str = ""
    assigned_elsewhere: bool = False
    waiting: bool = False
    carrier: bool = False


@dataclass(frozen=True, kw_only=True)
class MilestoneDecision:
    """The next milestone state, hand-off eligibility, or one exclusion reason."""

    action: str | None = None
    refusal: str | None = None

    def __post_init__(self) -> None:
        _one_result(
            self.action,
            self.refusal,
            {"planned", "active", "done", "cancelled", "handoff"},
            {
                "transition",
                "milestone_closed",
                "archived",
                "planned",
                "in_progress",
                "review",
                "done",
                "assigned_other",
                "waiting",
                "carrier",
            },
        )


# The EXACT classes a decision hook may answer (CL-859 W3b): a bare answer base or any other
# subclass
# of it is refused by `run_targeted`, because a caller reads "not a Deny" as "send".
ANSWER_TYPES: dict[str, tuple[type, ...]] = {
    "on_observation": (Intervene, Decline),
    "on_planned_scan": (Eligibility,),
    "delivery_check": (Allow, Deny),
    "compose_nudge": (Composition,),
    "compose_release_report": (ReleaseReportComposition,),
    "plan_automations": (AutomationDecision,),
    "plan_scheduled_slot": (ScheduledDecision,),
    "check_scheduled_task": (ScheduledTaskCheck,),
    "plan_deploy": (DeployDecision,),
    "plan_release": (ReleaseDecision,),
    "plan_milestone": (MilestoneDecision,),
}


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
    ReleaseReportFacts,
    ReleaseReportComposition,
    AutomationAction,
    AutomationRule,
    AutomationFacts,
    AutomationDecision,
    ScheduledFacts,
    ScheduledDecision,
    ScheduledTaskFacts,
    ScheduledProposalFacts,
    ScheduledTaskCheck,
    DeployFacts,
    DeployDecision,
    ReleaseFacts,
    ReleaseDecision,
    MilestoneFacts,
    MilestoneDecision,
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
        "ReleaseReportComposition",
        "AutomationDecision",
        "ScheduledDecision",
        "ScheduledTaskCheck",
        "DeployDecision",
        "ReleaseDecision",
        "MilestoneDecision",
    }
)


def _lit(value: Any) -> str:
    if isinstance(value, enum.Enum):
        cls = type(value)
        return f"{cls.__module__}.{cls.__qualname__}.{value.name}"
    if value is None or type(value) in (str, bytes, int, bool):
        return repr(value)
    raise TypeError("a literal argument must be a value, not an unresolved type")


def type_text(tp: Any, refs: set[type] | None = None, _active: tuple[Any, ...] = ()) -> str:
    """ONE text for a type, however it is spelled, recursive for every parametrised type:
    `Optional[X]`, `X | None` and `Union[X, None]` are one text, `typing.List[X]` and `list[X]`
    are one text, the members of a union and of a `Literal` are sorted (`None` last), every other
    argument keeps its place. A `type X = ...` alias is resolved (a cycle is an error). A class
    that is not a builtin or of this module is named with its module. `refs` (when given)
    collects every plain class met. Refuse shapes that need type parameter substitution
    or a name lookup inside an alias instead of recording an incomplete description."""
    if tp is None or tp is type(None):
        return "None"
    if tp is Ellipsis:
        return "..."
    if isinstance(tp, list):  # the parameter list of a Callable
        return "[" + ", ".join(type_text(a, refs, _active) for a in tp) + "]"
    if isinstance(tp, typing.TypeAliasType):
        if tp.__type_params__:
            raise TypeError("a generic type alias cannot be published")
        if tp in _active:
            raise TypeError("a recursive type alias cannot be published")
        return type_text(tp.__value__, refs, (*_active, tp))
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is Literal:
        return "Literal[" + ", ".join(sorted({_lit(a) for a in args})) + "]"
    if origin is typing.Union or origin is types.UnionType:
        parts = sorted({type_text(a, refs, _active) for a in args if a is not type(None)})
        return " | ".join(parts + (["None"] if type(None) in args else []))
    if origin is not None:
        if isinstance(origin, typing.TypeAliasType) or dataclasses.is_dataclass(origin):
            raise TypeError("a parameterised alias or dataclass cannot be published")
        if origin is tuple and getattr(tp, "__args__", None) == ():
            return "tuple[()]"
        name = getattr(origin, "__name__", None)
        if origin is collections.abc.Set:
            name = "collections.abc.Set"
        if not isinstance(name, str):
            raise TypeError("a type that cannot be published")
        if not args:
            return name
        return name + "[" + ", ".join(type_text(a, refs, _active) for a in args) + "]"
    if isinstance(tp, type):
        if refs is not None:
            refs.add(tp)
        own = tp.__module__ in ("builtins", __name__)
        return tp.__name__ if own else f"{tp.__module__}.{tp.__qualname__}"
    raise TypeError("a type that cannot be published")


def describe_views() -> dict[str, Any]:
    """`{Class: {"built_by", "kw_only", "order", "base", "fields": {name: {"type", "required"}}}}`
    for every view class: what `hook-api.json` publishes under `views`, so the compatibility
    check can hold the shapes to additions only. `order` is the declared field order (the
    positional order of a view that is not `kw_only`); `base` is the answer base class a
    plugin-built view must be an instance of. A dataclass that a field refers to and that is not
    in `VIEW_CLASSES` is an error."""
    out: dict[str, Any] = {}
    refs: set[type] = set()
    for cls in VIEW_CLASSES:
        hints = typing.get_type_hints(cls)
        fields = dataclasses.fields(cls)
        params = cls.__dataclass_params__  # type: ignore[attr-defined]
        if not params.init or any(not f.init for f in fields):
            raise TypeError(f"{cls.__name__}: all fields must participate in the constructor")
        # A bare base name describes exactly one local, direct answer base. A deeper
        # hierarchy could move between decision results without changing that name.
        base = cls.__base__
        if (
            base is None
            or cls.__bases__ != (object,)
            and (
                base not in (ObservationAnswer, DeliveryAnswer)
                or cls.__bases__ != (base,)
                or base.__bases__ != (object,)
                or base.__module__ != __name__
            )
        ):
            raise TypeError(f"{cls.__name__}: unsupported view inheritance")
        class_kw_only = bool(params.kw_only)
        mixed = [f.name for f in fields if bool(f.kw_only) != class_kw_only]
        if (
            mixed
        ):  # it would change the constructor and `__match_args__` while the published flag stays
            raise TypeError(f"{cls.__name__}: a field is keyword-only unlike its class: {mixed}")
        out[cls.__name__] = {
            "built_by": "plugin" if cls.__name__ in PLUGIN_BUILT else "core",
            "kw_only": class_kw_only,
            "order": [f.name for f in fields],
            "base": base.__name__ if base is not object else None,
            "fields": {
                f.name: {
                    "type": type_text(hints[f.name], refs),
                    "required": f.default is dataclasses.MISSING
                    and f.default_factory is dataclasses.MISSING,
                }
                for f in fields
            },
        }
    outside = sorted(
        c.__name__ for c in refs if dataclasses.is_dataclass(c) and c not in VIEW_CLASSES
    )
    if outside:
        raise TypeError(f"a view refers to a dataclass that is not in VIEW_CLASSES: {outside}")
    return out
