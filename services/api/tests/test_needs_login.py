"""CL-329 (the owner, 12 October: two leads stopped on "Login expired" and nobody was told). A fake pane that shows the tool's login line makes the agent
`needs login`, gives ONE notice, keeps its delivery pending (postman claims nothing); once a fake clean read says it answers again the
delivery goes out once, in order, and the notice clears with a single "is back" line. In memory; the real classifier reads the fake screens."""

import sys
from datetime import timedelta
from pathlib import Path

from crewhub_loops.contracts.lanes import (
    LaneObservations,
    ObservedLane,
    ObservedSession,
    ObservedSignal,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import deliveries, lanes, needs_login
from crewhub_loops.timeutil import to_iso, utcnow
from owner_id import OWNER_ID
from world_db import migrated

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import lane_signals  # noqa: E402

BOX = "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  ⏵⏵ accept edits on\n"
EXPIRED = "I will start now.\n  ⎿  Login expired · Please run /login\n" + BOX
HEALTHY = "Working on AS-9.\nDone: tests pass.\n" + BOX


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")
    now = to_iso(utcnow())
    with db.write() as conn:
        for pid, kind in ((OWNER_ID, "user"), ("catalog-lead", "agent"), ("team-probe", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('catalog-lead', 'acme', 'lead')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('team-probe', 'acme', 'probe')"
        )
        conn.execute(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'ticket.created', '{OWNER_ID}', '{{}}')",
            (now,),
        )
        for n in (1, 2):  # two messages for the lead, in this order
            conn.execute(
                "INSERT INTO deliveries (id, event_seq, recipient_id, reason, dm_message_id, created_at, updated_at)"
                " VALUES (?, ?, 'catalog-lead', 'dm', ?, ?, ?)",
                (f"dl_{n}", n, f"dmm_{n}", now, now),
            )
    return db


def sweep(db: Database, screen: str, seq: int, when: object) -> None:
    signal = lane_signals.classify(screen, "idle")
    lane = ObservedLane(
        session="acme",
        name="catalog-lead",
        pane="w1:p1",
        status="idle",
        seq=seq,
        observed_at=to_iso(when),  # type: ignore[arg-type]
        signal=None
        if signal is None
        else ObservedSignal(kind=signal.kind, rule=signal.rule, observed_at=to_iso(when)),  # type: ignore[arg-type]
        signal_read=True,
    )
    batch = LaneObservations(
        host="acme-ops",
        sweep_at=to_iso(when),
        sweep_ms=5,  # type: ignore[arg-type]
        sessions=[ObservedSession(session="acme", ok=True, lanes=1)],
        lanes=[lane],
    )
    lanes.ingest(db, None, "team-probe", batch, owner_user_id=OWNER_ID, now=when)  # type: ignore[arg-type]


def test_a_login_expired_pane_holds_the_deliveries_and_one_notice_until_it_answers_again() -> None:
    db = world()
    t0 = utcnow()
    assert lane_signals.classify(HEALTHY, "idle") is None
    sweep(db, EXPIRED, 1, t0)
    assert set(needs_login.notice(db)["needsLogin"][0]) == {"agent", "since"}
    assert [n["agent"] for n in needs_login.notice(db)["needsLogin"]] == ["catalog-lead"]
    sweep(db, EXPIRED, 2, t0 + timedelta(seconds=30))  # still expired: still ONE notice, same since
    notice = needs_login.notice(db)
    assert len(notice["needsLogin"]) == 1 and notice["back"] == []
    assert (
        deliveries.list_deliveries(db, due=True, transport=True) == []
    )  # postman claims nothing for it
    assert deliveries.claim(db, None, actor_id="postman", public_url="http://x") is None  # type: ignore[call-arg]
    assert db.query_one("SELECT count(*) AS n FROM deliveries WHERE state = 'pending'")["n"] == 2  # type: ignore[index]
    sweep(db, HEALTHY, 3, t0 + timedelta(seconds=90))  # the login works: the pane answers again
    notice = needs_login.notice(db)
    assert (
        notice["needsLogin"] == []
        and notice["back"][0]["agent"] == "catalog-lead"
        and notice["back"][0]["held"] == 2
    )
    due = [r["id"] for r in deliveries.list_deliveries(db, due=True, transport=True)]
    assert due == ["dl_1", "dl_2"]  # in order, still pending: each goes out once


def test_the_postman_state_is_one_word_from_the_facts_of_its_lane() -> None:
    """CL-416: nothing is claimed before a watcher reported; then the order is no lane, needs login, watcher silent, limited, gone, running."""
    from crewhub_loops.domain import postman_state

    db = world()
    now = utcnow()
    word = lambda: postman_state.state(db, now=now)["state"]  # noqa: E731
    assert word() == "unknown"  # no postman row yet
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('postman', 'agent', 'postman', ?)",
            (to_iso(now),),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('postman', 'acme', 'router')"
        )
        conn.execute(
            "UPDATE onboarding_steps SET state = 'done' WHERE step = 'lead'"
        )  # CL-506: setup is done
    assert word() == "no_lane"
    with db.write() as conn:
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind) VALUES ('ln_1', 'postman', 'acme', 'postman', 'claude')"
        )
    assert word() == "unknown"  # a lane, but no watcher has ever reported: nothing is claimed
    sweep(db, HEALTHY, 1, now)  # the watch reports catalog-lead only: no pane named postman
    assert word() == "gone"
    after = now + timedelta(seconds=5)
    postman = ObservedLane(
        session="acme",
        name="postman",
        pane="w1:p2",
        status="idle",
        seq=2,
        observed_at=to_iso(after),
        signal=None,
        signal_read=True,
    )  # type: ignore[arg-type]
    batch = LaneObservations(
        host="acme-ops",
        sweep_at=to_iso(after),
        sweep_ms=5,
        sessions=[ObservedSession(session="acme", ok=True, lanes=1)],
        lanes=[postman],
    )  # type: ignore[arg-type]
    lanes.ingest(db, None, "team-probe", batch, owner_user_id=OWNER_ID, now=after)  # type: ignore[arg-type]
    assert word() == "running"
    with db.write() as conn:
        conn.execute(
            "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session, episode_seq, kind, category, state, ticket_basis, evidence, opened_at)"
            " VALUES ('al_1', 1, 'acme-ops', 'acme', 'postman', 'w1:p2', '', 1, 'capacity', 'at capacity', 'open', 'none', '{}', ?)",
            (to_iso(now),),
        )
    assert word() == "limited"
    with db.write() as conn:
        conn.execute(
            "INSERT INTO agent_login_state (agent_id, since) VALUES ('postman', ?)", (to_iso(now),)
        )
    assert word() == "needs_login"
    later = (
        now + timedelta(seconds=120)
    )  # the watcher has said nothing for two minutes; the login episode ends first, then the silence is what is said
    with db.write() as conn:
        conn.execute("UPDATE agent_login_state SET cleared_at = ?", (to_iso(now),))
    assert postman_state.state(db, now=later)["state"] == "watcher_silent"
