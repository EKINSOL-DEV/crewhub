"""Acks and quiet marks on a lane (CL-107 K3b; PLAN-crewhub-loops-wake §3f): what a lead or an
admin says about a QUIET alert.

A mark never edits an alert row. It is a fact about a lane that is looked at when a quiet wake is
decided (`lanes._quiet_alert`)
and again before it is typed (`deliveries.lane_send_check`, the lane-due read, the claim,
`/started`): a wake whose lane was
acknowledged or silenced after the alert opened ends `obsolete` (`lane_acked` / `lane_quieted`)
and nothing is typed.

    ack    bound to (host, session, name, agent_session, episode_seq): ends with the episode,
    whatever comes in it
    quiet  bound to (host, session, name, agent_session) until a time (1..240 minutes): a new
    session of the lane voids it
    hold   a `quiet` mark with `hold` = 1 (CL-173): the lane's lead gave it input (`crewhub lane
    prompt`), so the quiet that follows is expected.
    It DELAYS the decision for HOLD_MINUTES and decides nothing: a quiet that outlives it wakes.
    A quiet mark set by hand (hold = 0) decides the episode for good and wins when both run.
"""

import sqlite3
from datetime import datetime, timedelta

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import to_iso

MAX_QUIET_MINUTES = 240
HOLD_MINUTES = (
    15  # a lane that the lead just gave input is expected to go quiet: wake only after this long
)

# For a quiet alert `la`: is it acknowledged for its episode / silenced now? (`:now` is an ISO time)
ACKED_SQL = (
    "(la.category != 'held back' AND EXISTS (SELECT 1 FROM lane_marks m"
    " WHERE m.host = la.host AND m.session = la.session"
    " AND m.name = la.name AND m.agent_session = la.agent_session AND m.kind = 'ack'"
    " AND m.episode_seq = la.episode_seq))"
)
QUIETED_SQL = (
    "(la.category != 'held back' AND EXISTS (SELECT 1 FROM lane_marks m"
    " WHERE m.host = la.host AND m.session = la.session"
    " AND m.name = la.name AND m.agent_session = la.agent_session AND m.kind = 'quiet'"
    " AND m.hold = 0 AND m.until > :now))"
)


def active(
    reader: Reader,
    *,
    host: str,
    session: str,
    name: str,
    agent_session: str,
    episode_seq: int,
    now: datetime,
) -> str | None:
    """`acked` when the episode was acknowledged, `quieted` when a quiet mark set by hand runs now,
    `lead_input` when only a lead's hold runs now (it delays, never decides), else None."""
    if (
        reader.query_one(
            "SELECT 1 FROM lane_marks WHERE host = ? AND session = ? AND name = ?"
            " AND agent_session = ? AND kind = 'ack' AND episode_seq = ?",
            (host, session, name, agent_session, episode_seq),
        )
        is not None
    ):
        return "acked"
    if (
        reader.query_one(
            "SELECT 1 FROM lane_marks WHERE host = ? AND session = ? AND name = ?"
            " AND agent_session = ? AND kind = 'quiet' AND hold = 0 AND until > ?",
            (host, session, name, agent_session, to_iso(now)),
        )
        is not None
    ):
        return "quieted"
    if (
        reader.query_one(
            "SELECT 1 FROM lane_marks WHERE host = ? AND session = ? AND name = ?"
            " AND agent_session = ? AND kind = 'quiet' AND hold = 1 AND until > ?",
            (host, session, name, agent_session, to_iso(now)),
        )
        is not None
    ):
        return "lead_input"
    return None


def of_alert(reader: Reader, alert: sqlite3.Row, now: datetime) -> str | None:
    """The mark that ends a QUIET alert's wake (`acked` | `quieted`); any other kind of alert has
    none."""
    if alert["kind"] != "quiet" or alert["category"] == "held back":
        return None  # the cap summary is about several lanes: a mark of its carrier does not end it
    found = active(
        reader,
        host=str(alert["host"]),
        session=str(alert["session"]),
        name=str(alert["name"]),
        agent_session=str(alert["agent_session"]),
        episode_seq=int(alert["episode_seq"]),
        now=now,
    )
    # a hold does NOT end a wake that is already queued: its alert stays open (no new generation
    # could follow it), so cancelling the delivery would lose the lane's wake for good: typed, once
    return None if found == "lead_input" else found


def add_ack(
    tx: Tx,
    *,
    host: str,
    session: str,
    name: str,
    agent_session: str,
    episode_seq: int,
    by: str,
    now: datetime,
) -> None:
    """One ack per episode: a second one changes nothing."""
    if (
        active(
            tx,
            host=host,
            session=session,
            name=name,
            agent_session=agent_session,
            episode_seq=episode_seq,
            now=now,
        )
        == "acked"
    ):
        return
    tx.execute(
        "INSERT INTO lane_marks (host, session, name, agent_session, episode_seq, kind, until,"
        " by_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, 'ack', NULL, ?, ?)",
        (host, session, name, agent_session, episode_seq, by, to_iso(now)),
    )


