#!/usr/bin/env python3
"""The lane watch's sweep, pure (CL-97 K3a; PLAN-crewhub-loops-wake 3a, 3e, 3g, 5.1, 5.2).

No I/O, no clock, no herdr here: the caller (`scripts/lane-watch`) lists the sessions, reads the screens and gives
this module the results and `now` (epoch seconds), so a fake clock and a fake herdr drive every test.

    due_sessions(memo, sessions, now)        which sessions to list this sweep (a failing one backs off)
    parse_agent_list(text)                   herdr's `agent list` JSON -> [Agent] (None: not usable)
    step(memo, listings, now, ...) -> Step   the diff: observations without a signal, and the reads that are due
    finish(step, outcomes, now) -> (memo, Batch)
                                             the reads' outcomes folded in; `Batch.body(...)` is the PUT body

WHAT A READ SAYS. An outcome is `Outcome(signal)`: `signal` is the K1 `Signal` the screen shows, or None when the
screen was read and shows nothing (`signalRead: true, signal: null` clears a pending signal on the server and ends an
open signal alert). A screen that could not be read has NO outcome (`signalRead: false`): the server leaves its signal
state alone. A signal that this read did not see is never repeated.

WHEN A READ IS DUE (a lane that is not `working`): on entering the lane or a new status, when its `state_change_seq`
moved since the last read, and once more to confirm (a blocked or unknown lane, or a lane whose last read showed a
signal, is read twice per state). `blocked` and `unknown` come first (P1). The caller reads at most
`MAX_READS` per sweep within the budget; what is not read stays due and is counted (`skippedReads`).

THE FULL BATCH IS OWED after a start (the memo is empty and the server may still hold lanes that left meanwhile) and
is paid in the first sweep where EVERY configured session listed ok: a failed or waiting session keeps it owed, so a
worker that left during an outage is marked `gone` once the sessions are back.

A LANE THAT VANISHES from a listing that worked is kept for one sweep; the second sweep it is missing the batch is
`full` and the server marks it `gone`. A session whose listing failed keeps all its lanes (omission never means gone).
"""

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

STATUSES = ("working", "idle", "done", "blocked", "unknown")
P1_STATUSES = ("blocked", "unknown")
MAX_READS = 8  # per sweep
BACKOFF_FIRST = 3.0
BACKOFF_MAX = 60.0
CONTEXT_MAX = 200
MAX_READ_FAILS = 3  # a lane whose screen cannot be read is left alone until its seq moves
CONFIRM_READS = 2  # a signal counts after two reads in the same state (the server counts the sightings)
MISSING_SWEEPS = 2  # a lane gone from a working listing for this many sweeps is `gone`
MAX_LANES = 300  # the PUT cap
MAX_SESSIONS = 8
MAX_SEQ = 10_000_000  # the server's own bound
MAX_SWEEP_MS = 600_000
SIGNAL_KINDS = frozenset({"dialog", "question", "capacity", "model_switch", "error"})
QUIET_STATUSES = ("idle", "done")  # one family: an idle <-> done flip never restarts the quiet clock
JOBS_AFTER_S = 181.0  # a quiet lane gets its job count read this long after it went quiet (the server's rule is 180 s)
JOBS_REREAD_S = 30.0  # a quiet lane's count is read again this often, whatever it was (the server accepts a zero only if <= 30 s old)
GATE_MATCHES = frozenset({"pid", "none"})  # `label` is never produced: a label is free text of other lanes

# the server's own shapes (contracts/lanes.py): a lane that does not fit is not sent, never the whole batch
SESSION_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
PANE_RE = re.compile(r"^w[0-9A-Za-z]{1,6}:p[0-9A-Za-z]{1,8}$")  # a herdr pane id (CL-211), as ids.PANE_ID_PATTERN
AGENT_SESSION_RE = re.compile(r"^[A-Za-z0-9._:-]{0,80}$")
RULE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")

PARSER_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")  # the server's Token shape (contracts/lanes.py TOKEN_RE)

Key = tuple[str, str]  # (session, name)


def parser_version(signals: object, jobs: object) -> str:
    """The `parserVersion` of a batch: the versions of the two parsers in one token. Only `A-Za-z0-9._:-` is allowed (a `+`
    made the server reject EVERY batch as malformed); a version that would not fit is a bug found here, not on the wire."""
    text = f"signals-{signals}.{jobs}"
    if not PARSER_VERSION_RE.fullmatch(text):
        raise ValueError(f"parser version {text!r} does not fit the server's token shape")
    return text


