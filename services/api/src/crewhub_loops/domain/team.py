"""Team overview snapshot (PLAN §1 `team_snapshot`, §2): one row, replaced by the probe's PUT.

The input models are stricter than the frozen `contracts.team` response shapes: unknown fields,
unknown statuses and oversized strings are rejected.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from crewhub_loops.api.bus import Bus
from crewhub_loops.contracts.common import Request
from crewhub_loops.contracts.team import TeamSnapshot
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import get_principal
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.progress import record_from_snapshot, worker_lead, worker_leads
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.textsafe import BAD_CHARS, KEY_LIKE, redact_context
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 256 * 1024
MAX_INPUTS_BODY_BYTES = 64 * 1024
MAX_INPUTS = 200
INPUT_CONFIRM_S = 30  # the same text must be seen this far apart before anybody is told
INPUT_FRESH_S = 300  # the Team page shows the chip while the probe keeps seeing the text
INPUT_PRUNE_S = 24 * 3600
INPUT_COOLDOWN_S = 600  # per recipient and pane: one notification in this long
INPUT_HOURLY_CAP = 6  # per recipient: notifications in any hour
INPUT_PUT_CAP = 10  # lanes that can raise notifications in one PUT
INPUT_LANE_ROWS = 20  # sightings kept per lane (hashes are cheap to invent)
INPUT_CODE = "possible_unsent_input"
MAX_SESSIONS = 64
MAX_AGENTS_PER_SESSION = 512
CONTEXT_LINE_MAX = 200

AgentStatus = Literal["working", "idle", "done", "blocked", "unknown"]
AGENT_STATUSES: tuple[str, ...] = ("working", "idle", "done", "blocked", "unknown")

IDENT_RE = r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$"
Ident = Annotated[str, Field(pattern=IDENT_RE)]


def _iso(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("ts must be an ISO-8601 date-time") from None
    if parsed.tzinfo is None:
        raise ValueError("ts must carry a UTC offset (e.g. a trailing Z)")
    return value


def _context(value: str | None) -> str | None:
    if value is not None:
        if BAD_CHARS.search(value):
            raise ValueError("contextLine must not contain control or bidi characters")
        if KEY_LIKE.search(value):
            raise ValueError("contextLine must not contain a key")
        # CL-295: URL user-info, a PEM block, a long opaque token. A redaction can make the line
        # LONGER than the length it was checked against ('://a@' becomes '://[redacted]@'): cut
        # it again.
        value = redact_context(value)[:CONTEXT_LINE_MAX]
    return value


class AgentIn(Request):
    """Every key is required; the nullable ones may be `null`. An agent is identified by
    `session.name` + `name`."""

    name: Ident
    status: AgentStatus
    pane_id: Ident | None
    workspace_id: Ident | None
    context_line: Annotated[
        str | None, Field(max_length=CONTEXT_LINE_MAX), AfterValidator(_context)
    ]


def _unique(names: list[str], what: str) -> None:
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ValueError(f"duplicate {what}: {', '.join(dup)}")


class SessionIn(Request):
    name: Ident
    agents: Annotated[list[AgentIn], Field(max_length=MAX_AGENTS_PER_SESSION)]

    @model_validator(mode="after")
    def _unique_agents(self) -> Self:
        _unique([a.name for a in self.agents], "agent names")
        return self


class SnapshotIn(Request):
    v: Literal[1] = 1
    ts: Annotated[str, Field(min_length=1, max_length=40), AfterValidator(_iso)]
    sessions: Annotated[list[SessionIn], Field(max_length=MAX_SESSIONS)]

    @model_validator(mode="after")
    def _unique_sessions(self) -> Self:
        _unique([s.name for s in self.sessions], "session names")
        return self


class InputIn(Request):
    """One lane whose input box holds text (`typed`) or that the parser could not read (`unknown`).
    Ids, a hash and a length: the text never leaves the probe host."""

    session: Ident
    name: Ident
    pane: Ident
    status: Literal["idle", "done"]
    state: Literal["typed", "unknown"]
    hash: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    length: Annotated[int, Field(ge=0, le=100_000)]


class InputsIn(Request):
    v: Literal[1] = 1
    inputs: Annotated[list[InputIn], Field(max_length=MAX_INPUTS)]

    @model_validator(mode="after")
    def _unique_lanes(self) -> Self:
        _unique([f"{i.session}/{i.name}/{i.pane}" for i in self.inputs], "lanes")
        return self


def json_schema() -> dict[str, Any]:
    """The wire schema of the snapshot (PUT body, GET response), for `docs/team.schema.json`."""
    schema = SnapshotIn.model_json_schema(by_alias=True, mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "TeamSnapshot"
    return schema


def inputs_json_schema() -> dict[str, Any]:
    """The wire schema of `PUT /api/team/inputs`, for `docs/team-inputs.schema.json`."""
    schema = InputsIn.model_json_schema(by_alias=True, mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "TeamInputs"
    return schema


if __name__ == "__main__":
    # uv run python -m crewhub_loops.domain.team [--inputs] > ../../docs/team[-inputs].schema.json
    import sys

    doc = inputs_json_schema() if "--inputs" in sys.argv[1:] else json_schema()
    print(json.dumps(doc, indent=2, ensure_ascii=False))


def empty_snapshot() -> TeamSnapshot:
    return TeamSnapshot(v=1, ts="", sessions=[])


def load_snapshot(db: Database) -> TeamSnapshot:
    """The stored snapshot; each agent also says which lead it works for (`worker_leads`)."""
    row = db.query_one("SELECT payload FROM team_snapshot WHERE id = 1")
    if row is None:
        return empty_snapshot()
    payload = json.loads(str(row["payload"]))
    sessions = payload.get("sessions", [])
    maps = worker_leads(db, ([str(a["name"]) for a in s.get("agents", [])] for s in sessions))
    unsent = unsent_inputs(db)
    for s, lead_of in zip(sessions, maps, strict=True):
        for a in s.get("agents", []):
            a["lead"] = lead_of.get(str(a["name"]))
            lane = (str(s.get("name")), str(a["name"]), str(a.get("paneId")))
            a["unsentInput"] = unsent.get(lane)
    return TeamSnapshot.model_validate(payload)


def unsent_inputs(db: Database, *, now: datetime | None = None) -> dict[tuple[str, str, str], str]:
    """(session, name, pane) -> `typed` | `unknown` for the lanes somebody was told about and whose
    text the probe saw again within `INPUT_FRESH_S`. The newest sighting of a lane wins. A row of
    0 characters (stored before T67) is no chip."""
    since = to_iso((now or utcnow()) - timedelta(seconds=INPUT_FRESH_S))
    rows = db.query(
        "SELECT session, name, pane, state FROM lane_inputs WHERE reported_at IS NOT NULL"
        " AND state IN ('typed', 'unknown') AND length > 0 AND last_seen_at >= ?"
        " ORDER BY last_seen_at",
        (since,),
    )
    return {(str(r["session"]), str(r["name"]), str(r["pane"])): str(r["state"]) for r in rows}


def store_snapshot(
    db: Database, bus: Bus, actor_id: str, snapshot: SnapshotIn, *, now: datetime | None = None
) -> bool:
    """Replace the single row. Emits `team.updated` (no payload data) only when the sessions
    changed, so an idle team does not write an event every 30 s; returns whether it emitted.
    In the same transaction the agents' status lines become ticket progress (`domain.progress`)."""
    payload = snapshot.dump()
    with write_tx(db, bus) as tx:
        old = tx.query_one("SELECT payload FROM team_snapshot WHERE id = 1")
        old_sessions = [] if old is None else json.loads(str(old["payload"])).get("sessions", [])
        changed = old is None or old_sessions != payload["sessions"]
        # our receive time, next to the probe's `ts`: the stale guard trusts only our own clock
        tx.execute(
            "INSERT INTO team_snapshot (id, ts, received_at, payload) VALUES (1, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET ts = excluded.ts, received_at = excluded.received_at,"
            " payload = excluded.payload",
            (snapshot.ts, to_iso(now or utcnow()), dumps(payload)),
        )
        if changed:
            tx.emit("team.updated", actor_id=actor_id)
        # Progress is a by-product: whatever goes wrong there never costs the snapshot.
        seq = tx.max_seq
        tx.execute("SAVEPOINT progress")
        try:
            record_from_snapshot(
                tx,
                [(a.name, a.context_line) for s in snapshot.sessions for a in s.agents],
                previous={
                    str(a["name"]): a.get("contextLine")
                    for s in old_sessions
                    for a in s.get("agents", [])
                },
                workers=[
                    (a.name, lead_of[a.name], a.context_line)
                    for s, lead_of in zip(
                        snapshot.sessions,
                        worker_leads(tx, ([a.name for a in s.agents] for s in snapshot.sessions)),
                        strict=True,
                    )
                    for a in s.agents
                    if a.name in lead_of
                ],
                now=now,
            )
        except Exception:
            logger.exception("ticket progress from the team snapshot failed")
            tx.execute("ROLLBACK TO progress")
            tx.max_seq = seq
        tx.execute("RELEASE progress")
    return changed