def add_quiet(
    tx: Tx,
    *,
    host: str,
    session: str,
    name: str,
    agent_session: str,
    minutes: int,
    by: str,
    now: datetime,
) -> str:
    """A quiet mark until now + `minutes`; it replaces an earlier one of the lane. Returns
    `until`."""
    until = to_iso(now + timedelta(minutes=minutes))
    tx.execute(
        "DELETE FROM lane_marks WHERE host = ? AND session = ? AND name = ? AND kind = 'quiet'"
        " AND hold = 0",
        (host, session, name),
    )
    tx.execute(
        "INSERT INTO lane_marks (host, session, name, agent_session, episode_seq, kind, until,"
        " by_id, created_at, hold)"
        " VALUES (?, ?, ?, ?, NULL, 'quiet', ?, ?, ?, 0)",
        (host, session, name, agent_session, until, by, to_iso(now)),
    )
    return until


def add_hold(
    tx: Tx,
    *,
    host: str,
    session: str,
    name: str,
    agent_session: str,
    by: str,
    now: datetime,
) -> str:
    """The lane's lead just gave it input: hold its quiet wake until now + `HOLD_MINUTES`. Replaces
    an earlier hold of the lane (only a hold: a quiet mark set by hand stays). Returns `until`."""
    until = to_iso(now + timedelta(minutes=HOLD_MINUTES))
    tx.execute(
        "DELETE FROM lane_marks WHERE host = ? AND session = ? AND name = ? AND kind = 'quiet'"
        " AND hold = 1",
        (host, session, name),
    )
    tx.execute(
        "INSERT INTO lane_marks (host, session, name, agent_session, episode_seq, kind, until,"
        " by_id, created_at, hold)"
        " VALUES (?, ?, ?, ?, NULL, 'quiet', ?, ?, ?, 1)",
        (host, session, name, agent_session, until, by, to_iso(now)),
    )
    return until


def _may_mark(tx: Reader, principal: Principal, host: str, session: str, name: str) -> bool:
    """The lane's own lead (`progress.worker_leads`), a human admin, or the coordinator (the agent
    flagged `is_coordinator`,
    never a name). Anybody else is refused."""
    from crewhub_loops.domain.lanes import lead_of

    if principal.is_admin:
        return True
    if principal.kind != "agent":
        return False
    flagged = tx.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ? AND is_coordinator = 1 AND disabled = 0",
        (principal.id,),
    )
    return flagged is not None or lead_of(tx, host, session, name) == principal.id  # type: ignore[arg-type]


def mark(
    tx: Tx,
    principal: Principal,
    *,
    kind: str,
    name: str,
    session: str | None,
    host: str | None,
    minutes: int = 0,
    now: datetime,
) -> tuple[str, str, str, str | None]:
    """Ack the lane's current episode, or silence its quiet wakes for `minutes`. The lane is found
    by name among the latest
    non-gone observations: none is `not_found`, two (another session or host) is a 409 that asks
    for `session`/`host`.
    Returns (host, session, name, until)."""
    rows = tx.query(
        "SELECT * FROM lane_observations WHERE name = ? AND status != 'gone'"
        " AND (? IS NULL OR session = ?) AND (? IS NULL OR host = ?)",
        (name, session, session, host, host),
    )
    if not rows:
        raise ApiError("not_found", "No such lane")
    if len(rows) > 1:
        raise ApiError(
            "conflict", "Two lanes have this name: say which with `session` (and `host`)"
        )
    lane = rows[0]
    where = (str(lane["host"]), str(lane["session"]), str(lane["name"]))
    if not _may_mark(tx, principal, *where):
        raise ApiError("forbidden", "Only the lane's lead, an admin or the coordinator may do this")
    if kind == "hold":
        until = add_hold(
            tx,
            host=where[0],
            session=where[1],
            name=where[2],
            agent_session=str(lane["agent_session"]),
            by=principal.id,
            now=now,
        )
        return (*where, until)
    if kind == "ack":
        add_ack(
            tx,
            host=where[0],
            session=where[1],
            name=where[2],
            agent_session=str(lane["agent_session"]),
            episode_seq=int(lane["episode_seq"]),
            by=principal.id,
            now=now,
        )
        return (*where, None)
    until = add_quiet(
        tx,
        host=where[0],
        session=where[1],
        name=where[2],
        agent_session=str(lane["agent_session"]),
        minutes=minutes,
        by=principal.id,
        now=now,
    )
    return (*where, until)
