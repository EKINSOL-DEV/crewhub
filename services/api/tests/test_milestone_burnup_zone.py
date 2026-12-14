"""CL-717: the burn-up counts its days in the install's zone, and its stored days are trusted only in the zone they were counted in. In memory, one small milestone.

(1) a cache filled before the change (rows, no `meta` row) is KEPT when the zone is Europe/Brussels, and the zone is written; (2) with another zone the cached rows are
thrown away and the answer equals a cold read; (3) the response names the install's zone."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime

import pytest

from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import features, milestone_burnup, milestones
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.timeutil import to_iso

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
START = date(2026, 6, 1)
SQL_CACHE = "SELECT day, scope, started, completed FROM milestone_progress_days ORDER BY day"
SQL_META = "SELECT value FROM meta WHERE key = 'milestone_burnup_zone'"


@pytest.fixture
def set_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Put the process in a zone for one test: `TZ`, and the module's one read of it cleared. Both are undone at the end, in that order (the env first, then the cache), so no
    test after this one sees a changed zone."""

    def put(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        milestones.zone.cache_clear()

    yield put
    monkeypatch.undo()
    milestones.zone.cache_clear()


def seeded() -> tuple[Database, str]:
    db = Database(":memory:")
    migrate(db.conn)
    now = to_iso(datetime(2026, 1, 1, tzinfo=UTC))
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('lead', 'agent', 'L', ?), ('nick', 'user', 'N', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('nick', 'admin', ?)", (now,)
        )
    create_project(db, slug="demo", key="DM", name="Demo", lead_id="lead")
    features.set_feature(db, None, "demo", "milestones", True, revision=0, actor_id="nick")
    mid = str(milestones.create_milestone(db, None, "demo", actor_id="nick", title="M")["id"])
    # one ticket: attached on 5 June, done at 23:30 UTC on 10 June (11 June in Brussels, still 10 June in New York)
    key = str(create_ticket(db, None, actor_id="lead", project="demo", title="t")["id"])
    with db.write() as conn:
        conn.execute("DELETE FROM ticket_history WHERE ticket_id = ?", (key,))
        conn.execute(
            "UPDATE tickets SET created_at = ?, status = 'done', milestone_id = ? WHERE id = ?",
            (to_iso(datetime(2026, 6, 1, tzinfo=UTC)), mid, key),
        )
        hid = conn.execute(
            "INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts) VALUES (?, 'lead', 'milestone', NULL, ?, ?)",
            (key, json.dumps(mid), to_iso(datetime(2026, 6, 5, 10, tzinfo=UTC))),
        ).lastrowid
        conn.execute(
            "INSERT INTO milestone_members_log (history_id, milestone_id, ticket_id, op) VALUES (?, ?, ?, 'attach')",
            (hid, mid, key),
        )
        conn.execute(
            "INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts) VALUES (?, 'lead', 'status', ?, ?, ?)",
            (
                key,
                json.dumps("backlog"),
                json.dumps("done"),
                to_iso(datetime(2026, 6, 10, 23, 30, tzinfo=UTC)),
            ),
        )
    return db, mid


def read(db: Database, mid: str, *, cache: bool = True) -> dict:
    return milestone_burnup.burnup(db, mid, start=START, now=NOW, use_cache=cache).model_dump()


def test_the_stored_days_are_trusted_only_in_the_zone_they_were_counted_in(
    set_zone: Callable[[str], None],
) -> None:
    db, mid = seeded()
    set_zone("Europe/Brussels")
    brussels = read(db, mid)
    rows = [tuple(r) for r in db.query(SQL_CACHE)]
    assert rows and brussels["tz"] == "Europe/Brussels"  # (3) the response names the zone

    # (1) the cache as it was before this change: rows, no `meta` row; the install is in Brussels: nothing is thrown away (one row is marked, so a recount would show), the zone is written
    with db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key = 'milestone_burnup_zone'")
        conn.execute(
            "UPDATE milestone_progress_days SET scope = scope + 100 WHERE day = ?", (rows[0][0],)
        )
    marked = [tuple(r) for r in db.query(SQL_CACHE)]
    assert marked != rows
    read(db, mid)
    assert [tuple(r) for r in db.query(SQL_CACHE)] == marked
    assert [r["value"] for r in db.query(SQL_META)] == ["Europe/Brussels"]

    # (2) another zone: the rows are thrown away and counted again; the answer is a cold read of that zone, and it is not Brussels' (the ticket is done on 10 June there)
    set_zone("America/New_York")

    # a write of a read request that is dropped in silence (an identity frozen for a migration) does not enable the cache: the Brussels rows are NOT read under New York
    def frozen(_conn: object) -> None:
        raise WriteDropped

    token = commit_guard.set(frozen)
    try:
        dropped = read(db, mid)
    finally:
        commit_guard.reset(token)
    assert dropped == read(db, mid, cache=False) and dropped["tz"] == "America/New_York"
    assert [tuple(r) for r in db.query(SQL_CACHE)] == marked  # nothing was deleted or written
    assert [r["value"] for r in db.query(SQL_META)] == ["Europe/Brussels"]

    new_york = read(db, mid)
    assert new_york == read(db, mid, cache=False) and new_york["tz"] == "America/New_York"
    assert new_york["days"] != brussels["days"]
    assert [r["value"] for r in db.query(SQL_META)] == ["America/New_York"]
    assert [tuple(r) for r in db.query(SQL_CACHE)] != marked