# -- unsent input (W6a, PLAN-crewhub-loops-watchdog §5.3) ---------------------------------------


def input_recipients(tx: Tx, session: str, name: str) -> list[str]:
    """Who hears about text sitting in `name`'s box: its lead (for a worker `<stem>-*` of a
    registered `<stem>-lead` in the same herdr session) and the coordinator; the coordinator alone
    for a lead or any other registered lane. Never the lane itself."""
    agents = tx.query(
        "SELECT p.id, a.role, a.herdr_session FROM principals p"
        " JOIN agents a ON a.principal_id = p.id"
        " WHERE p.kind = 'agent' AND a.disabled = 0"
    )
    registered = {str(r["id"]) for r in agents}
    leads = {
        str(r["id"]) for r in agents if r["role"] == "lead" and str(r["herdr_session"]) == session
    }
    lead = None if name in registered else worker_lead(name, leads)
    wanted = [r for r in dict.fromkeys([lead or "", coordinator_id(tx) or ""]) if r and r != name]
    return [r for r in wanted if get_principal(tx, r)]


@dataclass(frozen=True)
class InputsResult:
    """What one report did. `unknown_lanes` were not in the stored snapshot (or not idle or done
    there) and were dropped whole; so were the `empty` ones (length 0: T67); `capped` notifications
    (cooldown, hourly cap, batch cap) were dropped."""

    reported: int = 0  # lanes confirmed (the chip shows)
    notified: int = 0  # notifications written
    unknown_lanes: int = 0
    capped: int = 0
    empty: int = 0  # reports of 0 characters: never stored, nobody told


