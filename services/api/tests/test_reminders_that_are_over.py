"""CL-925: a reminder about a quiet ticket ends when it is over, not only when the postman takes it."""

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.routers import deliveries as routes
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import deliveries, identity_migration, late_deliveries, watchdog
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import to_iso
from test_watchdog_shadow import NOW, STAMP, seeded

CFG = watchdog.WatchdogConfig(mode="nudge")
MADE = to_iso(NOW - timedelta(minutes=40))


def team(db: Database, status: str, at: str = to_iso(NOW)) -> None:
    session = {"name": "s", "agents": [{"name": "lead", "status": status, "paneId": "p"}]}
    with db.write() as conn:
        conn.execute("DELETE FROM team_snapshot")
        conn.execute(
            "INSERT INTO team_snapshot (id, ts, received_at, payload) VALUES (1, ?, ?, ?)",
            (at, at, json.dumps({"sessions": [session]})),
        )


def do(db: Database, *sql: str) -> None:
    with db.write() as conn:
        for one in sql:
            conn.execute(one)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Database:
    """A quiet ticket, its lead at rest, and one waiting reminder: not over."""
    made = seeded()
    do(
        made,
        "INSERT INTO agents (principal_id, role, herdr_session) VALUES ('lead', 'lead', 's')",
        "INSERT INTO agent_lanes (id, agent_id, session, name, kind) VALUES ('ln', 'lead', 's', 'lead', 'claude')",
        f"INSERT INTO events (ts, type, actor_id, payload) VALUES ('{STAMP}', 'ticket.stalled', 'lead', '{{}}')",
        "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, created_at, updated_at)"
        f" SELECT 'dl', max(seq), 'lead', 't_1', 'stalled', '{MADE}', '{MADE}' FROM events",
        "UPDATE ticket_watch SET delivery_id = 'dl', delivery_recipient_id = 'lead', nudges = 1",
    )
    team(made, "idle")
    for module in (late_deliveries, deliveries):
        monkeypatch.setattr(module, "coordinator_id", lambda _: "lead")
    return made


def state(db: Database) -> tuple[str, Any]:
    row = db.query_one("SELECT state, last_error FROM deliveries WHERE id = 'dl'")
    assert row is not None
    return str(row["state"]), row["last_error"]


def told(db: Database) -> int:
    row = db.query_one("SELECT count(*) AS n FROM events WHERE type = 'delivery.updated'")
    assert row is not None
    return int(row["n"])


def late(db: Database) -> list[Any]:
    """What the page of an admin and the line of the coordinator go by."""
    do(db, "UPDATE deliveries SET attempted_session = 's'")  # there is a watcher here
    found = late_deliveries.page(db, NOW, NOW, chat=True, cfg=CFG)["late"]
    late_deliveries.check(db, NOW, CFG)
    lines = db.query("SELECT 1 FROM notifications WHERE code = 'deliveries_late'")
    assert len(lines) == len(found)
    return [(one["agent"], one["count"]) for one in found]


OVER = {
    "the ticket is Done": "UPDATE tickets SET status = 'done'",
    "it is somebody else's": "UPDATE tickets SET assignee_id = NULL",
    "something was written": f"UPDATE tickets SET status_changed_at = '{to_iso(NOW)}'",
    "the stall itself ended": "UPDATE ticket_watch SET state = NULL",
    "the lead works on it": "",
}


@pytest.mark.parametrize("why", OVER)
def test_a_reminder_that_is_over_ends_with_one_event_and_no_alarm(db: Database, why: str) -> None:
    assert late(db) == [("lead", 1)]
    do(db, OVER[why]) if OVER[why] else team(db, "working")
    assert late(db) == []  # also when nothing sweeps, because the postman stands still
    assert (state(db)[0], told(db)) == ("pending", 0)  # and to look changes nothing
    deliveries.sweep(db, None, NOW, CFG)
    deliveries.sweep(db, None, NOW, CFG)
    assert (state(db), told(db)) == (("obsolete", "stall_resolved"), 1)


