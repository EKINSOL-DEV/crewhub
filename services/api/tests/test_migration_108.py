"""CL-649 step C: migration 108 REBUILDS deliveries so that `reason` is a foreign key to delivery_reasons (106) instead of a CHECK list.
THE ONE INVARIANT, proven on a database at 107 that holds one delivery for EVERY one of the 13 reasons (each with its own pointer: a
ticket, a chat message, a lane alert, a report, a scheduled run), at rowids with gaps: after the real runner every row is there with
every one of its 23 columns and its rowid equal, the table's text differs from before ONLY in `reason`'s line, the four indexes and the
trigger are the same TEXT FOR TEXT, every foreign key of every other table is the same, and a write that was accepted before is accepted
after. The fixture covers every state, a non-NULL value in every one of the 23 columns, and one row in each of the six tables that point at
deliveries(id); those rows are equal after. An unknown reason is refused, a tutorial delivery is still dropped by the trigger, and a row
whose reason the table does not know makes the WHOLE batch roll back. Three failures injected into 108's own statements under the real
runner (a lost row, a row put back at another rowid, the trigger made BEFORE the copy back) each roll the whole batch back. In memory: the database at 107 is built ONCE per worker, in the setup of the module's first test (CL-875) (the real files, about
70 ms; the named exception of the migration tests, as in test_migration_073.py), and each test takes a copy."""

import functools
import sqlite3
from collections.abc import Callable
from typing import Any, get_args

import pytest

from crewhub_loops.contracts.common import DeliveryReason
from crewhub_loops.db import migrate as runner
from crewhub_loops.db.migrate import (
    MIGRATIONS_DIR,
    ForeignKeyViolation,
    _apply,
    discover,
    migrate,
    statements,
)

TS = "2026-11-15T12:00:00.000Z"
REASONS: tuple[str, ...] = get_args(DeliveryReason)
OLD_REASON = (
    "reason             TEXT NOT NULL\n"
    "                       CHECK (reason IN ('new_ticket', 'assigned', 'comment', 'mention', 'quick_ask', 'planned',\n"
    "                                         'release', 'stalled', 'unblocked', 'dm', 'lane', 'report_comment', 'scheduled')),"
)
NEW_REASON = "reason             TEXT NOT NULL REFERENCES delivery_reasons(id),"
STATES = ("pending", "claimed", "forwarded", "uncertain", "unroutable", "obsolete")
# the six tables with a foreign key to deliveries(id) by NAME
CHILDREN = (
    "comments",
    "notifications",
    "ticket_watch",
    "milestone_handoff_tickets",
    "dm_messages",
    "lane_alerts",
)
COPY_BACK = "INSERT INTO deliveries (rowid,"


def _at(version: int) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("BEGIN")
    for number, path in discover(MIGRATIONS_DIR):
        if number <= version:
            _apply(conn, number, path)
    conn.execute("COMMIT")
    return conn


@functools.cache
def _at_107() -> sqlite3.Connection:
    return _at(107)


@pytest.fixture(scope="module", autouse=True)
def _databases() -> None:
    """CL-875: the databases above are built in the setup of this module's first test, in the worker that runs the module (no longer at import, on every worker), so no
    test carries the build in its own time (CL-425). Cached per worker process; a test only reads them or copies them with `backup`, never hands them to an app."""
    _at_107()


def _pointer(reason: str, lane: str) -> dict[str, Any]:
    if reason == "dm":
        return {"dm_message_id": "dm_1"}
    if reason == "lane":
        return {"lane_alert_id": lane}
    if reason == "report_comment":
        return {"report_id": "rp_1", "report_comment_id": "rc_1"}
    if reason == "scheduled":
        return {"scheduled_run_id": "sr_1"}
    return {"ticket_id": "tk_1", "comment_id": "cm_1" if reason in ("comment", "mention") else None}