INPUT_STATUSES = ("idle", "done")  # only an agent that waits can have unsent text (T67)


def _snapshot_lanes(tx: Tx) -> set[tuple[str, str, str]]:
    """(session, name, pane) of every agent in the CURRENT stored snapshot that is idle or done. A
    pane whose agent works, is blocked (a dialog) or is `unknown` (no agent that herdr can tell,
    a starting one) is no lane here: what is on its screen is not unsent text."""
    row = tx.query_one("SELECT payload FROM team_snapshot WHERE id = 1")
    if row is None:
        return set()
    sessions = json.loads(str(row["payload"])).get("sessions", [])
    return {
        (str(s["name"]), str(a["name"]), str(a["paneId"]))
        for s in sessions
        for a in s.get("agents", [])
        if a.get("paneId") and a.get("status") in INPUT_STATUSES
    }


def _may_notify(tx: Tx, recipient: str, pane: str, moment: datetime) -> bool:
    """The caps, inside the insert's transaction: a pane tells a recipient at most once per
    `INPUT_COOLDOWN_S`, and a recipient hears at most `INPUT_HOURLY_CAP` times an hour."""
    cooled = tx.query_one(
        "SELECT 1 FROM notifications WHERE recipient_id = ? AND code = ? AND created_at >= ?"
        " AND substr(subject, 1, ?) = ? LIMIT 1",
        (
            recipient,
            INPUT_CODE,
            to_iso(moment - timedelta(seconds=INPUT_COOLDOWN_S)),
            len(pane) + 1,
            f"{pane}:",
        ),
    )
    if cooled is not None:
        return False
    row = tx.query_one(
        "SELECT COUNT(*) AS n FROM notifications WHERE recipient_id = ? AND code = ?"
        " AND created_at >= ?",
        (recipient, INPUT_CODE, to_iso(moment - timedelta(hours=1))),
    )
    return row is not None and int(row["n"]) < INPUT_HOURLY_CAP


