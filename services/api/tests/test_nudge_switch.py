"""CL-859 W2: the one reading of the `watchdog_nudge` switch. Only the literal JSON `true` is on, at
every site that asks (the tick's snapshot, the send-time check and the Planned notices), where the
three old readings differed for a stored value that is not a bool (the API writes only bools). In
memory."""

import sqlite3
from datetime import timedelta

import pytest

from crewhub_loops.domain import deliveries
from crewhub_loops.domain.nudge_switch import intervenes, intervening_projects, on_sql
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.watchdog import WatchdogConfig, planned_members, planned_pass
from test_park_in_planned import T0, nudged_world, planned

VALUES = {
    "true": True,
    "false": False,
    "null": False,
    "1": False,
    "1.0": False,
    '"yes"': False,
    "[1]": False,
    "0": False,
}


class Db:
    def __init__(self) -> None:
        self.lite = sqlite3.connect(":memory:")
        self.lite.row_factory = sqlite3.Row
        self.lite.executescript(
            "CREATE TABLE project_features (project_id TEXT, key TEXT, value TEXT);"
            "CREATE TABLE tickets (id TEXT, project_id TEXT);"
            "CREATE TABLE bundled_removals (plugin_id TEXT, restored_at TEXT);"
        )

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self.lite.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        return self.lite.execute(sql, params).fetchone()


@pytest.mark.parametrize("stored", list(VALUES))
def test_only_the_literal_true_is_on_at_every_site(stored: str) -> None:
    db = Db()
    db.lite.execute("INSERT INTO project_features VALUES ('p', 'watchdog_nudge', ?)", (stored,))
    db.lite.execute("INSERT INTO tickets VALUES ('t', 'p')")
    want = VALUES[stored]
    assert intervenes(db, "p") is want  # type: ignore[arg-type]
    assert (intervening_projects(db) == {"p"}) is want  # type: ignore[arg-type]
    allowed = deliveries.nudging_allowed(db, "t", WatchdogConfig(mode="nudge"))  # type: ignore[arg-type]
    assert allowed is want
    assert intervenes(db, "other") is False  # no row = off  # type: ignore[arg-type]


def test_the_sql_and_the_python_rule_agree() -> None:
    db = Db()
    for stored, want in VALUES.items():
        row = db.query_one(f"SELECT {on_sql('?')} AS on_", (stored,))
        assert row is not None and bool(row["on_"]) is want, stored


def test_a_planned_notice_names_the_ticket_only_for_the_literal_true() -> None:
    world_db, project = nudged_world()
    ticket = planned(world_db, "waits")
    with write_tx(world_db, None) as tx:
        planned_pass(
            tx, now=T0 + timedelta(minutes=31), cfg=WatchdogConfig(mode="nudge"), nudging={project}
        )
        note = tx.query_one("SELECT id, recipient_id FROM notifications WHERE sent_at IS NULL")
        assert note is not None
        for stored, want in (("true", True), ("1", False), ('"yes"', False), ("false", False)):
            tx.execute(
                "UPDATE project_features SET value = ? WHERE key = 'watchdog_nudge'", (stored,)
            )
            named = {
                str(r["id"])
                for r in planned_members(tx, str(note["id"]), str(note["recipient_id"]))
            }
            assert (named == {ticket}) is want, stored


def test_a_removed_nudge_plugin_nudges_no_project_until_it_is_restored() -> None:
    world_db, project = nudged_world()
    ticket = planned(world_db, "waits")
    with write_tx(world_db, None) as tx:
        planned_pass(
            tx, now=T0 + timedelta(minutes=31), cfg=WatchdogConfig(mode="nudge"), nudging={project}
        )
        note = tx.query_one("SELECT id, recipient_id FROM notifications WHERE sent_at IS NULL")
        assert note is not None

        def nudged() -> tuple[bool, set[str], set[str]]:
            named = planned_members(tx, str(note["id"]), str(note["recipient_id"]))
            return intervenes(tx, project), intervening_projects(tx), {str(r["id"]) for r in named}

        for number, plugin in enumerate(("release-report", "watchdog-nudge")):
            assert nudged() == (True, {project}, {ticket}), plugin  # another plugin says nothing
            tx.execute(
                "INSERT INTO bundled_removals (id, plugin_id, removed_by, removed_at, reason,"
                " revision) VALUES (?, ?, 'ada', 't1', 'too loud', 1)",
                (f"r{number}", plugin),
            )
        assert nudged() == (False, set(), set())
        tx.execute(
            "UPDATE bundled_removals SET restored_by = 'ada', restored_at = 't2'"
            " WHERE plugin_id = 'watchdog-nudge'"
        )
        assert nudged() == (True, {project}, {ticket})
