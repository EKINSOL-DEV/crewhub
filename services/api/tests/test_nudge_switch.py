"""CL-859 W2: the one reading of the `watchdog_nudge` switch. Only the literal JSON `true` is on, at
every site that asks (the tick's snapshot, the send-time check and the Planned notices), where the
three old readings differed for a stored value that is not a bool (the API writes only bools). In
memory."""

import sqlite3

import pytest

from crewhub_loops.domain import deliveries
from crewhub_loops.domain.nudge_switch import intervenes, intervening_projects
from crewhub_loops.domain.watchdog import WatchdogConfig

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