def _report(
    tx: Tx, session: str, name: str, pane: str, digest: str, moment: datetime
) -> tuple[int, int]:
    """Write the notifications a confirmed lane earns; returns (written, dropped by a cap)."""
    written = dropped = 0
    stamp = to_iso(moment)
    coordinator = coordinator_id(tx)
    for recipient in input_recipients(tx, session, name):
        if not _may_notify(tx, recipient, pane, moment):
            dropped += 1
            continue
        key = f"s:{pane}:{digest}" + ("" if recipient == coordinator else f":{recipient}")
        cur = tx.execute(
            "INSERT OR IGNORE INTO notifications (id, delivery_id, recipient_id, code, created_at,"
            " subject, dedupe_key, to_coordinator) VALUES (?, NULL, ?, ?, ?, ?, ?, ?)",
            (
                new_id(PREFIXES["notification"]),
                recipient,
                INPUT_CODE,
                stamp,
                f"{pane}:{digest}",
                key,
                int(recipient == coordinator),
            ),
        )
        written += cur.rowcount
    return written, dropped


def store_inputs(
    db: Database, bus: Bus, actor_id: str, payload: InputsIn, *, now: datetime | None = None
) -> InputsResult:
    """Upsert what the probe saw and notify once per (pane, hash) and recipient, when the same text
    has been seen at least `INPUT_CONFIRM_S` apart (one sighting can be a message being typed right
    now). Only lanes of the current stored snapshot count; the notification caps are enforced here,
    in the transaction that inserts. Rows unseen for 24 h are pruned."""
    moment = now or utcnow()
    stamp = to_iso(moment)
    reported = notified = unknown = capped = empty = 0
    with write_tx(db, bus) as tx:
        tx.execute(
            "DELETE FROM lane_inputs WHERE last_seen_at < ?",
            (to_iso(moment - timedelta(seconds=INPUT_PRUNE_S)),),
        )
        lanes = _snapshot_lanes(tx)
        for item in payload.inputs:
            if item.length < 1:  # 0 characters is not unsent text, whatever the probe calls it
                empty += 1
                continue
            if (item.session, item.name, item.pane) not in lanes:
                unknown += 1
                continue
            key = (item.session, item.name, item.pane, item.hash)
            row = tx.query_one(
                "SELECT first_seen_at, reported_at FROM lane_inputs"
                " WHERE session = ? AND name = ? AND pane = ? AND hash = ?",
                key,
            )
            if row is None:
                tx.execute(
                    "INSERT INTO lane_inputs (session, name, pane, hash, state, length,"
                    " first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*key, item.state, item.length, stamp, stamp),
                )
                tx.execute(
                    "DELETE FROM lane_inputs WHERE session = ? AND name = ? AND pane = ?"
                    " AND hash NOT IN (SELECT hash FROM lane_inputs"
                    " WHERE session = ? AND name = ? AND pane = ?"
                    " ORDER BY last_seen_at DESC, first_seen_at DESC LIMIT ?)",
                    (*key[:3], *key[:3], INPUT_LANE_ROWS),
                )
                continue
            tx.execute(
                "UPDATE lane_inputs SET state = ?, length = ?, last_seen_at = ?"
                " WHERE session = ? AND name = ? AND pane = ? AND hash = ?",
                (item.state, item.length, stamp, *key),
            )
            seen_apart = (moment - parse_iso(str(row["first_seen_at"]))).total_seconds()
            if row["reported_at"] is not None or seen_apart < INPUT_CONFIRM_S:
                continue
            tx.execute(
                "UPDATE lane_inputs SET reported_at = ?"
                " WHERE session = ? AND name = ? AND pane = ? AND hash = ?",
                (stamp, *key),
            )
            reported += 1
            if reported > INPUT_PUT_CAP:  # the chip still shows; nobody is told
                capped += len(input_recipients(tx, item.session, item.name))
                continue
            written, dropped = _report(tx, item.session, item.name, item.pane, item.hash, moment)
            notified += written
            capped += dropped
        if reported:
            tx.emit("team.updated", actor_id=actor_id)  # the Team page shows the chip
    result = InputsResult(reported, notified, unknown, capped, empty)
    if unknown or capped or empty:
        logger.warning(
            "team inputs: dropped %d lanes not idle or done in the snapshot, %d reports of 0"
            " characters and %d capped notifications",
            unknown,
            empty,
            capped,
        )
    return result