def _deliver(
    conn: sqlite3.Connection, n: int, reason: str, *, rowid: int | None = None, lane: str = "la_1"
) -> None:
    conn.execute(
        "INSERT INTO events (seq, ts, type, actor_id, payload) VALUES (?, ?, 'ticket.updated', 'ada', '{}')",
        (n, TS),
    )
    row: dict[str, Any] = {
        "id": f"dl_{n}",
        "event_seq": n,
        "recipient_id": "boss",
        "reason": reason,
        "state": STATES[n % 6],
        "attempts": n % 3,
        "attempt_id": f"at_{n}" if n % 2 else None,
        "attempt_started_at": f"2026-11-{n % 28 + 1:02d}T01:00:00.000Z" if n % 2 else None,
        "lease_until": f"2026-11-{n % 28 + 1:02d}T00:00:00.000Z",
        "next_attempt_at": f"2026-11-{n % 28 + 1:02d}T02:00:00.000Z" if n % 3 else None,
        "last_error": None if n % 5 else "busy",
        "gman_notified_at": f"2026-11-{n % 28 + 1:02d}T03:00:00.000Z" if n % 4 == 1 else None,
        "seen_at": f"2026-11-{n % 28 + 1:02d}T04:00:00.000Z" if n % 2 == 0 else None,
        "attempted_session": f"s{n}",
        "created_at": f"2026-10-{n % 28 + 1:02d}T00:00:00.000Z",
        "updated_at": TS,
        **_pointer(reason, lane),
    }
    if rowid is not None:
        row["rowid"] = rowid
    cols = ", ".join(row)
    conn.execute(
        f"INSERT INTO deliveries ({cols}) VALUES ({', '.join('?' for _ in row)})",
        tuple(row.values()),
    )  # noqa: S608 - this test's own column names


def _world() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _at_107().backup(conn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("BEGIN")
    for pid, kind in (("ada", "user"), ("boss", "agent")):
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
            (pid, kind, pid, TS),
        )
    conn.execute(
        "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boss', 's', 'lead')"
    )
    conn.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'boss', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at, status_changed_at)"
        " VALUES ('tk_1', 'AL-1', 'pr_1', 1, 'A ticket', 'task', 'in_progress', 'ada', ?, ?, ?)",
        (TS, TS, TS),
    )
    conn.execute(
        "INSERT INTO comments (id, ticket_id, author_id, body_json, created_at) VALUES ('cm_1', 'tk_1', 'ada', '{}', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('dt_1', 'boss', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
        " VALUES ('dm_1', 'dt_1', 'ada', '{}', 'hello', 'c1', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session, episode_seq, kind, category, state,"
        " ticket_basis, evidence, opened_at) VALUES ('la_1', 1, 'h', 's', 'boss', 'p1', 's', 1, 'blocked', 'c', 'open', 'none', '{}', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO reports (id, project_id, number, title, summary, author_id, created_at)"
        " VALUES ('rp_1', 'pr_1', 1, 'A report', 'A summary', 'ada', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO report_comments (id, report_id, author_id, body_json, created_at) VALUES ('rc_1', 'rp_1', 'ada', '{}', ?)",
        (TS,),
    )
    for n, reason in enumerate(REASONS, start=1):
        _deliver(conn, n, reason, rowid=7 * n + 3)  # rowids with gaps: a kept rowid is visible
    _point_at_deliveries(conn)
    # a delivery made BEFORE its project got a tutorial run: it exists, and the copy back must keep it (the trigger, whose
    # RAISE(IGNORE) would leave it out, is made after the copy)
    conn.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_2', 'beta', 'BE', 'Beta', 'boss', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at, status_changed_at)"
        " VALUES ('tk_2', 'BE-1', 'pr_2', 1, 'A tutorial ticket', 'task', 'in_progress', 'ada', ?, ?, ?)",
        (TS, TS, TS),
    )
    conn.execute(
        "INSERT INTO events (seq, ts, type, actor_id, payload) VALUES (99, ?, 'ticket.updated', 'ada', '{}')",
        (TS,),
    )
    conn.execute(
        "INSERT INTO deliveries (rowid, id, event_seq, recipient_id, ticket_id, reason, created_at, updated_at)"
        " VALUES (999, 'dl_99', 99, 'boss', 'tk_2', 'assigned', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO tutorial_runs (id, project_id, started_by, started_at) VALUES ('tr_2', 'pr_2', 'ada', ?)",
        (TS,),
    )
    conn.execute("UPDATE projects SET tutorial_run_id = 'tr_2' WHERE id = 'pr_2'")
    conn.execute("COMMIT")
    return conn