@dataclass(frozen=True)
class Agent:
    """One entry of herdr's `agent list`, the fields the watch uses."""

    name: str
    status: str
    pane: str
    agent_session: str
    seq: int
    context: str


@dataclass(frozen=True)
class Listing:
    """What listing one session came to: its agents, or why it failed (a short code, never herdr's text)."""

    ok: bool
    agents: tuple[Agent, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class Outcome:
    """A screen that was read. `signal` has `.kind` and `.rule` (K1's Signal), or is None: nothing on the screen."""

    signal: Any | None = None
    jobs: tuple[str, int | None] | None = None  # (state, count) from the mode line of this screen; None: not read


@dataclass(frozen=True)
class LaneMemo:
    pane: str
    agent_session: str
    status: str
    seq: int
    reads_in_state: int = 0
    last_read_seq: int | None = None
    last_signal: tuple[str, str] | None = None  # (kind, rule) of the last read
    missing: int = 0  # consecutive sweeps absent from a listing that worked
    read_fails: int = 0  # reads attempted and not made (the screen could not be read): it sinks in the queue
    quiet_since: float | None = None  # when the lane went quiet (idle or done), by this watcher's clock; None while not quiet
    jobs: tuple[str, int | None, float] | None = None  # (state, count, read at) of the last job read in this quiet episode
    jobs_tried_at: float | None = None  # when a job read was last attempted (made or not): the next one waits


@dataclass(frozen=True)
class SessionMemo:
    fails: int = 0
    next_try: float = 0.0


@dataclass(frozen=True)
class Memo:
    lanes: Mapping[Key, LaneMemo] = field(default_factory=dict)
    sessions: Mapping[str, SessionMemo] = field(default_factory=dict)
    full_owed: bool = True  # the full batch (the state a restart owes the server) goes out in a sweep where EVERY session listed ok


@dataclass(frozen=True)
class ReadRequest:
    session: str
    name: str
    priority: int  # 1: blocked and unknown, 2: the rest
    reason: str  # transition | changed | confirm | jobs
    fails: int = 0  # reads of this lane that could not be made, in a row: a lane that never reads sinks
    jobs: bool = False  # this read also gives the job count (a quiet lane past 181 s): one screen serves both

    @property
    def key(self) -> Key:
        return (self.session, self.name)


@dataclass(frozen=True)
class Obs:
    """One lane as the batch carries it (before the reads are folded in)."""

    session: str
    name: str
    pane: str
    agent_session: str
    status: str
    seq: int
    seq_gap: int
    context: str
    signal: tuple[str, str] | None = None
    signal_read: bool = False
    jobs: tuple[str, int | None, float] | None = None  # (state, count, read at): carried until the next job read
    gate_match: str = "none"  # `pid` when the gate queue proves this lane waits in it

    def json(self, observed_at: str) -> dict[str, Any]:
        out: dict[str, Any] = {
            "session": self.session,
            "name": self.name,
            "pane": self.pane,
            "agentSession": self.agent_session,
            "status": self.status,
            "seq": self.seq,
            "seqGap": self.seq_gap,
            "observedAt": observed_at,
            "jobs": self.jobs_json(),
            "gate": {"waiting": self.gate_match == "pid", "match": self.gate_match},
            "signalRead": self.signal_read,
            "contextLine": self.context,
        }
        if self.signal is not None:
            out["signal"] = {"kind": self.signal[0], "rule": self.signal[1], "observedAt": observed_at}
        return out

    def jobs_json(self) -> dict[str, Any]:
        """`{state, count, observedAt}` of the last job read of this quiet episode; `unknown` for a lane that has none."""
        if self.jobs is None or self.status not in QUIET_STATUSES:
            return {"state": "unknown"}
        state, count, read_at = self.jobs
        out: dict[str, Any] = {"state": state, "observedAt": iso(read_at)}
        if count is not None:
            out["count"] = count
        return out


@dataclass(frozen=True)
class Step:
    """The first half of a sweep: the new memo (reads not folded in yet), the observations and what to read."""

    memo: Memo
    observations: tuple[Obs, ...]
    reads: tuple[ReadRequest, ...]
    coverage: tuple[tuple[str, bool, str | None, int], ...]  # (session, ok, error, lanes)
    full: bool
    invalid: int  # agents that do not fit the server's shapes (not sent)
    over_cap: int = 0  # agents left out of this sweep because the batch holds 300 lanes


@dataclass(frozen=True)
class Batch:
    observed_at: str
    observations: tuple[Obs, ...]
    coverage: tuple[tuple[str, bool, str | None, int], ...]
    full: bool
    skipped_reads: int
    invalid: int

    def body(
        self, host: str, sweep_ms: int, parser_version: str | None, spool_rows: int, overflow: bool, gate_status: str | None = None
    ) -> dict[str, Any]:
        """The PUT body (plan 4.2). No screen text: states, ids, counts, a signal kind and a rule id."""
        body: dict[str, Any] = {
            "host": host,
            "sweepAt": self.observed_at,
            "sweepMs": min(MAX_SWEEP_MS, max(0, int(sweep_ms))),
            "full": self.full,
            "sessions": [
                {"session": s, "ok": ok, **({"error": err} if err else {}), "lanes": n}
                for s, ok, err, n in self.coverage
            ],
            "skippedReads": self.skipped_reads,
            "spoolRows": spool_rows,
            "overflow": overflow,
            "lanes": [obs.json(self.observed_at) for obs in self.observations[:MAX_LANES]],
        }
        if parser_version:
            body["parserVersion"] = parser_version
        if gate_status in ("ok", "missing"):
            body["gateStatus"] = gate_status  # the watcher's own state: can it ask the gate queue? (health shows it)
        return body


def iso(now: float) -> str:
    return datetime.fromtimestamp(now, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# -- the listing -------------------------------------------------------------------------------------


def _clean_context(value: Any) -> str:
    return _CONTROL.sub(" ", value)[:CONTEXT_MAX].strip() if isinstance(value, str) else ""


def parse_agent_list(text: str) -> tuple[Agent, ...] | None:
    """`herdr agent list` output -> agents; None when it is not the expected JSON (a failed listing).
    An agent that is not a usable object is skipped; a status herdr may add later reads as `unknown`."""
    try:
        data = json.loads(text)
        agents = data["result"]["agents"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(agents, list):
        return None
    out = []
    for raw in agents:
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            continue
        status = raw.get("agent_status")
        seq = raw.get("state_change_seq")
        session = raw.get("agent_session")
        value = session.get("value") if isinstance(session, dict) else ""
        tokens = raw.get("tokens")
        out.append(
            Agent(
                name=raw["name"],
                status=status if status in STATUSES else "unknown",
                pane=raw.get("pane_id") if isinstance(raw.get("pane_id"), str) else "",
                agent_session=value if isinstance(value, str) else "",
                seq=min(seq, MAX_SEQ) if type(seq) is int and seq >= 0 else 0,
                context=_clean_context(tokens.get("context") if isinstance(tokens, dict) else None),
            )
        )
    return tuple(out)


def due_sessions(memo: Memo, sessions: Sequence[str], now: float) -> list[str]:
    """The sessions to list now: one that failed waits out its backoff (3 s, doubling, at most 60 s)."""
    return [s for s in sessions if memo.sessions.get(s, SessionMemo()).next_try <= now]


# -- the diff ----------------------------------------------------------------------------------------


def _fits(session: str, agent: Agent) -> bool:
    return bool(
        SESSION_RE.fullmatch(session)
        and NAME_RE.fullmatch(agent.name)
        and PANE_RE.fullmatch(agent.pane)
        and AGENT_SESSION_RE.fullmatch(agent.agent_session)
    )


def _read_due(prev: LaneMemo | None, agent: Agent) -> str | None:
    if agent.status == "working":
        return None
    if prev is None or (prev.pane, prev.agent_session, prev.status) != (agent.pane, agent.agent_session, agent.status):
        return "transition"
    if prev.read_fails >= MAX_READ_FAILS:
        return "changed" if agent.seq != prev.seq else None
    if prev.last_read_seq is not None and agent.seq != prev.last_read_seq:
        return "changed"
    if prev.reads_in_state < CONFIRM_READS and (agent.status in P1_STATUSES or prev.last_signal is not None):
        return "confirm"
    if prev.last_read_seq is None:
        return "confirm"
    return None


def step(
    memo: Memo,
    listings: Mapping[str, Listing],
    now: float,
    *,
    sessions: Sequence[str],
) -> Step:
    """Fold this sweep's listings into the memo. `listings` has the sessions that were listed (see `due_sessions`);
    a configured session without a listing is in backoff. Nothing is committed to disk here."""
    sessions = [s for s in sessions if SESSION_RE.fullmatch(s)][:MAX_SESSIONS]  # the server's own shapes
    lanes = dict(memo.lanes)
    session_memos = dict(memo.sessions)
    observations: list[Obs] = []
    reads: list[ReadRequest] = []
    coverage: list[tuple[str, bool, str | None, int]] = []
    invalid = 0
    over_cap = 0
    for session in sessions:
        listing = listings.get(session)
        if listing is None:
            coverage.append((session, False, "backoff", 0))
            continue
        if not listing.ok:
            fails = session_memos.get(session, SessionMemo()).fails + 1
            wait = min(BACKOFF_FIRST * 2 ** (fails - 1), BACKOFF_MAX)
            session_memos[session] = SessionMemo(fails=fails, next_try=now + wait)
            coverage.append((session, False, listing.error or "failed", 0))
            continue
        session_memos[session] = SessionMemo()
        seen: set[Key] = set()
        for agent in listing.agents:
            if not _fits(session, agent):
                invalid += 1
                continue
            key = (session, agent.name)
            if len(observations) >= MAX_LANES:
                over_cap += 1  # not sent, not in the memo, not read: it is simply not part of this sweep
                continue
            if key in seen:  # herdr never lists a name twice; if it does, the first one stands
                invalid += 1
                continue
            seen.add(key)
            prev = lanes.get(key)
            same = prev is not None and (prev.pane, prev.agent_session) == (agent.pane, agent.agent_session)
            gap = max(0, agent.seq - prev.seq - 1) if same and prev is not None and agent.seq > prev.seq else 0
            reason = _read_due(prev if same else None, agent)
            # the quiet episode: idle and done are one family, so a flip between them keeps the clock and the job count
            quiet = agent.status in QUIET_STATUSES
            episode = prev if same and prev is not None and quiet and prev.status in QUIET_STATUSES else None
            quiet_since = (episode.quiet_since if episode is not None and episode.quiet_since is not None else now) if quiet else None
            jobs = episode.jobs if episode is not None else None
            jobs_tried_at = episode.jobs_tried_at if episode is not None else None
            jobs_due = (
                quiet
                and quiet_since is not None
                and now - quiet_since >= JOBS_AFTER_S
                and now - max(jobs[2] if jobs else 0.0, jobs_tried_at or 0.0) >= JOBS_REREAD_S
            )
            if reason:
                fails = prev.read_fails if same and prev is not None and prev.status == agent.status else 0
                reads.append(
                    ReadRequest(session, agent.name, 1 if agent.status in P1_STATUSES else 2, reason, fails, jobs_due)
                )
            elif jobs_due:
                reads.append(ReadRequest(session, agent.name, 3, "jobs", 0, True))  # P3: after every signal read
            carried = prev if same and prev is not None and prev.status == agent.status else None
            if reason == "changed":  # the screen moved on: what it shows now needs its own two reads
                carried = replace(carried, reads_in_state=0, last_signal=None, read_fails=0) if carried else None
            lanes[key] = LaneMemo(
                pane=agent.pane,
                agent_session=agent.agent_session,
                status=agent.status,
                seq=agent.seq,
                reads_in_state=carried.reads_in_state if carried else 0,
                last_read_seq=carried.last_read_seq if carried else None,
                last_signal=carried.last_signal if carried else None,
                read_fails=carried.read_fails if carried else 0,
                quiet_since=quiet_since,
                jobs=jobs,
                jobs_tried_at=jobs_tried_at,
            )
            observations.append(
                Obs(session, agent.name, agent.pane, agent.agent_session, agent.status, agent.seq, gap, agent.context, jobs=jobs)
            )
        count = len(seen)
        for key in [k for k in lanes if k[0] == session and k not in seen]:
            lanes[key] = replace(lanes[key], missing=lanes[key].missing + 1)
        coverage.append((session, True, None, count))
    reads.sort(key=lambda r: (r.priority, r.fails, r.session, r.name))
    # `full` lets the server mark the lanes absent from an ok session `gone`. A lane that is only just missing
    # (one sweep) is kept and not sent, so a full batch waits until no lane is in that state; the lanes that have
    # been missing long enough stay in the memo (as pending `gone`) until that batch goes out.
    blinking = any(0 < lane.missing < MISSING_SWEEPS for lane in lanes.values())
    ended = [key for key, lane in lanes.items() if lane.missing >= MISSING_SWEEPS]
    # a batch that does not hold every lane (over the cap) must not make the others `gone`
    all_ok = bool(sessions) and all(ok for _, ok, _, _ in coverage)
    paying = memo.full_owed and all_ok  # a failed or waiting session keeps the full batch owed: its lanes are unknown
    full = not over_cap and (paying or (bool(ended) and not blinking))
    if full:
        for key in ended:
            del lanes[key]
    return Step(
        memo=Memo(lanes=lanes, sessions=session_memos, full_owed=memo.full_owed and not (full and all_ok)),
        observations=tuple(observations),
        reads=tuple(reads),
        coverage=tuple(coverage),
        full=full,
        invalid=invalid,
        over_cap=over_cap,
    )


def finish(
    step_: Step,
    outcomes: Mapping[Key, Outcome],
    now: float,
    attempted: Collection[Key] | None = None,
    gates: Mapping[Key, str] | None = None,
    skipped: int = 0,
) -> tuple[Memo, Batch]:
    """Fold the reads that were made into the observations and the memo. A due read without an outcome (not made:
    over budget, or the screen could not be read) leaves the lane due, and its observation says `signalRead: false`."""
    lanes = dict(step_.memo.lanes)
    observations = []
    tried = {r.key for r in step_.reads} if attempted is None else set(attempted)
    for key in {r.key for r in step_.reads if r.jobs} & tried:  # a job read was attempted: the next one waits 30 s
        outcome = outcomes.get(key)
        lane = lanes[key]
        jobs = lane.jobs
        if outcome is not None and outcome.jobs is not None:
            jobs = (outcome.jobs[0], outcome.jobs[1], now)
        lanes[key] = replace(lane, jobs=jobs, jobs_tried_at=now)
    for obs in step_.observations:
        key = (obs.session, obs.name)
        outcome = outcomes.get(key)
        signal = None
        valid = outcome is not None
        if outcome is not None and outcome.signal is not None:
            kind, rule = str(outcome.signal.kind), str(outcome.signal.rule)
            if kind in SIGNAL_KINDS and RULE_RE.fullmatch(rule):
                signal = (kind, rule)
            else:
                valid = False  # not a signal the server knows: the read does not count
        if not valid:
            if obs.status == "working":  # nothing to read and nothing pending
                lanes[key] = replace(lanes[key], reads_in_state=0, last_read_seq=None, last_signal=None, read_fails=0)
            elif key in tried:
                lanes[key] = replace(lanes[key], read_fails=lanes[key].read_fails + 1)
            observations.append(_with_quiet(obs, lanes[key], gates, now))
            continue
        lane = lanes[key]
        lanes[key] = replace(
            lane, reads_in_state=lane.reads_in_state + 1, last_read_seq=obs.seq, last_signal=signal, read_fails=0
        )
        observations.append(_with_quiet(replace(obs, signal=signal, signal_read=True), lanes[key], gates, now))
    memo = Memo(lanes=lanes, sessions=step_.memo.sessions, full_owed=step_.memo.full_owed)
    batch = Batch(
        observed_at=iso(now),
        observations=tuple(observations),
        coverage=step_.coverage,
        full=step_.full,
        skipped_reads=sum(1 for r in step_.reads if r.key not in tried) + skipped,
        invalid=step_.invalid,
    )
    return memo, batch




def gate_candidates(step_: Step, now: float) -> list[tuple[Key, str]]:
    """EVERY quiet lane past the 181 s mark, whatever its job count says: (key, pane), the longest quiet first. A quiet lane is
    `not gate-waiting` only when the gate gave an answer for it in THIS sweep."""
    found: list[tuple[float, Key, str]] = []
    for obs in step_.observations:
        key = (obs.session, obs.name)
        lane = step_.memo.lanes.get(key)
        if obs.status in QUIET_STATUSES and lane is not None and lane.quiet_since is not None and now - lane.quiet_since >= JOBS_AFTER_S:
            found.append((lane.quiet_since, key, obs.pane))
    found.sort()
    return [(key, pane) for _, key, pane in found]


def _with_quiet(obs: Obs, lane: LaneMemo, gates: Mapping[Key, str] | None, now: float) -> Obs:
    """The job count of this quiet episode (the last read, carried) and the gate verdict, on the observation. Past 181 s a quiet lane
    that the gate gave no answer for in this sweep (skipped, an error, a timeout, no shell pid) reports its jobs as `unknown`: the
    server does not wake on that, so an unanswered gate can never read as `not gate-waiting`."""
    key = (obs.session, obs.name)
    verdict = (gates or {}).get(key, "none")
    jobs = lane.jobs
    past = lane.quiet_since is not None and now - lane.quiet_since >= JOBS_AFTER_S
    if gates is not None and obs.status in QUIET_STATUSES and past and verdict not in GATE_MATCHES:
        jobs = ("unknown", None, now)
    return replace(obs, jobs=jobs, gate_match=verdict if verdict in GATE_MATCHES and obs.status in QUIET_STATUSES else "none")


def select_reads(reads: Sequence[ReadRequest], limit: int = MAX_READS) -> list[ReadRequest]:
    """The reads to attempt this sweep: P1 first (the list is sorted that way), at most `limit`."""
    return list(reads[:limit])
