"""CL-853: the label "Ready for deploy" silences the stall check only where the project has Deploy on.
In memory, a fixed clock, made-up names; the ticks are the real ones, in mode `nudge`."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, watchdog
from crewhub_loops.domain.watchdog import WatchdogConfig
from crewhub_loops.timeutil import to_iso
from world_db import migrated

T0 = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
OLD = to_iso(T0 - timedelta(days=9))
CFG = WatchdogConfig(mode="nudge")
KEYS = ("ON-1", "OFF-1", "OFF-2", "NONE-1", "NONE-2")  # NONE has no row for Deploy at all


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")
    with db.write() as conn:
        for lead in ("one-lead", "two-lead"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (lead, lead, OLD),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, disabled) VALUES (?, 'studio', 'lead', 0)",
                (lead,),
            )
        for key in ("ON", "OFF", "NONE"):
            conn.execute(
                "INSERT INTO projects (id, key, slug, name, color, lead_id, created_at, updated_at) VALUES (?, ?, ?, ?, 'mist', 'one-lead', ?, ?)",
                (key, key, key.lower(), key, OLD, OLD),
            )
            feature(conn, key, "watchdog_nudge", True)
        feature(conn, "ON", "deploy", True)
        feature(conn, "OFF", "deploy", False)
        for number, key in enumerate(KEYS, 1):
            conn.execute(
                "INSERT INTO tickets (id, key, number, project_id, title, status, assignee_id, position, kind,"
                " created_by, created_at, updated_at, status_changed_at)"
                " VALUES (?, ?, ?, ?, 'x', 'in_progress', ?, 1, 'task', 'one-lead', ?, ?, ?)",
                (key, key, number, key.split("-")[0], "two-lead" if key == "NONE-2" else "one-lead", OLD, OLD, OLD),
            )  # fmt: skip
            conn.execute(
                "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, 'lb_awaiting_deploy')",
                (key,),
            )
            # as left behind by the time before the label: long unattended
            conn.execute(
                "INSERT INTO ticket_watch (ticket_id, observed_at, observed_session, observed_pane,"
                " observed_assignee, unattended_since, updated_at)"
                " VALUES (?, ?, 'studio', ?, ?, ?, ?)",
                (key, OLD, "p:two-lead" if key == "NONE-2" else "p:one-lead",
                 "two-lead" if key == "NONE-2" else "one-lead", OLD, OLD),
            )  # fmt: skip
        conn.execute(  # the roll-out is a short restart: what was observed before it still counts
            "INSERT INTO watchdog_runs (started_at, finished_at, outcome) VALUES (?, ?, 'ok')",
            (to_iso(T0 - timedelta(minutes=2)), to_iso(T0 - timedelta(minutes=2))),
        )
    return db


def feature(conn, project: str, key: str, value: bool, at: str = OLD) -> None:
    conn.execute(
        "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by) VALUES (?, ?, ?, 1, ?, 'one-lead')"
        " ON CONFLICT DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (project, key, json.dumps(value), at),
    )


def tick(db: Database, minute: int, status: str = "idle") -> None:
    now = T0 + timedelta(minutes=minute)
    lanes = [
        {"name": n, "status": status, "paneId": f"p:{n}", "contextLine": ""}
        for n in ("one-lead", "two-lead")
    ]
    with db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO team_snapshot (id, ts, received_at, payload) VALUES (1, ?, ?, ?)",
            (to_iso(now), to_iso(now), json.dumps({"sessions": [{"name": "studio", "agents": lanes}]})),
        )  # fmt: skip
    watchdog.tick(db, None, now=now + timedelta(seconds=1), cfg=CFG, first_tick=minute == 0)


def opened(db: Database) -> set[str]:
    rows = db.query("SELECT ticket_id FROM ticket_watch WHERE state IS NOT NULL")
    return {str(r["ticket_id"]) for r in rows}


def told(db: Database) -> int:
    return len(db.query("SELECT 1 FROM deliveries")) + len(
        db.query("SELECT 1 FROM notifications WHERE code LIKE '%attention%'")
    )


def test_the_label_silences_only_where_deploy_is_on_and_the_time_begins_at_the_roll_out():
    for status in ("idle", "blocked"):  # a lane that waits on somebody is told on sight otherwise
        db = world()
        for minute in range(0, 20, 2):
            tick(db, minute, status)
            assert opened(db) == set() and told(db) == 0, (status, minute)
        for minute in range(20, 32, 2):
            tick(db, minute, status)
        assert opened(db) == {"OFF-1", "OFF-2", "NONE-1", "NONE-2"}, status
        # one message per lead and project, not one per ticket
        assert status == "blocked" or len(db.query("SELECT 1 FROM deliveries")) == 3


def test_the_time_begins_again_when_deploy_is_switched_off():
    db = world()
    for minute in range(0, 40, 2):
        tick(db, minute)
    assert "ON-1" not in opened(db)
    with db.write() as conn:
        feature(conn, "ON", "deploy", False, to_iso(T0 + timedelta(minutes=39)))
    for minute in range(40, 58, 2):
        tick(db, minute)
        assert "ON-1" not in opened(db), minute
    for minute in range(58, 64, 2):
        tick(db, minute)
    assert "ON-1" in opened(db)


def test_without_a_switch_of_its_own_a_project_follows_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, deploy = world(), features.REGISTRY[features.DEPLOY]
    with monkeypatch.context() as patch:
        patch.setitem(features.REGISTRY, features.DEPLOY, replace(deploy, default=True))
        for minute in range(0, 40, 2):
            tick(db, minute)
        assert opened(db) == {"OFF-1", "OFF-2"}
    for minute in range(40, 58, 2):  # off by default again: their time begins now
        tick(db, minute)
        assert opened(db) == {"OFF-1", "OFF-2"}, minute
    for minute in range(58, 64, 2):
        tick(db, minute)
    assert opened(db) == {"OFF-1", "OFF-2", "NONE-1", "NONE-2"}