def _point_at_deliveries(conn: sqlite3.Connection) -> None:
    """One row in EACH of the six tables that point at deliveries(id), each at a delivery of its own; the chat message and the lane
    alert point back at the delivery that points at them (the circle production has)."""
    by_reason = {
        r[0]: r[1] for r in conn.execute("SELECT reason, id FROM deliveries WHERE id != 'dl_99'")
    }
    conn.execute(
        "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('system', 'agent', 'system', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO comments (id, ticket_id, author_id, kind, delivery_id, system_code, body_json, body_text, created_at)"
        " VALUES ('cm_2', 'tk_1', 'system', 'system', ?, 'forwarded', '{}', 'forwarded', ?)",
        (by_reason["comment"], TS),
    )
    conn.execute(
        "INSERT INTO notifications (id, delivery_id, recipient_id, code, created_at, sent_at, outcome, dedupe_key)"
        " VALUES ('nt_1', ?, 'boss', 'stalled', ?, ?, 'sent', 'dk_1')",
        (by_reason["stalled"], TS, TS),
    )
    conn.execute(
        "INSERT INTO ticket_watch (ticket_id, episode, state, delivery_id, delivery_recipient_id, updated_at)"
        " VALUES ('tk_1', 2, 'stalled', ?, 'boss', ?)",
        (by_reason["unblocked"], TS),
    )
    conn.execute(
        "INSERT INTO milestones (id, project_id, number, title, created_by, created_at, updated_at)"
        " VALUES ('ms_1', 'pr_1', 1, 'A milestone', 'ada', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO milestone_handoffs (id, milestone_id, recipient_id, request_id, request_hash, result_json, created_by, created_at)"
        " VALUES ('mh_1', 'ms_1', 'boss', 'request-1', 'h', '{}', 'ada', ?)",
        (TS,),
    )
    planned = by_reason["planned"]
    conn.execute(
        "INSERT INTO milestone_handoff_tickets (handoff_id, ticket_id, event_seq, delivery_id, version_before, version_after,"
        " status_before, position_before) SELECT 'mh_1', 'tk_1', event_seq, id, 1, 2, 'todo', 1.5 FROM deliveries WHERE id = ?",
        (planned,),
    )
    conn.execute("UPDATE dm_messages SET delivery_id = ? WHERE id = 'dm_1'", (by_reason["dm"],))
    conn.execute(
        "UPDATE lane_alerts SET delivery_id = ?, state = 'delivered', delivered_at = ? WHERE id = 'la_1'",
        (by_reason["lane"], TS),
    )


def _children(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    return {
        name: [tuple(r) for r in conn.execute(f'SELECT * FROM "{name}" ORDER BY 1, 2')]
        for name in CHILDREN
    }


def _pointed(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    """Per child table: the delivery each row points at, joined to that delivery's rowid and reason."""
    return {
        name: [
            tuple(r)
            for r in conn.execute(
                f'SELECT c.delivery_id, d.rowid, d.reason FROM "{name}" c JOIN deliveries d ON d.id = c.delivery_id ORDER BY 1'
            )
        ]
        for name in CHILDREN
    }


def _rows(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute("SELECT rowid, * FROM deliveries ORDER BY rowid")]


def _objects(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE tbl_name = 'deliveries' AND type != 'table' ORDER BY type, name"
        )
    ]


def _table_sql(conn: sqlite3.Connection) -> str:
    return str(
        conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'deliveries'"
        ).fetchone()[0]
    )