@pytest.mark.parametrize(
    "case", ["still quiet", "blocked", "old picture", "no config", "typing", "fetches its own"]
)
def test_a_reminder_that_is_not_surely_over_stays(db: Database, case: str) -> None:
    cfg: watchdog.WatchdogConfig | None = CFG
    if case == "blocked":
        team(db, "blocked")
    elif case == "old picture":
        team(db, "working", at=MADE)
    elif case == "no config":
        do(db, OVER["the ticket is Done"])
        cfg = None
    elif case == "fetches its own":
        do(
            db,
            OVER["the ticket is Done"],
            "INSERT INTO principals (id, kind, display_name, created_at)"
            f" VALUES ('bot', 'agent', 'bot', '{STAMP}')",
            "INSERT INTO agents (principal_id, role, herdr_session, external)"
            " VALUES ('bot', 'lead', 's', 1)",
            "UPDATE deliveries SET recipient_id = 'bot'",
        )
    elif case == "typing":  # it is being sent: what it said cannot be taken back
        until = to_iso(NOW + timedelta(minutes=1))
        do(
            db,
            OVER["the ticket is Done"],
            "UPDATE deliveries SET state = 'claimed', attempt_id = 'a',"
            f" attempt_started_at = '{MADE}', lease_until = '{until}'",
        )
    before = state(db)
    deliveries.sweep(db, None, NOW, cfg)
    assert (state(db), told(db)) == (before, 0)


@pytest.mark.parametrize("reason", ["comment", "mention", "assigned", "unblocked"])
def test_another_kind_never_ends_here(db: Database, reason: str) -> None:
    do(db, f"UPDATE deliveries SET reason = '{reason}'", OVER["the ticket is Done"])
    deliveries.sweep(db, None, NOW, CFG)
    assert (state(db)[0], told(db)) == ("pending", 0)
    assert late(db) == [("lead", 1)]


def test_a_reminder_to_the_old_name_of_an_agent_is_judged_for_the_new_one(db: Database) -> None:
    do(
        db,
        "INSERT INTO principals (id, kind, display_name, created_at)"
        f" VALUES ('old', 'agent', 'old', '{STAMP}')",
        "INSERT INTO agents (principal_id, role, herdr_session, disabled, successor_id)"
        " VALUES ('old', 'lead', 's', 1, 'lead')",
        "UPDATE deliveries SET recipient_id = 'old'",
    )
    deliveries.sweep(db, None, NOW, CFG)
    assert state(db)[0] == "pending"
    do(db, OVER["the ticket is Done"])
    deliveries.sweep(db, None, NOW, CFG)
    assert (state(db)[0], told(db)) == ("obsolete", 1)


def test_nothing_ends_while_all_delivery_is_paused(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    do(db, OVER["the ticket is Done"])
    monkeypatch.setattr(identity_migration, "dispatch_paused", lambda _: True)
    deliveries.sweep(db, None, NOW, CFG)
    assert (state(db)[0], told(db)) == ("pending", 0)


def test_the_routes_sweep_and_count_by_the_settings_of_the_server(db: Database) -> None:
    settings = Settings(watchdog_mode="nudge")
    host: Any = SimpleNamespace(db=db, bus=None, settings=settings, watcher_asked_at=NOW)
    owner: Any = SimpleNamespace(is_admin=True)
    do(db, "UPDATE deliveries SET attempted_session = 's'", OVER["the ticket is Done"])
    assert routes.late(owner, host).late == []
    routes._late_notice(host)
    assert db.query("SELECT 1 FROM notifications") == []
    routes._sweep(host)
    assert state(db) == ("obsolete", "stall_resolved")


def test_the_sweep_never_asks_the_plugin_that_decides_only_the_claim_does(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(deliveries.plugin_answers, "decides", lambda what: asked.append(what))
    deliveries.sweep(db, None, NOW, CFG)
    assert (state(db)[0], late(db), asked) == ("pending", [("lead", 1)], [])
    row = db.query_one("SELECT * FROM deliveries WHERE id = 'dl'")
    assert row is not None and deliveries.stall_send_check(db, row, NOW, CFG) == "ok"
    assert asked == [deliveries.plugin_answers.NUDGES]
