"""The lane-watch probe's batch and its answer (CL-82 K2a; PLAN-crewhub-loops-wake §3g, §3i, §4.2).

Structured evidence only: states, ids, counts, a signal kind and rule id. No screen text is part
of the contract: `contextLine` is the status line the probe already uploads, used to name a ticket
key and never quoted in a wake.
"""

import re
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.ids import PANE_ID_RE, PRINCIPAL_ID_RE
from crewhub_loops.timeutil import parse_iso, to_iso

MAX_LANES = 300
MAX_SESSIONS = 8
MAX_BODY_BYTES = 256 * 1024

LaneStatus = Literal["working", "idle", "done", "blocked", "unknown"]
JobsState = Literal["known_zero", "positive", "unknown"]
GateMatch = Literal["pid", "label", "none"]
SignalKind = Literal["dialog", "question", "capacity", "model_switch", "error"]
AlertKind = Literal[
    "blocked", "capacity", "model_switch", "question", "error", "quiet", "blocked_reminder"
]
AlertState = Literal["open", "delivered", "resolved", "suppressed"]

HOST_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,62}$")
SESSION_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
RULE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
ERROR_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _match(pattern: re.Pattern[str]) -> "AfterValidator":
    def check(value: str | None) -> str | None:
        if value is not None and not pattern.fullmatch(value):
            raise ValueError("does not match the expected shape")
        return value

    return AfterValidator(check)


Host = Annotated[str, Field(max_length=63), _match(HOST_RE)]
Session = Annotated[str, Field(max_length=32), _match(SESSION_RE)]
Name = Annotated[str, Field(max_length=32), _match(PRINCIPAL_ID_RE)]
Pane = Annotated[str, Field(max_length=24), _match(PANE_ID_RE)]
Rule = Annotated[str, Field(max_length=41), _match(RULE_RE)]
Token = Annotated[str, Field(max_length=80), _match(TOKEN_RE)]
Count = Annotated[int, Field(strict=True, ge=0, le=10_000_000)]
AGENT_SESSION_RE = re.compile(r"^[A-Za-z0-9._:-]{0,80}$")


def _time(value: str) -> str:
    """A timestamp with an offset, normalised to the millisecond `Z` form the rows compare in."""
    try:
        parsed = parse_iso(value)
    except (ValueError, OverflowError):
        raise ValueError("not an ISO-8601 time with an offset") from None
    if "T" not in value or (value[-1] != "Z" and "+" not in value[10:] and "-" not in value[10:]):
        raise ValueError("not an ISO-8601 time with an offset")
    if not 1970 <= parsed.year <= 2999:  # `to_iso` does not zero-pad a year below 1000
        raise ValueError("not a plausible time")
    return to_iso(parsed)


Time = Annotated[str, Field(min_length=20, max_length=32), AfterValidator(_time)]
AgentSession = Annotated[str, Field(max_length=80), _match(AGENT_SESSION_RE)]


class ObservedJobs(Request):
    state: JobsState
    count: Annotated[int | None, Field(strict=True, ge=0, le=1000)] = None
    observed_at: Time | None = None


class ObservedGate(Request):
    waiting: bool = False
    match: GateMatch = "none"


class ObservedSignal(Request):
    kind: SignalKind
    rule: Rule
    observed_at: Time


class ObservedLane(Request):
    session: Session
    name: Name
    pane: Pane
    agent_session: AgentSession = ""
    status: LaneStatus
    seq: Count
    seq_gap: Count = 0
    observed_at: Time
    jobs: ObservedJobs = ObservedJobs(state="unknown")
    gate: ObservedGate = ObservedGate()
    signal: ObservedSignal | None = None
    # True when this observation includes a screen read: then `signal: null` means "nothing on the
    # screen" (it clears a pending signal and ends an open signal alert). False: not read, or not
    # readable: the signal state is left as it was.
    signal_read: bool = False
    context_line: Annotated[str, Field(max_length=200)] = ""