def _foreign_keys(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    names = [
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    ]
    return {
        name: sorted(tuple(r)[2:] for r in conn.execute(f'PRAGMA foreign_key_list("{name}")'))
        for name in names
    }


def test_every_row_column_rowid_index_trigger_and_foreign_key_is_as_before() -> None:
    conn = _world()
    rows, objects, keys, table = _rows(conn), _objects(conn), _foreign_keys(conn), _table_sql(conn)
    children, pointed = _children(conn), _pointed(conn)
    assert len(rows) == 14 and {r[6] for r in rows} == set(REASONS)
    assert {r[7] for r in rows} == set(STATES), "every state"
    columns = [r[1] for r in conn.execute("PRAGMA table_info(deliveries)")]
    assert len(columns) == 23
    assert [c for i, c in enumerate(columns, start=1) if all(r[i] is None for r in rows)] == [], (
        "a non-NULL value in every column"
    )
    assert all(len(pointed[name]) == 1 for name in CHILDREN), (
        "one row of each child points at a delivery"
    )
    assert any(r[1] == "dl_99" for r in rows), (
        "the tutorial project's earlier delivery is there before"
    )

    assert len(rows[0]) == 24, "the rowid and the 23 columns"
    assert {o[1] for o in objects} == {
        "idx_deliveries_due",
        "idx_deliveries_recipient",
        "idx_deliveries_stalled",
        "idx_deliveries_lane_alert",
        "sqlite_autoindex_deliveries_1",
        "sqlite_autoindex_deliveries_2",
        "trg_tutorial_no_delivery",
    }
    assert migrate(conn) >= 108
    assert _rows(conn) == rows, "every row, every one of the 23 columns, every rowid"
    assert _children(conn) == children and _pointed(conn) == pointed, (
        "the six child tables, and the delivery each row points at"
    )
    assert _objects(conn) == objects, (
        "the four indexes, the two automatic ones and the trigger, text for text"
    )
    assert OLD_REASON in table and _table_sql(conn) == table.replace(OLD_REASON, NEW_REASON), (
        "only `reason`'s line changed"
    )
    after = _foreign_keys(conn)
    assert (
        {t: k for t, k in after.items() if t != "deliveries" and t in keys}
        == {  # the tables there before 108 (CL-762: migrate() runs to the head, and a later migration's NEW table is not 108's)
            t: k for t, k in keys.items() if t != "deliveries"
        }
    )
    new = set(after["deliveries"]) - set(keys["deliveries"])
    assert {(k[0], k[1], k[2]) for k in new} == {("delivery_reasons", "reason", "id")}
    assert set(keys["deliveries"]) <= set(after["deliveries"])
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_every_reason_is_still_accepted_and_an_unknown_one_is_refused() -> None:
    conn = _world()
    migrate(conn)
    conn.execute(  # one delivery per lane alert (idx_deliveries_lane_alert is UNIQUE): the second lane delivery gets its own alert
        "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session, episode_seq, kind, category, state,"
        " ticket_basis, evidence, opened_at) VALUES ('la_2', 2, 'h', 's', 'boss', 'p1', 's', 2, 'blocked', 'c', 'open', 'none', '{}', ?)",
        (TS,),
    )
    for n, reason in enumerate(REASONS, start=100):
        _deliver(conn, n, reason, lane="la_2")
    assert conn.execute("SELECT count(*) FROM deliveries").fetchone()[0] == 27
    with pytest.raises(sqlite3.IntegrityError):
        _deliver(conn, 200, "not_a_reason")


def test_a_tutorial_delivery_is_still_dropped_by_the_trigger() -> None:
    """After the rebuild a NEW delivery for a ticket of the tutorial project (pr_2, the fixture's one open run) is left out by
    trg_tutorial_no_delivery, while the delivery that project had from before the run is still there."""
    conn = _world()
    migrate(conn)
    conn.execute(
        "INSERT INTO events (seq, ts, type, actor_id, payload) VALUES (300, ?, 'ticket.updated', 'ada', '{}')",
        (TS,),
    )
    conn.execute(
        "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, created_at, updated_at)"
        " VALUES ('dl_300', 300, 'boss', 'tk_2', 'assigned', ?, ?)",
        (TS, TS),
    )
    assert conn.execute("SELECT count(*) FROM deliveries WHERE id = 'dl_300'").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM deliveries WHERE id = 'dl_99'").fetchone()[0] == 1


def test_a_row_the_reasons_table_does_not_know_rolls_the_whole_batch_back() -> None:
    """The copy runs with foreign keys OFF (the runner's batch); the runner's foreign_key_check before COMMIT is what refuses it."""
    conn = _world()
    conn.execute(
        "DELETE FROM delivery_reasons WHERE id = 'planned'"
    )  # a reason some row uses, missing from the table
    with pytest.raises(ForeignKeyViolation):
        migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 107
    assert OLD_REASON in _table_sql(conn), "nothing was changed"


def _refused_with_nothing_changed(
    monkeypatch: pytest.MonkeyPatch, run_108: Callable[[sqlite3.Connection, list[str]], None]
) -> None:
    """Run 108 through the REAL runner (`migrate`), with its own statements run by `run_108` (the injected failure). The row check's
    INSERT is refused (`sqlite3.IntegrityError`), the runner rolls the whole batch back, and nothing changed: schema 107, the CHECK
    list, every row and rowid, the indexes and the trigger, the six child tables, and no copy or check table left."""
    conn = _world()
    rows, objects, children = _rows(conn), _objects(conn), _children(conn)
    real_apply = runner._apply

    def apply(c: sqlite3.Connection, number: int, path: Any) -> None:
        if number != 108:
            return real_apply(c, number, path)
        run_108(c, statements(path.read_text()))
        c.execute(f"PRAGMA user_version = {number}")
        return None

    monkeypatch.setattr(runner, "_apply", apply)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed: same_count = 1"):
        migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 107
    assert OLD_REASON in _table_sql(conn)
    assert _rows(conn) == rows and _objects(conn) == objects and _children(conn) == children
    names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'deliveries_%'")
    }
    assert names == set(), "no copy table and no check table is left"


def _then_after_copy_back(sql: str) -> Callable[[sqlite3.Connection, list[str]], None]:
    def run_108(c: sqlite3.Connection, script: list[str]) -> None:
        assert sum(s.startswith(COPY_BACK) for s in script) == 1
        for statement in script:
            c.execute(statement)
            if statement.startswith(COPY_BACK):
                c.execute(sql)

    return run_108


def test_the_row_check_refuses_a_lost_row_and_the_whole_batch_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One copied row deleted right after the copy back, before the row check: what a lost row would look like."""
    _refused_with_nothing_changed(
        monkeypatch, _then_after_copy_back("DELETE FROM deliveries WHERE id = 'dl_5'")
    )


def test_the_row_check_refuses_a_row_put_back_at_another_rowid_and_the_whole_batch_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same count and the same ids, but one row at another rowid (the queue orders by rowid)."""
    _refused_with_nothing_changed(
        monkeypatch, _then_after_copy_back("UPDATE deliveries SET rowid = 5000 WHERE id = 'dl_5'")
    )


def test_the_trigger_made_before_the_copy_back_is_refused_and_the_whole_batch_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """trg_tutorial_no_delivery made BEFORE the copy back: its RAISE(IGNORE) silently leaves out dl_99 (the tutorial project's
    earlier delivery), so the copy is one row short and the row check refuses it."""

    def trigger_first(c: sqlite3.Connection, script: list[str]) -> None:
        (trigger,) = [s for s in script if s.startswith("CREATE TRIGGER trg_tutorial_no_delivery")]
        rest = [s for s in script if s != trigger]
        at = next(i for i, s in enumerate(rest) if s.startswith(COPY_BACK))
        for statement in [*rest[:at], trigger, *rest[at:]]:
            c.execute(statement)

    _refused_with_nothing_changed(monkeypatch, trigger_first)