class ObservedSession(Request):
    session: Session
    ok: bool
    error: Annotated[str | None, Field(max_length=40), _match(ERROR_RE)] = None
    lanes: Count = 0


class LaneObservations(Request):
    host: Host
    sweep_at: Time
    sweep_ms: Annotated[int, Field(strict=True, ge=0, le=600_000)]
    full: bool = False
    parser_version: Token | None = None
    sessions: Annotated[list[ObservedSession], Field(max_length=MAX_SESSIONS)]
    skipped_reads: Count = 0
    spool_rows: Count = 0
    # Rows the watcher compacted away to fit its spool. The server's total of them is a LOWER BOUND:
    # a crash or an out-of-order delivery may undercount it; the exact count is in the watcher's
    # journal (one line per compaction).
    compacted_rows: Count = 0
    overflow: bool = False
    gate_status: Literal["ok", "missing"] | None = (
        None  # K3b: can the watcher ask `ekinsol-gate-slot`? (absent: not checked yet)
    )
    lanes: Annotated[list[ObservedLane], Field(max_length=MAX_LANES)]


class AlertOut(Response):
    id: str
    kind: AlertKind
    state: AlertState
    suppressed_reason: str | None = None


UNWATCHED_MAX = (
    20  # CL-735: at most this many unwatched session names in one answer; the rest is a count
)


class LaneObservationsResult(Response):
    accepted: int
    stale: int
    alerts: list[AlertOut]
    # CL-735 (the coordinator's yes, with his conditions): the herdr sessions the server knows from
    # its agents (a lead or a router, enabled, not external) and its projects (not archived) that
    # this batch does NOT name. ONLY the names: never an agent, a project or a host. Each name
    # matches a session name's rule (`project_rules.SESSION_RE`, rule 1 of CL-734); sorted; at most
    # UNWATCHED_MAX, `unwatchedMore` counts the rest. None when the batch names no session at all
    # (the spool's count-only batch, the overflow heartbeat): it says nothing about what is watched.
    # The lane watch logs each name once when the set changes; it adds nothing to its own list.
    unwatched_sessions: list[str] | None = None
    unwatched_more: int = 0


class LaneJobsOut(Response):
    state: JobsState
    count: int | None = None


class LaneStateOut(Response):
    """One lane as the watcher last saw it, with the label a lead reads. No screen text."""

    host: str
    session: str
    name: str
    pane: str
    status: LaneStatus
    label: str
    status_since: str
    minutes: int
    jobs: LaneJobsOut
    gate_waiting: bool
    lead_id: str | None = None
    stale: bool


class LaneStateResponse(Response):
    lanes: list[LaneStateOut]
    watcher_age_s: int | None = None


class LaneAlertOut(Response):
    """An alert with its evidence (status, seq, jobs, gate, rule id, times), its decision and its
    delivery. Never a line of the worker's screen."""

    id: str
    display_seq: int
    host: str
    session: str
    name: str
    pane: str
    kind: str
    category: str
    state: AlertState
    suppressed_reason: str | None = None
    resolution: str | None = None
    lead_id: str | None = None
    ticket_key: str | None = None
    ticket_basis: str
    evidence: dict[str, Any]
    opened_at: str
    delivered_at: str | None = None
    resolved_at: str | None = None
    delivery_id: str | None = None
    delivery_state: str | None = None


class LaneAlertsResponse(Response):
    alerts: list[LaneAlertOut]


class LaneAlertResponse(Response):
    alert: LaneAlertOut


class LaneMarkRequest(Request):
    """`POST /api/lane-watch/ack`: the lane by name (a `session` and a `host` only narrow a name
    that two lanes share)."""

    name: Name
    session: Session | None = None
    host: Host | None = None


class LaneQuietRequest(LaneMarkRequest):
    """`POST /api/lane-watch/quiet`: no quiet wake for this lane for 1..240 minutes."""

    minutes: Annotated[int, Field(strict=True, ge=1, le=240)]


class LaneMarkResponse(Response):
    kind: Literal["ack", "quiet"]
    host: str
    session: str
    name: str
    until: str | None = None
