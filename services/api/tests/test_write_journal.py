"""CL-853 S4 (§2.7): the write journal is a per-connection TEMP object, can be switched off, only
observes (counts and logs table + operation + rows, once per table), and a move or a label edit that
opens its scope is covered. In memory, the real domain functions."""

import logging
import sqlite3
from contextlib import nullcontext
from pathlib import Path

import pytest

from crewhub_loops.api.state import AppState
from crewhub_loops.auth import agents as agent_keys
from crewhub_loops.auth.permission_transitions import CREATIONS
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.auth.write_catalogue import Governed
from crewhub_loops.contracts.plugins import PluginDecision, PluginDecisionRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_admin,
    features,
    plugin_receipts,
    plugin_reviews,
    ready_for_deploy,
)
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.ticket_write import TicketChange
from crewhub_loops.domain.tickets import create_ticket, update_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from repo_files import files_in
from test_park_kept_every_writer import AGENTS, world
from test_plugin_permissions import ADMIN, OWNER, _install
from test_plugin_permissions import app as app
from test_plugin_receipts import approve, declared, mount, opt_in

READY = "lb_awaiting_deploy"


@pytest.fixture(autouse=True)
def _fresh_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wj.ENV, raising=False)
    wj.reset_process_state()


def _all_triggers() -> int:
    """The one of the sequence, three per table, and a fourth where several columns are the key."""
    return 1 + sum(4 if isinstance(g.key_col, tuple) else 3 for g in wj.GOVERNED.values())


def ready_ticket(db):  # noqa: ANN001, ANN201
    t = create_ticket(db, None, actor_id="nick", project="demo", title="secret title")
    t = move_ticket(
        db, None, str(t["id"]), actor_id="nick", version=int(t["version"]), status="in_progress",
        after_id=None,
    )  # fmt: skip
    with db.write() as conn:
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)", (t["id"], READY)
        )
    wj.reset_process_state()
    return t


def test_the_journal_is_temp_only_and_main_is_untouched() -> None:
    db, _ = world()
    before = (
        db.query("PRAGMA main.schema_version"),
        db.query("SELECT sql FROM main.sqlite_master"),
    )
    create_ticket(db, None, actor_id="nick", project="demo", title="t")  # installs and uses it
    after = (db.query("PRAGMA main.schema_version"), db.query("SELECT sql FROM main.sqlite_master"))
    assert [[tuple(r) for r in part] for part in after] == [
        [tuple(r) for r in part] for part in before
    ]
    assert not db.query(
        "SELECT 1 FROM main.sqlite_master WHERE name LIKE 'wj_%' OR name LIKE 'write_%'"
    )
    with write_tx(db, None) as tx:  # per connection: the temp schema holds it
        assert tx.query("SELECT 1 FROM temp.sqlite_master WHERE name = 'write_journal'")
        assert tx.write_journal_on
        made = tx.query_one("SELECT count(*) FROM temp.sqlite_master WHERE type = 'trigger'")[0]
        assert made == _all_triggers()
        installed = tx.query("SELECT name, tbl_name FROM temp.sqlite_master WHERE type = 'trigger'")
        expected = {f"wj_{table}_{op}": table for table in wj.GOVERNED for op in "iud"}
        several = [table for table, g in wj.GOVERNED.items() if isinstance(g.key_col, tuple)]
        expected |= {f"wj_{table}_k": table for table in several}
        expected["wj_seq"] = "write_journal"
        assert {row["name"]: row["tbl_name"] for row in installed} == expected
    assert wj.counts()[("tickets", "insert", "covered")] == 1  # it really ran on that write


def test_off_installs_nothing_and_the_write_is_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wj.ENV, "OFF")
    db, _ = world()
    created = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    assert created["title"] == "t"
    with write_tx(db, None) as tx:
        assert not tx.query("SELECT 1 FROM temp.sqlite_master WHERE name LIKE 'wj_%'")
        assert not tx.write_journal_on
    assert wj.counts() == {}


def test_off_says_so_once_in_the_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(wj.ENV, "off")
    db, _ = world()
    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        create_ticket(db, None, actor_id="nick", project="demo", title="t")
        create_ticket(db, None, actor_id="nick", project="demo", title="u")
    assert [r.getMessage() for r in caplog.records] == [
        "write journal: switched off by CHL_WRITE_JOURNAL=off"
    ]


def test_a_write_outside_a_scope_is_logged_once_with_no_row_values(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    db, _ = world()
    wj.sandbox(db)  # Deliberately remove the creation mapping for these two writes.
    monkeypatch.delitem(CREATIONS, "backlog")
    wj.reset_process_state()
    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        create_ticket(db, None, actor_id="nick", project="demo", title="secret title")
        create_ticket(db, None, actor_id="nick", project="demo", title="secret title 2")
    lines = [r.getMessage() for r in caplog.records]
    assert lines == [
        "write journal: a write the permission table has no row for (ticket creation)",
        "write journal: table tickets, insert, group all, action none:"
        " 1 row(s) outside an authorized scope",
    ]
    assert wj.counts()[("tickets", "insert", "uncovered")] == 2


def test_the_log_names_each_new_group_and_action_once_and_no_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, _ = world()
    ticket = str(create_ticket(db, None, actor_id="nick", project="demo", title="First")["id"])
    wj.sandbox(db)  # Every write below but the first is outside its approval on purpose.
    wj.reset_process_state()
    own = (wj.Entry("tickets", "update", ticket, columns=frozenset({"text"})),)

    def write(action: str | None, column: str, value: str) -> None:
        actions, mine = ((), True) if action == "own" else ((action,), False)
        with write_tx(db) as tx:
            with wj.authorize(tx, actions, own, own_state=mine) if action else nullcontext():
                tx.execute(f"UPDATE tickets SET {column} = ? WHERE id = ?", (value, ticket))

    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        write("release.edit", "title", "covered")
        for value in ("high", "low"):  # the second is no new combination
            write("release.edit", "priority", value)
        write("ticket.edit_text", "priority", "high")
        write(None, "priority", "low")
        write(None, "title", "secret title")
        write("secret name", "priority", "high")
        write("send_to", "priority", "low")  # an automation
        write("own", "priority", "high")
    line = "write journal: table tickets, update, group {}, action {}: 1 row(s) outside an"
    assert [r.getMessage() for r in caplog.records] == [
        line.format(group, action) + " authorized scope"
        for group, action in (
            ("fields", "release.edit"),
            ("fields", "ticket.edit_text"),
            ("fields", "none"),
            ("text", "none"),
            ("fields", "unknown"),
            ("fields", "send_to"),
            ("fields", "own"),
        )
    ]
    assert wj.counts()[("tickets", "update", "uncovered")] == 8
    wj.sandbox_take()  # leave nothing of it for a later test


def test_a_move_that_drops_ready_is_covered_by_its_own_footprint() -> None:
    db, _ = world()
    t = ready_ticket(db)
    move_ticket(
        db, None, str(t["id"]), actor_id="nick", version=int(t["version"]), status="review",
        after_id=None,
    )  # fmt: skip
    assert wj.counts() == {
        ("tickets", "update", "covered"): 1,
        ("ticket_labels", "delete", "covered"): 1,
    }


def test_a_ready_change_covers_its_label_and_version_only_once() -> None:
    db, _ = world()
    features.set_feature(db, None, "demo", features.DEPLOY, True, revision=0, actor_id="nick")
    ticket = ready_ticket(db)
    tid = str(ticket["id"])
    events = "SELECT seq FROM events WHERE ticket_id = ? AND type = 'ticket.updated'"
    for ready, actor, op in [(False, "nick", "delete"), (True, "lead", "insert")]:
        wj.reset_process_state()
        version = int(ticket["version"])
        before = len(db.query(events, (tid,)))
        ticket = ready_for_deploy.set_ready(
            db, None, tid, actor_id=actor, version=version, ready=ready
        )
        assert ticket["version"] == version + 1
        assert ready_for_deploy.is_ready(db, ticket) is ready
        repeated = ready_for_deploy.set_ready(
            db, None, tid, actor_id=actor, version=version + 1, ready=ready
        )
        assert repeated["version"] == ticket["version"]
        assert len(db.query(events, (tid,))) == before + 1
        assert wj.counts() == {
            ("ticket_labels", op, "covered"): 1,
            ("tickets", "update", "covered"): 1,
        }


def test_ready_bookkeeping_excludes_other_tickets_and_unrelated_columns(
    monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    db, _ = world()
    features.set_feature(db, None, "demo", features.DEPLOY, True, revision=0, actor_id="nick")
    other = create_ticket(db, None, actor_id="nick", project="demo", title="other")
    ticket = ready_ticket(db)
    wj.sandbox(db)  # Deliberately plant two writes outside the expected footprint.
    bump = ready_for_deploy.change_ticket

    def also_edit(tx: Tx, ticket_id: str, *, intent: TicketChange) -> None:
        bump(tx, ticket_id, intent=intent)
        bump(tx, str(other["id"]))
        tx.execute("UPDATE tickets SET title = 'unrelated' WHERE id = ?", (ticket_id,))

    monkeypatch.setattr(ready_for_deploy, "change_ticket", also_edit)
    ready_for_deploy.set_ready(
        db, None, str(ticket["id"]), actor_id="nick", version=int(ticket["version"]), ready=False
    )
    rows, off = wj.sandbox_take()
    assert not off
    assert sorted(obj for _, _, obj, _ in rows) == sorted([other["id"], ticket["id"]])
    assert wj.counts()[("tickets", "update", "covered")] == 1


def test_an_ordinary_label_edit_on_a_ready_ticket_journals_no_ready_row() -> None:
    db, _ = world()
    t = ready_ticket(db)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO labels (id, project_id, name, color, created_at)"
            " VALUES ('lb_x', NULL, 'x', 'coral', '2026-01-01T00:00:00Z')"
        )
    wj.reset_process_state()
    update_ticket(
        db, None, str(t["id"]), actor_id="nick", version=int(t["version"]),
        changes={"labels": [READY, "lb_x"]},
    )  # fmt: skip
    got = {k: v for k, v in wj.counts().items() if k[0] == "ticket_labels"}
    assert got == {("ticket_labels", "insert", "covered"): 1}


def test_a_move_that_writes_another_status_than_its_footprint_is_counted_uncovered() -> None:
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    wj.reset_process_state()
    with write_tx(db, None) as tx:  # a scope that says "planned", a write that says "review"
        with wj.authorize(
            tx,
            ("ticket.move_plan",),
            (wj.Entry("tickets", "update", str(t["id"]), value="planned"),),
        ):
            tx.execute("UPDATE tickets SET status = 'review' WHERE id = ?", (t["id"],))
    assert wj.counts() == {("tickets", "update", "uncovered"): 1}


def test_compose_passes_the_switch_to_the_api_with_a_default_that_leaves_it_on() -> None:
    import yaml

    compose = Path(__file__).resolve().parents[3] / "compose.yaml"
    environment = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]["api"][
        "environment"
    ]
    assert environment[wj.ENV] == "${CHL_WRITE_JOURNAL:-on}"


def test_a_bare_database_write_leaves_no_journal_rows_for_the_next_transaction() -> None:
    db, _ = world()
    t = create_ticket(
        db, None, actor_id="nick", project="demo", title="t"
    )  # the journal is installed
    wj.reset_process_state()
    with db.write() as conn:  # not a write_tx: the triggers record nothing
        conn.execute("UPDATE tickets SET title = 'bare' WHERE id = ?", (t["id"],))
        assert conn.execute("SELECT count(*) FROM temp.write_journal").fetchone()[0] == 0
    with write_tx(db, None) as tx:
        tx.execute("UPDATE tickets SET title = 'tx' WHERE id = ?", (t["id"],))
    assert wj.counts() == {("tickets", "update", "uncovered"): 1}  # its own row only


def test_a_failing_journal_never_fails_the_write_and_switches_itself_off_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db, _ = world()

    def broken(*_args: object) -> bool:
        raise RuntimeError("planted")

    monkeypatch.setattr(wj, "_covered", broken)
    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        a = create_ticket(db, None, actor_id="nick", project="demo", title="a")
        b = create_ticket(db, None, actor_id="nick", project="demo", title="b")
    assert (a["title"], b["title"]) == ("a", "b")  # both writes went through
    assert [r.getMessage() for r in caplog.records] == [
        "write journal: switched off for this process (observation, RuntimeError)"
    ]
    assert not wj.enabled()


def test_a_log_handler_that_raises_does_not_reach_the_write(
    monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    db, _ = world()
    wj.sandbox(db)  # Force the uncovered-row warning the handler rejects.
    monkeypatch.delitem(CREATIONS, "backlog")

    def broken(*_args: object, **_kw: object) -> None:
        raise RuntimeError("handler")

    monkeypatch.setattr(wj.log, "warning", broken)
    created = create_ticket(
        db, None, actor_id="nick", project="demo", title="t"
    )  # logs an uncovered row
    assert created["title"] == "t"
    assert not wj.enabled()


def test_a_declaration_that_does_not_fit_the_schema_installs_nothing_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from crewhub_loops.auth import write_catalogue as cat

    monkeypatch.setitem(wj.GOVERNED, "tickets", cat.Governed("no_such_column", None, "status"))
    db, _ = world()
    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        created = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    assert created["title"] == "t"
    with db.write() as conn:
        assert not conn.execute("SELECT 1 FROM temp.sqlite_master").fetchone()  # nothing made
    assert [r.getMessage() for r in caplog.records] == [
        "write journal: switched off for this process"
        " (the declaration does not fit the schema: tickets)"
    ]
    assert (wj.status()["table"], wj.status()["shape"]) == ("tickets", True)


def test_only_a_table_of_another_shape_says_that_a_restart_does_not_help(
    monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    db = _keys_world()
    _break(db)
    _revoke(db)  # the journal's own fault, at a change of a table
    assert (wj.status()["state"], wj.status()["shape"]) == ("failed", False)
    wj.revive()
    other, _ = world()
    wj.sandbox(other)
    with other.exclusive("a test: the first write starts the journal") as conn:
        wj._clear(conn)
    monkeypatch.setattr(wj, "install", lambda _conn: False)  # and nothing is wrong with a table
    _live(other)
    with write_tx(other, None):
        pass
    assert (wj.status()["state"], wj.status()["table"]) == ("failed", None)
    assert wj.status()["shape"] is False


def test_a_scope_with_the_wrong_action_does_not_cover_a_row_that_names_another() -> None:
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    wj.reset_process_state()
    entry = wj.Entry("tickets", "update", str(t["id"]), actions=("ticket.mark_ready",))
    with write_tx(db, None) as tx:
        with wj.authorize(tx, ("ticket.set_fields",), (entry,)):  # the replaced action
            tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (t["id"],))
        with wj.authorize(
            tx, (), (wj.Entry("tickets", "update", str(t["id"])),)
        ):  # no action at all
            tx.execute("UPDATE tickets SET title = 'y' WHERE id = ?", (t["id"],))
    assert wj.counts() == {("tickets", "update", "uncovered"): 2}


def test_a_mixed_ticket_edit_needs_every_action_on_the_same_row() -> None:
    required = ("ticket.edit_text", "ticket.set_fields")
    entry = wj.Entry(
        "tickets", "update", "t", columns=frozenset({"text"}), required_actions=required
    )
    scope = wj.Scope(required, (entry,))
    assert wj._covered(scope, "tickets", "update", "t", "", "text,", None)
    assert not wj._covered(scope, "tickets", "update", "other", "", "text,", None)
    assert not wj._covered(scope, "tickets", "update", "t", "", "text,wait,", None)
    for action in required:
        partial = wj.Scope((action,), (entry,))
        assert not wj._covered(partial, "tickets", "update", "t", "", "text,", None)
    own = wj.Scope(required, (entry,), own_state=True)
    assert not wj._covered(own, "tickets", "update", "t", "", "text,", None)


def test_required_actions_and_alternatives_must_both_match() -> None:
    alternatives = ("ticket.mark_ready", "ticket.set_fields")
    required = ("ticket.edit_text",)
    entry = wj.Entry("tickets", "update", "t", actions=alternatives, required_actions=required)
    for actions in (alternatives, required):
        scope = wj.Scope(actions, (entry,))
        assert not wj._covered(scope, "tickets", "update", "t", "", "bookkeeping,", None)
    for action in alternatives:
        scope = wj.Scope((action, *required), (entry,))
        assert wj._covered(scope, "tickets", "update", "t", "", "bookkeeping,", None)
    empty = wj.Entry("tickets", "update", "t", actions=alternatives, required_actions=())
    scope = wj.Scope(alternatives, (empty,))
    assert not wj._covered(scope, "tickets", "update", "t", "", "bookkeeping,", None)


def test_a_no_op_delegated_write_inside_a_scope_still_passes_the_consume_guard() -> None:
    from crewhub_loops.db.connection import delegated_in_flight
    from crewhub_loops.domain.delegations import _InFlight

    db, _ = world()
    create_ticket(db, None, actor_id="nick", project="demo", title="t")  # the journal is installed
    token = delegated_in_flight.set(_InFlight("dl_none"))
    try:
        with write_tx(db, None) as tx:  # changes no row of its own: only the journal writes (temp)
            with wj.authorize(tx, ("ticket.set_fields",), ()):
                pass
    finally:
        delegated_in_flight.reset(token)


def test_the_consume_guard_still_refuses_a_real_change_that_does_not_consume() -> None:
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.db.connection import delegated_in_flight
    from crewhub_loops.domain.delegations import _InFlight

    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    token = delegated_in_flight.set(_InFlight("dl_none"))
    try:
        with pytest.raises(ApiError) as refused:
            with write_tx(db, None) as tx:  # a MAIN-table change, the request not consumed
                with wj.authorize(tx, ("ticket.set_fields",), ()):
                    tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (t["id"],))
    finally:
        delegated_in_flight.reset(token)
    assert refused.value.code == "delegation_not_consumed"
    assert db.query_one("SELECT title FROM tickets WHERE id = ?", (t["id"],))["title"] == "t"


def test_a_move_that_renumbers_the_column_covers_the_other_tickets_position() -> None:
    db, _ = world()
    made = [create_ticket(db, None, actor_id="nick", project="demo", title=n) for n in "abc"]
    ids = [str(t["id"]) for t in made]
    with write_tx(db, None) as tx:  # squeeze two positions to under 1e-6 apart
        tx.execute("UPDATE tickets SET position = 1 WHERE id = ?", (ids[0],))
        tx.execute("UPDATE tickets SET position = 1.0000001 WHERE id = ?", (ids[1],))
    wj.reset_process_state()
    move_ticket(
        db, None, ids[2], actor_id="nick", version=int(made[2]["version"]),
        status=str(made[2]["status"]), after_id=ids[0],
    )  # fmt: skip
    assert not any(k[2] == "uncovered" for k in wj.counts() if k[0] == "tickets"), wj.counts()


def test_every_statement_the_journal_runs_is_temp_only(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = wj._temp_only

    def record(sql: str, generated: frozenset[str] = frozenset()) -> None:
        seen.append(sql)
        real(sql, generated)

    monkeypatch.setattr(wj, "_temp_only", record)
    db, _ = world()
    t = create_ticket(
        db, None, actor_id="nick", project="demo", title="t"
    )  # install, begin, observe
    with write_tx(db, None) as tx:  # a scope
        with wj.authorize(
            tx, ("ticket.set_fields",), (wj.Entry("tickets", "update", str(t["id"])),)
        ):
            tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (t["id"],))
    monkeypatch.setattr(wj, "_covered", lambda *_a: 1 / 0)  # the failure path
    create_ticket(db, None, actor_id="nick", project="demo", title="u")
    assert len(seen) > 10
    triggers = [q for q in seen if q.startswith("CREATE TEMP TRIGGER")]
    # the sequence trigger, three per governed table
    assert len(triggers) == _all_triggers()
    with db.write() as conn:
        generated = {q for t, g in wj.GOVERNED.items() for q in wj._trigger_sql(conn, t, g)}
    assert set(triggers) == generated | {wj._SEQ_TRIGGER}  # byte-equal to what the generator builds
    assert all(wj._TEMP_ONLY.match(q) for q in seen if q not in triggers)
    assert not any(" main." in sql.lower() for sql in seen if not sql.startswith("CREATE"))
    kinds = {sql.split("temp.")[0].split(" ")[0] for sql in seen}
    assert {"CREATE", "INSERT", "DELETE"} <= kinds


def test_a_journal_statement_on_a_main_table_is_refused_and_the_write_goes_on() -> None:
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    with db.write() as conn:
        for sql in (
            "UPDATE tickets SET title = 'x'",
            "DELETE FROM tickets",
            "INSERT INTO main.tickets SELECT * FROM tickets",
            "UPDATE temp.write_journal SET seq = 1; UPDATE tickets SET title = 'x'",
            "INSERT INTO temp.write_journal SELECT 1 FROM main.tickets",
        ):
            with pytest.raises(ValueError):
                wj._run(conn, sql)
    assert db.query_one("SELECT title FROM tickets WHERE id = ?", (t["id"],))["title"] == "t"


def test_a_move_with_the_journal_off_reads_nothing_journal_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from crewhub_loops.domain import board

    monkeypatch.setenv(wj.ENV, "off")
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    narrow = db.query_one("SELECT id, status FROM tickets WHERE id = ?", (t["id"],))
    with write_tx(db, None) as tx:  # an old schema's row: no park, resolution or subtask columns
        board._move_scope(tx, narrow, "in_progress", (None, None))  # no IndexError
        board._renumber_scope(tx, narrow, "in_progress", (None, None), [str(t["id"])])
    moved = move_ticket(
        db, None, str(t["id"]), actor_id="nick", version=int(t["version"]), status="in_progress",
        after_id=None,
    )  # fmt: skip
    assert moved["status"] == "in_progress"


def test_an_unsupported_move_is_counted_uncovered_and_said_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from crewhub_loops.domain import board

    db, _ = world()
    made = [create_ticket(db, None, actor_id="nick", project="demo", title=n) for n in "ab"]
    row = db.query_one("SELECT * FROM tickets WHERE id = ?", (made[0]["id"],))
    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        with write_tx(db, None):
            assert board._move_actions(row, "no_such_status", (None, None)) == ()
            board._move_actions(row, "no_such_status", (None, None))
    assert len([r for r in caplog.records if "no row for" in r.getMessage()]) == 1


def test_a_reorder_inside_done_that_renumbers_is_covered() -> None:
    db, _ = world()
    made = [create_ticket(db, None, actor_id="nick", project="demo", title=n) for n in "abc"]
    ids = [str(t["id"]) for t in made]
    for t in made:  # all three to Done
        move_ticket(db, None, str(t["id"]), actor_id="nick", version=int(t["version"]), status="done", after_id=None)  # fmt: skip
    with write_tx(db, None) as tx:  # squeeze two positions to under 1e-6 apart
        tx.execute("UPDATE tickets SET position = 1 WHERE id = ?", (ids[0],))
        tx.execute("UPDATE tickets SET position = 1.0000001 WHERE id = ?", (ids[1],))
    wj.reset_process_state()
    fresh = db.query_one("SELECT version FROM tickets WHERE id = ?", (ids[2],))
    move_ticket(
        db, None, ids[2], actor_id="nick", version=int(fresh["version"]), status="done",
        after_id=ids[0],
    )  # fmt: skip
    assert wj.counts().get(("tickets", "update", "covered"), 0) >= 4, wj.counts()  # it renumbered
    assert not any(k[2] == "uncovered" for k in wj.counts() if k[0] == "tickets"), wj.counts()


def test_a_move_and_a_reorder_on_an_old_schema_pass_with_the_journal_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The schema as it was before migration 050: no park columns, triggers or index."""
    monkeypatch.setenv(wj.ENV, "off")
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="a")
    u = create_ticket(db, None, actor_id="nick", project="demo", title="b")
    with db.write() as conn:
        for trigger in (
            "trg_tickets_park_whole",
            "trg_tickets_park_to_parker",
            "trg_tickets_park_clear",
        ):
            conn.execute(f"DROP TRIGGER {trigger}")
        conn.execute("DROP INDEX idx_tickets_parked")
        for col in ("until", "reason", "by", "at", "kept_at", "kept_for"):
            conn.execute(f"ALTER TABLE tickets DROP COLUMN parked_{col}")
        assert not [r for r in conn.execute("PRAGMA table_info(tickets)") if "parked" in r[1]]
    moved = move_ticket(
        db, None, str(t["id"]), actor_id="nick", version=int(t["version"]), status="in_progress",
        after_id=None,
    )  # fmt: skip
    assert moved["status"] == "in_progress"
    reordered = move_ticket(
        db, None, str(u["id"]), actor_id="nick", version=int(u["version"]), status="in_progress",
        after_id=str(t["id"]),
    )  # fmt: skip
    assert reordered["status"] == "in_progress"


def test_only_the_generated_trigger_strings_are_accepted() -> None:
    db, _ = world()
    with db.write() as conn:
        good = frozenset(q for t, g in wj.GOVERNED.items() for q in wj._trigger_sql(conn, t, g)) | {
            wj._SEQ_TRIGGER
        }
    for q in good:
        wj._temp_only(q, good)
    first = next(q for q in good if "wj_tickets_i " in q)
    for bad in (
        first.replace("main.tickets", "main.labels"),
        first.replace("SELECT wj_own();", "UPDATE tickets SET title = 'x'; SELECT wj_own();"),
        first.replace("= 1 BEGIN", "= 1  BEGIN"),  # one space of a generated trigger
        wj._SEQ_TRIGGER.replace("RAISE(ABORT", "RAISE(IGNORE"),
        "CREATE TEMP TRIGGER wj_x AFTER INSERT ON main.tickets BEGIN DELETE FROM tickets; END",
    ):
        assert bad not in good
        with pytest.raises(ValueError):
            wj._temp_only(bad, good)
    with pytest.raises(ValueError):
        wj._temp_only(first)  # no generated set: no trigger at all


def test_every_governed_table_journals_a_real_insert_update_and_delete() -> None:
    """A slip in the generator (a column a delete trigger cannot read) fails here, not in a user's
    write. Every mutable operation leaves a journal row. The receipt ledger rejects edits."""
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")  # installs the journal
    tid = str(t["id"])
    with db.write() as conn:
        names = [r[1] for r in conn.execute("PRAGMA table_info(tickets)")]
        conn.execute(
            "INSERT INTO labels (id, project_id, name, color, created_at)"
            " VALUES ('lb_x', NULL, 'x', 'coral', '2026-01-01T00:00:00Z')"
        )
        conn.execute("INSERT INTO hosts (id, label, created_at) VALUES ('hs_x', 'x', 'now')")
        conn.execute("INSERT INTO project_access_seed VALUES (1,'s','nick','t')")
        conn.execute(
            "INSERT INTO threads (id,project_id,title,author_id,created_at,last_message_at)"
            " SELECT 'th_x',id,'A thread','nick','t','t' FROM projects WHERE slug='demo'"
        )
        conn.execute(
            "INSERT INTO thread_messages VALUES ('th_x',1,'nick','a','Hello','','t',NULL,NULL)"
        )
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) SELECT id,1,'s','seed','nick','t' FROM projects WHERE slug='demo'"
        )
        conn.execute(
            "INSERT INTO project_roles SELECT id,'nick','viewer','admin',1,NULL FROM projects"
            " WHERE slug='demo'"
        )
    swap = {"id": "'tk_zz'", "number": "9999", "key": "'DM-9999'"}
    copy_sql = (  # a copy of the ticket under a new id, number and key
        f"INSERT INTO tickets ({', '.join(names)}) SELECT "
        f"{', '.join(swap.get(n, n) for n in names)} FROM tickets WHERE id = ?"
    )
    steps = {
        "tickets": (
            ("insert", copy_sql),
            ("update", "UPDATE tickets SET title = 'zz' WHERE id = 'tk_zz'"),
            ("delete", "DELETE FROM tickets WHERE id = 'tk_zz'"),
        ),
        "automation_recovery": (
            ("insert", "INSERT INTO automation_recovery (project_id,revision,event_seq,event_at,event_refs,result,actor_id,saved_at) SELECT project_id,1,seq,ts,'{}','waiting','system',ts FROM events WHERE ticket_id=? LIMIT 1"),
            ("update", "UPDATE automation_recovery SET actor_id='nick'"),
            ("delete", "DELETE FROM automation_recovery"),
        ),
        "plugin_permission_receipts": (
            ("insert", "INSERT INTO plugin_permission_receipts (project_id,receipt_id,plugin_id,channel,revision,decision,actor_id,saved_at) SELECT id,'demo:stable:1','demo','stable',1,'revoke','nick','t' FROM projects WHERE slug='demo'"),
            ("update", "UPDATE plugin_permission_receipts SET actor_id='nick'"),
            ("delete", "DELETE FROM plugin_permission_receipts"),
        ),
        "ticket_labels": (
            ("insert", "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, 'lb_awaiting_deploy')"),
            ("update", "UPDATE ticket_labels SET label_id = 'lb_x' WHERE ticket_id = ?"),
            ("delete", "DELETE FROM ticket_labels WHERE ticket_id = ?"),
        ),
        "host_keys": (
            ("insert", "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES ('f', 'hs_x', 'd', 'now')"),
            ("update", "UPDATE host_keys SET last_used_at = 'now' WHERE fingerprint = 'f'"),
            ("delete", "DELETE FROM host_keys WHERE fingerprint = 'f'"),
        ),
        "hosts": (
            ("insert", "INSERT INTO hosts (id, label, created_at) VALUES ('hs_y', 'y', 'now')"),
            ("update", "UPDATE hosts SET disabled = 1 WHERE id = 'hs_y'"),
            ("delete", "DELETE FROM hosts WHERE id = 'hs_y'"),
        ),
        "principals": (
            ("insert", "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ada', 'user', 'Ada', 'now')"),
            ("update", "UPDATE principals SET display_name = 'A' WHERE id = 'ada'"),
            ("delete", "DELETE FROM principals WHERE id = 'ada'"),
        ),
        "users": (
            ("insert", "INSERT INTO users (principal_id, role, updated_at) VALUES ('lead', 'member', 'now')"),
            ("update", "UPDATE users SET theme = 'dark' WHERE principal_id = 'lead'"),
            ("delete", "DELETE FROM users WHERE principal_id = 'lead'"),
        ),
        "agents": (
            ("insert", "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('nick', 's', 'lead')"),
            ("update", "UPDATE agents SET disabled = 1 WHERE principal_id = 'nick'"),
            ("delete", "DELETE FROM agents WHERE principal_id = 'nick'"),
        ),
        "external_agent_limits": (
            ("insert", "INSERT INTO external_agent_limits (agent_id, per_hour) SELECT principal_id, 5 FROM agents LIMIT 1"),
            ("update", "UPDATE external_agent_limits SET per_hour = 6"),
            ("delete", "DELETE FROM external_agent_limits"),
        ),
        "external_agent_wakes": (
            ("insert", "INSERT INTO external_agent_wakes (agent_id, lead_id) SELECT principal_id, principal_id FROM agents LIMIT 1"),
            ("update", "UPDATE external_agent_wakes SET agent_id = lead_id"),
            ("delete", "DELETE FROM external_agent_wakes"),
        ),
        "threads": (
            ("insert", "INSERT INTO threads (id, project_id, title, author_id, created_at, last_message_at) SELECT 'th_y', id, 'A thread', 'nick', 't', 't' FROM projects WHERE slug='demo'"),
            ("update", "UPDATE threads SET last_message_at = 'u' WHERE id = 'th_y'"),
            ("delete", "DELETE FROM threads WHERE id = 'th_y'"),
        ),
        "thread_messages": (
            ("insert", "INSERT INTO thread_messages (thread_id, number, author_id, client_id, spoken, created_at) VALUES ('th_x', 2, 'nick', 'b', 'Hello', 't')"),
            ("update", "UPDATE thread_messages SET longer = 'More' WHERE number = 2"),
            ("delete", "DELETE FROM thread_messages WHERE number = 2"),
        ),
        "thread_reads": (
            ("insert", "INSERT INTO thread_reads (thread_id, reader_id, read_to, read_at) VALUES ('th_x', 'nick', 1, 't')"),
            ("update", "UPDATE thread_reads SET read_at = 'u' WHERE thread_id = 'th_x'"),
            ("delete", "DELETE FROM thread_reads WHERE thread_id = 'th_x'"),
        ),
        "agent_keys": (
            ("insert", "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at) SELECT 'f', principal_id, 'd', 'now' FROM agents LIMIT 1"),
            ("update", "UPDATE agent_keys SET last_used_at = 'now' WHERE fingerprint = 'f'"),
            ("delete", "DELETE FROM agent_keys WHERE fingerprint = 'f'"),
        ),
        "project_own_roles": (
            ("insert", "INSERT INTO project_own_roles (project_id,role,from_rev) SELECT id,'reviewer',1 FROM projects WHERE slug='demo'"),
            ("update", "UPDATE project_own_roles SET role='planner'"),
            ("delete", "DELETE FROM project_own_roles"),
        ),
        "project_own_role_actions": (
            ("insert", "INSERT INTO project_own_role_actions (project_id,role,action,from_rev) SELECT id,'reviewer','ticket.close',1 FROM projects WHERE slug='demo'"),
            ("update", "UPDATE project_own_role_actions SET role='planner'"),
            ("delete", "DELETE FROM project_own_role_actions"),
        ),
        "project_status_rules": (
            ("insert", "INSERT INTO project_status_rules (project_id,change,action,from_rev) SELECT id,'move:backlog>planned:open','none',1 FROM projects WHERE slug='demo'"),
            ("update", "UPDATE project_status_rules SET action='ticket.close'"),
            ("delete", "DELETE FROM project_status_rules"),
        ),
        "project_access_revisions": (
            ("insert", "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at) SELECT id,2,'n','save','nick','t' FROM projects WHERE slug='demo'"),
            ("update", "UPDATE project_access_revisions SET plan_kind='compat'"),
            ("delete", "DELETE FROM project_access_revisions"),
        ),
        "project_roles": (  # in the revision of the steps above
            ("insert", "INSERT INTO project_roles SELECT id,'nick','planner','admin',2,NULL FROM projects WHERE slug='demo'"),
            ("update", "UPDATE project_roles SET to_rev=2 WHERE from_rev=1"),
            ("delete", "DELETE FROM project_roles"),
        ),
    }  # fmt: skip
    assert set(steps) == set(wj.GOVERNED), "a governed table needs its three steps here"
    # SQLite resolves the unqualified names in a trigger body. Check its actual destinations
    # independently of the SQL generator, including writes that would affect zero rows.
    writes = set()

    def observe(action, target, _column, schema, source):
        if (
            source
            and source.startswith("wj_")
            and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)
        ):
            writes.add((source, action, schema, target))
        return sqlite3.SQLITE_OK

    for table, ops in steps.items():
        for op, sql in ops:
            with write_tx(db, None) as tx:
                with db.authorizing(observe):
                    fixed = {
                        "plugin_permission_receipts": "plugin_receipt_fixed",
                        "automation_recovery": "automation_recovery_fixed",
                        "project_own_roles": "own_role_fixed",
                        "project_own_role_actions": "own_role_action_fixed",
                        "project_status_rules": "status_rule_fixed",
                        "project_access_revisions": "access_revision_fixed",
                        "project_roles": "access_role_fixed",
                    }
                    ends = (table, op) == ("project_roles", "update")  # the one change it knows
                    if table in fixed and op in {"update", "delete"} and not ends:
                        with pytest.raises(sqlite3.IntegrityError, match=fixed[table]):
                            tx.execute(sql)
                        assert not tx.query("SELECT tbl, op FROM temp.write_journal")
                        continue
                    tx.execute(sql, (tid,) if "?" in sql else ())
                rows = tx.query("SELECT tbl, op FROM temp.write_journal")
                assert [(r["tbl"], r["op"]) for r in rows] == [(table, op)], (table, op)
    assert writes == {
        (f"wj_{table}_{op}", sqlite3.SQLITE_INSERT, "temp", "write_journal")
        for table in steps
        for op in ("iudk" if isinstance(wj.GOVERNED[table].key_col, tuple) else "iud")
    }  # wj_seq validates the sequence without writing anything


@pytest.fixture
def keyed(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """A governed table whose rows take two columns beside the object to name."""
    db, _ = world()
    wj.sandbox(db)
    with db.write() as conn:
        conn.execute(
            "CREATE TABLE zz (id TEXT, a TEXT, rev INTEGER, v TEXT, PRIMARY KEY (id,a,rev))"
        )
        wj._clear(conn)  # the next write makes the journal again, with this table
    monkeypatch.setitem(wj.GOVERNED, "zz", Governed("id", ("a", "rev"), None))
    return db


ODD = 'q"b\\é/,1]'
INTO_ZZ = "INSERT INTO zz VALUES ('p',?,?,'x')"


def _counted(db, sql: str, values: tuple[object, ...], *keys: tuple[str, int], **entry):  # noqa: ANN001, ANN003, ANN202
    """Run one write in a scope that names these rows: (covered, counted as not approved)."""
    wj.reset_process_state()
    op = sql.split()[0].lower()
    with write_tx(db, None) as tx:
        rows = [
            wj.Entry("zz", op, "p", wj.row_key(tx, "zz", rev=rev, a=a), **entry) for a, rev in keys
        ]
        with wj.authorize(tx, ("ticket.close",), tuple(rows)):
            tx.execute(sql, values)
    done = wj.counts()
    return tuple(
        sum(n for (_, _, kind), n in done.items() if kind == k) for k in ("covered", "uncovered")
    )


def test_a_row_named_by_several_columns_is_covered_only_by_its_whole_key(keyed) -> None:  # noqa: ANN001
    assert _counted(keyed, INTO_ZZ, (ODD, 3), (ODD, 3)) == (1, 0)
    assert _counted(keyed, INTO_ZZ, (ODD, 4), (ODD, 3)) == (0, 1)  # one column differs
    assert _counted(keyed, INTO_ZZ, ('q","b', 1), ("q", 1)) == (0, 1)
    assert _counted(keyed, INTO_ZZ, (7, "8"), (7, "8")) == (1, 0)  # stored as "7" and 8
    edit = "UPDATE zz SET v = 'y' WHERE rev = ?"
    assert _counted(keyed, edit, (3,), (ODD, 3), columns=frozenset({"v"})) == (1, 0)
    assert _counted(keyed, "DELETE FROM zz WHERE rev = ?", (4,), (ODD, 4)) == (1, 0)


def test_a_change_of_the_key_itself_counts_for_the_old_row_and_the_new_one(keyed) -> None:  # noqa: ANN001
    assert _counted(keyed, INTO_ZZ, ("a", 1), ("a", 1)) == (1, 0)
    move = "UPDATE zz SET rev = ?"
    assert _counted(keyed, move, (2,), ("a", 2)) == (1, 1)
    assert _counted(keyed, move, (3,), ("a", 3), ("a", 2)) == (2, 0)


def test_raw_bytes_in_a_key_are_refused_at_the_set_up_and_never_stop_a_write(keyed) -> None:  # noqa: ANN001
    with write_tx(keyed, None) as tx:
        for parts in ({"a": b"x", "rev": 1}, {"a": "x"}, {"a": "x", "rev": 1, "v": "y"}):
            with pytest.raises(ValueError, match="of a row of zz"):
                wj.row_key(tx, "zz", **parts)
        with pytest.raises(ValueError, match="not the key"):
            wj.row_key(tx, "tickets", id="x")
    assert _counted(keyed, INTO_ZZ, (b"x", 1), ("x", 1)) == (0, 1)
    assert keyed.query_one("SELECT count(*) AS n FROM zz")["n"] == 1
    assert wj.status()["state"] == "on"


def test_a_table_with_one_key_column_keeps_the_journal_it_had() -> None:
    db, _ = world()
    with db.write() as conn:
        for table, g in wj.GOVERNED.items():
            made = wj._trigger_sql(conn, table, g)
            if not isinstance(g.key_col, tuple):
                assert len(made) == 3 and "json_array" not in "".join(made)
        first = wj._trigger_sql(conn, "ticket_labels", wj.GOVERNED["ticket_labels"])[0]
    assert first == (
        "CREATE TEMP TRIGGER wj_ticket_labels_i AFTER INSERT ON main.ticket_labels WHEN wj_active()"
        " = 1 BEGIN INSERT INTO write_journal (seq, tbl, op, object_id, row_key, cols, val, scope_id)"
        " VALUES ((SELECT COALESCE(MAX(seq), 0) + 1 FROM write_journal), 'ticket_labels', 'insert',"
        " NEW.ticket_id, NEW.label_id, '*', NULL, (SELECT MAX(scope_id) FROM write_scope_open));"
        " SELECT wj_own(); END"
    )


def test_a_reused_connection_id_never_inherits_the_old_count() -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (a)")
    wj._own[id(conn)] = (5, 100)  # a dead connection's entry, left under the id this one reuses
    assert wj.own_changes(conn) == 0  # its total_changes is below the stored one: reset
    conn.executemany(
        "INSERT INTO t VALUES (?)", [(i,) for i in range(150)]
    )  # crosses the old total
    assert wj.net_changes(conn) == 150
    wj._own[id(conn)] = (7, conn.total_changes)  # a live connection's count stays
    assert wj.own_changes(conn) == 7


def test_a_failed_statement_after_a_journal_row_does_not_look_like_a_change() -> None:
    import sqlite3

    from crewhub_loops.db.connection import delegated_in_flight
    from crewhub_loops.domain.delegations import _InFlight

    db, _ = world()
    t = ready_ticket(db)  # the journal is installed; the label row exists
    token = delegated_in_flight.set(_InFlight("dl_none"))
    try:
        with write_tx(db, None) as tx:  # the 2nd row repeats the 1st: the statement rolls back
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute(
                    "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?), (?, ?)",
                    (t["id"], "lb_x", t["id"], "lb_x"),
                )
    finally:
        delegated_in_flight.reset(token)  # no delegation_not_consumed: nothing changed


def test_a_cancellation_raised_by_a_log_filter_never_reaches_the_write(
    monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    import asyncio

    class Broken(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            raise asyncio.CancelledError("a broken log filter")

    db, _ = world()
    wj.sandbox(db)  # Force the uncovered-row warning the filter rejects.
    monkeypatch.delitem(CREATIONS, "backlog")
    broken = Broken()
    wj.log.addFilter(broken)
    try:
        created = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    finally:
        wj.log.removeFilter(broken)
    assert (
        created["title"] == "t"
    )  # the write committed (an uncovered row was logged by the filter)
    assert db.query_one("SELECT 1 FROM tickets WHERE id = ?", (created["id"],)) is not None
    assert not wj.enabled()  # the journal switched itself off


def test_an_interpreter_exit_raised_inside_the_journal_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()

    def stop(*_a: object) -> bool:
        raise SystemExit(3)

    monkeypatch.setattr(wj, "_covered", stop)
    with pytest.raises(SystemExit):
        create_ticket(db, None, actor_id="nick", project="demo", title="t")


def test_a_write_that_raises_mid_scope_leaves_the_next_write_unjournalled_as_in_scope() -> None:
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    tid = str(t["id"])
    wj.reset_process_state()
    entry = (wj.Entry("tickets", "update", tid),)
    with pytest.raises(RuntimeError):
        with write_tx(db, None) as tx:
            with wj.authorize(tx, ("ticket.set_fields",), entry):
                tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (tid,))
                raise RuntimeError("the write fails inside its scope")
    assert tx.write_journal_on is False  # the exit cleared it
    with db.write() as conn:  # a bare write on the same connection right after
        conn.execute("UPDATE tickets SET title = 'bare' WHERE id = ?", (tid,))
        assert conn.execute("SELECT count(*) FROM temp.write_journal").fetchone()[0] == 0
    with write_tx(db, None) as tx2:  # and the next write_tx starts clean and is judged as itself
        tx2.execute("UPDATE tickets SET title = 'next' WHERE id = ?", (tid,))
    assert wj.counts() == {("tickets", "update", "uncovered"): 1}


def test_a_statement_checked_in_full_once_is_not_checked_again_but_a_new_one_still_is() -> None:
    wj.reset_process_state()
    ok = "DELETE FROM temp.write_journal"
    wj._temp_only(ok)
    assert ok in wj._accepted
    with pytest.raises(ValueError):
        wj._temp_only("DELETE FROM tickets")  # never accepted, still refused
    assert "DELETE FROM tickets" not in wj._accepted


def test_a_rollback_sqlite_does_itself_ends_the_journal_for_the_next_bare_write() -> None:
    import sqlite3

    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    tid = str(t["id"])
    wj.reset_process_state()
    seen: list[bool] = []
    with pytest.raises(
        sqlite3.IntegrityError
    ):  # the error leaves the block, as a real write's does
        with write_tx(db, None) as tx:
            try:
                tx.execute(
                    "INSERT OR ROLLBACK INTO principals (id, kind, display_name, created_at)"
                    " VALUES ('nick', 'user', 'N', 'x')"
                )
            finally:
                seen.append(tx.write_journal_on)  # SQLite ended the transaction: the flag is off
            raise AssertionError("unreachable")
    assert seen == [False]
    with db.write() as conn:  # a bare write on the same connection right after
        conn.execute("UPDATE tickets SET title = 'bare' WHERE id = ?", (tid,))
        assert conn.execute("SELECT count(*) FROM temp.write_journal").fetchone()[0] == 0
    assert wj.counts() == {}


def test_a_rolled_back_transaction_does_not_reset_the_own_count_of_a_live_connection() -> None:
    from crewhub_loops.db.connection import delegated_in_flight
    from crewhub_loops.domain.delegations import _InFlight

    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    entry = (wj.Entry("tickets", "update", str(t["id"])),)
    with db.write() as conn:  # the journal is not installed: tx 1 installs it, then rolls back
        wj._drop(conn)
        for name in ("write_journal", "write_scope_open"):
            conn.execute(f"DROP TABLE temp.{name}")
    with pytest.raises(RuntimeError):  # tx 1: a scope is opened, the transaction rolls back
        with write_tx(db, None) as tx:
            with wj.authorize(tx, ("ticket.set_fields",), entry):
                tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (t["id"],))
                raise RuntimeError("rolled back")
    token = delegated_in_flight.set(_InFlight("dl_none"))
    try:
        with write_tx(db, None) as tx:  # tx 2: a no-op delegated write: nothing user-made changed
            with wj.authorize(tx, ("ticket.set_fields",), ()):
                pass
    finally:
        delegated_in_flight.reset(token)


def test_a_rollback_in_a_query_with_returning_ends_the_journal_for_the_next_bare_write() -> None:
    import sqlite3

    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    tid = str(t["id"])
    wj.reset_process_state()
    with pytest.raises(sqlite3.IntegrityError):
        with write_tx(db, None) as tx:
            try:
                tx.query(
                    "INSERT OR ROLLBACK INTO principals (id, kind, display_name, created_at)"
                    " VALUES ('nick', 'user', 'N', 'x') RETURNING id"
                )
            finally:
                assert tx.write_journal_on is False
    with db.write() as conn:
        conn.execute("UPDATE tickets SET title = 'bare' WHERE id = ?", (tid,))
        assert conn.execute("SELECT count(*) FROM temp.write_journal").fetchone()[0] == 0
    assert wj.counts() == {}


def test_a_plugin_write_that_sqlite_rolled_back_ends_the_journal_for_the_next_bare_write() -> None:
    import sqlite3

    from crewhub_loops.contracts.plugins import PluginManifest
    from sdk2_context import opened_sdk2_context

    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    tid = str(t["id"])
    with db.write() as w:
        w.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
        w.execute("INSERT INTO p_mine_notes VALUES (1, 'a')")
    manifest = PluginManifest.model_validate(
        {"id": "mine", "version": "1.0.0", "title": "Mine", "sdk": 2}
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    wj.reset_process_state()
    with pytest.raises(sqlite3.OperationalError, match="no transaction"):
        with ctx.write() as own:
            with pytest.raises(sqlite3.IntegrityError):
                own.execute("INSERT OR ROLLBACK INTO p_mine_notes (id, text) VALUES (1, 'dup')")
            assert own._tx.write_journal_on is False  # ended in the block, before its exit
    with db.write() as conn:
        conn.execute("UPDATE tickets SET title = 'bare' WHERE id = ?", (tid,))
        assert conn.execute("SELECT count(*) FROM temp.write_journal").fetchone()[0] == 0
    assert wj.counts() == {}


def test_no_statement_of_a_transaction_bypasses_the_one_road() -> None:
    """A write that reaches the connection of a `Tx` directly would escape the check that ends the
    journal after a rollback SQLite did itself. Allowed: `tx.py` (the road), the journal's own
    statements, and `inventory.py`'s `_Rows` (a reader of its own, not a `Tx`)."""
    import re
    from pathlib import Path

    src = Path(wj.__file__).resolve().parents[1]
    allowed = {"domain/tx.py", "domain/write_journal.py", "domain/inventory.py"}
    direct = re.compile(r"\.conn\.execute(?:many)?\(")
    found = sorted(
        str(path.relative_to(src))
        for path in files_in(src)
        if str(path.relative_to(src)) not in allowed and direct.search(path.read_text())
    )
    assert found == []


def test_strict_mode_names_the_opener_and_the_issuer_of_an_uncovered_write(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE RULE: the key is `opener > issuer`. The issuer is the product function that ran the
    statement; the opener is the product function that opened the transaction, or `test-entry:`
    and the outermost product function a test called. A transaction a TEST opens is judged by its
    product writes; only a row with no product frame (the test's own raw SQL) is anonymous."""
    from crewhub_loops.domain.tickets import create_ticket_in_tx

    db, _ = world()
    wj.sandbox(db)  # Both product paths below deliberately lack their creation mapping.
    monkeypatch.delitem(CREATIONS, "backlog")
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    tid = str(t["id"])
    assert {r[3] for r in wj.sandbox_take()[0]} == {
        "domain/tickets.py::create_ticket > domain/tickets.py::create_ticket_in_tx"
    }  # a product opener names itself
    with write_tx(db, None) as tx:  # opened by this TEST
        create_ticket_in_tx(tx, actor_id="nick", project="demo", title="product write")
    entry = "test-entry:domain/tickets.py::create_ticket_in_tx"
    assert {r[3] for r in wj.sandbox_take()[0]} == {
        f"{entry} > domain/tickets.py::create_ticket_in_tx"
    }
    with write_tx(db, None) as tx:  # the test's own raw SQL: no product frame
        tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (tid,))
    assert wj.sandbox_take() == ([("tickets", "update", tid, "")], [])
    with write_tx(db, None) as tx:  # the same raw write inside its scope
        with wj.authorize(tx, ("ticket.set_fields",), (wj.Entry("tickets", "update", tid),)):
            tx.execute("UPDATE tickets SET title = 'y' WHERE id = ?", (tid,))
    assert wj.sandbox_take() == ([], [])


def test_a_rolled_back_savepoint_does_not_lend_its_group_to_the_next_statement(
    strict_on: None,
) -> None:
    """SQLite reuses the numbers of the journal rows a savepoint rollback removed: the next
    statement must not be filed under the rolled-back statement's group."""
    from crewhub_loops.domain.tickets import create_ticket_in_tx

    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    wj.strict_take()
    with write_tx(db, None) as tx:
        try:
            with tx.savepoint():
                create_ticket_in_tx(tx, actor_id="nick", project="demo", title="rolled back")
                raise ValueError("refused")
        except ValueError:
            pass
        tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (str(t["id"]),))
    assert [(r[0], r[1], r[3]) for r in wj.strict_take()] == [("tickets", "update", "")]


def test_a_write_no_statement_range_covers_is_its_own_group_never_raw_sql(
    strict_on: None,
) -> None:
    """A helper writing through `tx.conn` (or a reused cursor) is attributed to nothing: it is
    judged as `opener > (unattributed)`, so it fails unless baselined."""
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    wj.sandbox(db)  # a group no baseline lists: kept for this test, not for the session judge
    with write_tx(db, None) as tx:
        tx.conn.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (str(t["id"]),))
    assert [r[3] for r in wj.sandbox_take()[0]] == ["test-entry:(unknown) > (unattributed)"]


def test_a_statement_with_no_product_frame_under_a_product_opener_is_judged_not_raw() -> None:
    """A thread or executor drops the product frames: with a product opener the key says so."""
    import threading

    from crewhub_loops.domain import tx as tx_mod

    seen: list[str] = []
    thread = threading.Thread(target=lambda: seen.append(tx_mod._group_site("domain/x.py::open")))
    thread.start()
    thread.join()
    assert seen == ["domain/x.py::open > (no product frame)"]
    assert tx_mod._group_site("") == ""  # a test-opened transaction: a test's own raw SQL


def test_a_write_transaction_run_while_the_journal_is_off_is_recorded(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _ = world()
    wj.sandbox(db)  # the deliberate off record is this test's, not the session judge's
    monkeypatch.setenv(wj.ENV, "off")
    create_ticket(db, None, actor_id="nick", project="demo", title="unwatched")
    assert wj.sandbox_take()[1] == [f"{wj.ENV}=off"]


def test_a_business_method_added_to_tx_names_itself_not_the_plumbing(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the transaction plumbing of tx.py is skipped when the issuer is looked for: a new
    method on `Tx` that issues a statement is the issuer of it (it must not borrow its caller's)."""
    from crewhub_loops.domain import tx as tx_mod

    source = (
        "class Tx:\n    def touch_ticket(self, tid):\n"
        "        return self.execute(\"UPDATE tickets SET title = 'z' WHERE id = ?\", (tid,))\n"
    )
    scope: dict[str, object] = {}
    exec(compile(source, tx_mod.__file__, "exec"), scope)  # a function that lives in tx.py
    monkeypatch.setattr(tx_mod.Tx, "touch_ticket", scope["Tx"].touch_ticket, raising=False)  # type: ignore[attr-defined]
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    wj.sandbox(db)
    with write_tx(db, None) as tx:
        tx.touch_ticket(str(t["id"]))  # type: ignore[attr-defined]
    assert [r[3] for r in wj.sandbox_take()[0]] == [
        "test-entry:domain/tx.py::Tx.touch_ticket > domain/tx.py::Tx.touch_ticket"
    ]


def test_a_journal_that_failed_is_rebuilt_on_the_same_connection_not_trusted_half_dropped(
    strict_on: None,
) -> None:
    """After a failure the triggers are gone; the tables must go with them, or the next install
    would see tables, skip, and leave the connection unwatched."""
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    wj.sandbox(db)
    with write_tx(db, None) as tx:
        wj._fail(tx, "a test breaks it")
    wj.revive()
    with write_tx(db, None) as tx:
        tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (str(t["id"]),))
    rows, off = wj.sandbox_take()
    assert off[0] == "failed (a test breaks it)"
    assert [(r[0], r[1]) for r in rows] == [("tickets", "update")]  # watched again


def test_strict_mode_records_the_issuer_of_a_covered_write_and_a_sandbox_adds_none(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-853 B2a: the product functions that issued a journalled write, covered or not, are kept
    for the whole session; raw, unattributed and sandboxed records name none."""
    monkeypatch.setattr(wj, "_seen_issuers", set())
    db, _ = world()
    t = ready_ticket(db)
    move_ticket(
        db, None, str(t["id"]), actor_id="nick", version=int(t["version"]), status="review",
        after_id=None,
    )  # fmt: skip
    assert wj.counts().get(("tickets", "update", "covered"), 0) > 0  # a scoped (covered) write
    wj.reset_process_state()  # a reset never takes the seen issuers away
    assert set(wj.seen_issuers()) == {
        "domain/tickets.py::create_ticket_in_tx",  # covered
        "domain/board.py::_apply_move",  # covered
        "domain/labels.py::clear_awaiting_deploy",  # covered
    }
    seen = wj.seen_issuers()
    with write_tx(db, None) as tx:  # covered rows with NO product issuer name nothing
        scope = (wj.Entry("tickets", "update", str(t["id"])),)
        with wj.authorize(tx, ("ticket.set_fields",), scope):
            tx.execute("UPDATE tickets SET title = 'raw' WHERE id = ?", (str(t["id"]),))
            tx.conn.execute("UPDATE tickets SET title = 'raw2' WHERE id = ?", (str(t["id"]),))
    assert wj.seen_issuers() == seen  # a raw statement and an unattributed one: no issuer
    monkeypatch.setattr(wj, "_seen_issuers", set())
    other, _ = world()
    wj.sandbox(other)
    create_ticket(other, None, actor_id="nick", project="demo", title="synthetic")
    assert wj.seen_issuers() == []  # a sandbox adds none
    before = list(wj._strict_forced)
    with monkeypatch.context() as mp:  # undone here, not at the end of the test's fixtures
        mp.setattr(wj, "_strict_forced", [])
        create_ticket(db, None, actor_id="nick", project="demo", title="strict is off")
        assert wj.seen_issuers() == []  # strict mode off records nothing
    assert wj._strict_forced == before  # and nothing leaks into the tests that follow


def test_strict_mode_records_the_road_of_a_covered_write_by_a_product_function(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-916: one road per action, table and operation; a test's own raw SQL takes none."""
    monkeypatch.setattr(wj, "_seen_roads", set())
    db, _ = world()
    t = ready_ticket(db)
    seen = wj.seen_roads()
    assert "ticket.create | tickets | insert" in seen and not any("unknown" in r for r in seen)
    with write_tx(db, None) as tx:
        scope = (wj.Entry("tickets", "update", str(t["id"])),)
        with wj.authorize(tx, ("ticket.delete",), scope):
            tx.execute("UPDATE tickets SET title = 'raw' WHERE id = ?", (str(t["id"]),))
    assert wj.seen_roads() == seen
    monkeypatch.setattr(wj, "_seen_roads", set())
    monkeypatch.setattr(wj, "_covered", lambda *_: False)
    other, _ = world()
    monkeypatch.setattr(wj, "_row_log", lambda tx: [])  # planted: not for the session's judge
    create_ticket(other, None, actor_id="nick", project="demo", title="outside its scope")
    assert wj.seen_roads() == []  # a write no scope covers takes no road


def test_an_action_carried_for_another_row_or_table_is_no_road_of_this_one() -> None:
    entries = (
        wj.Entry("tickets", "update", "t", actions=("ticket.edit_text", "ticket.move_work")),
        wj.Entry("tickets", "update", "other", actions=("ticket.close",)),
        wj.Entry("ticket_labels", "insert", None, required_actions=("ticket.create",)),
        wj.Entry("comments", "insert", None),
    )
    carried = ("ticket.edit_text", "ticket.create", "ticket.close")

    def roads(scope: wj.Scope, table: str, op: str, obj: str | None) -> set[str]:
        return wj._roads(scope, wj._covering(scope, table, op, obj, None, "*", None))

    scope = wj.Scope(carried, entries)
    assert roads(scope, "tickets", "update", "t") == {"ticket.edit_text | tickets | update"}
    assert roads(scope, "ticket_labels", "insert", "x") == {
        "ticket.create | ticket_labels | insert"
    }
    assert roads(scope, "comments", "insert", "x") == {f"{a} | comments | insert" for a in carried}
    assert roads(scope, "tickets", "delete", "t") == set()
    own = wj.Scope((), (wj.Entry("users", "update", "u"),), own_state=True)
    assert roads(own, "users", "update", "u") == {"own | users | update"}


def test_the_production_path_checks_strict_mode_once_per_transaction_not_per_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A covered batch of rows costs the same strict check as one row (production pays nothing
    per row for the seen-issuers record)."""
    db, _ = world()
    ids = [
        str(create_ticket(db, None, actor_id="nick", project="demo", title=f"t{i}")["id"])
        for i in range(3)
    ]
    calls: list[int] = []
    real = wj.strict_on
    monkeypatch.setattr(wj, "strict_on", lambda: calls.append(1) or real())
    with write_tx(db, None) as tx:
        entries = tuple(wj.Entry("tickets", "update", i) for i in ids)
        with wj.authorize(tx, ("ticket.set_fields",), entries):
            for i in ids:
                tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (i,))
        calls.clear()
        wj.observe(tx)  # the journal holds three covered rows
    assert len(calls) == 1


def test_strict_mode_off_keeps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wj, "_strict_forced", [])  # the session may have it on (check.sh)
    monkeypatch.setattr(wj, "_strict_log", [])
    db, _ = world()
    t = create_ticket(db, None, actor_id="nick", project="demo", title="t")
    with write_tx(db, None) as tx:
        tx.execute("UPDATE tickets SET title = 'x' WHERE id = ?", (str(t["id"]),))
    assert wj.strict_take() == []


# -- a broken journal never stops a revoke (each on its own database, in the journal's sandbox) ----
def _keys_world():  # noqa: ANN202
    db, _ = world()
    wj.sandbox(db)
    with write_tx(db, None) as tx:
        for agent in ("lead", AGENTS[1]):
            agent_keys._add_key(tx, agent, f"fp-{agent}", f"digest-{agent}", "agent", "nick")
    return db


def _break(db, name: str = "wj_own") -> None:  # noqa: ANN001
    def broken() -> int:
        raise RuntimeError("planted")

    with db.write() as conn:
        conn.create_function(name, 0, broken)


def _revoke(db, agent: str = "lead") -> None:  # noqa: ANN001
    with write_tx(db, None) as tx:
        agent_keys.revoke_keys_in_tx(tx, agent, actor_id="nick")


def _live(db) -> set[str]:  # noqa: ANN001
    return {r[0] for r in db.query("SELECT agent_id FROM agent_keys WHERE revoked_at IS NULL")}


def _triggers_left(db) -> int:  # noqa: ANN001
    return len(db.query("SELECT 1 FROM temp.sqlite_master WHERE name LIKE 'wj_%'"))


def _taking_a_key():  # noqa: ANN202
    db = _keys_world()

    def taken() -> None:
        assert _live(db) == {AGENTS[1]}
        assert len(db.query("SELECT 1 FROM audit_entries WHERE action = 'keys.revoke'")) == 1

    return db, "agent_keys", lambda: _revoke(db), taken


def _taking_a_plugin_decision(app: AppState, decision: PluginDecision):  # noqa: ANN202
    """An approved plugin that the owner opted into, and the road of the settings page."""
    _install(app)
    proposal = mount(app, declared())
    approve(app, proposal)
    opt_in(app, proposal)
    wj.sandbox(app.db)
    actor = OWNER if decision == "withdraw" else ADMIN
    (row,) = plugin_reviews.list_reviews(app, actor, "alpha")
    body = PluginDecisionRequest(
        decision=decision, revision=row.revision, comparison=row.comparison
    )

    def taken() -> None:
        left = plugin_receipts.read(app.db, "pr_1", "demo", "stable")
        assert (left.revision, left.consent) == (3, None)
        assert (left.approval is None) == (decision == "revoke")
        said = "SELECT 1 FROM audit_entries WHERE action = 'plugins.review' AND outcome = ?"
        assert len(app.db.query(said, (decision,))) == 1

    take = lambda: plugin_reviews.decide(app, actor, "alpha", "demo", "stable", body)  # noqa: E731
    return app.db, "plugin_permission_receipts", take, taken


@pytest.mark.parametrize("part", ["wj_own", "wj_active", "write_journal"])
@pytest.mark.parametrize("what", ["a key", "revoke", "withdraw"])
def test_a_broken_journal_never_stops_a_revoke(
    what: PluginDecision,
    part: str,
    strict_on: None,
    caplog: pytest.LogCaptureFixture,
    request: pytest.FixtureRequest,
) -> None:
    if what == "a key":
        db, table, take, taken = _taking_a_key()
    else:
        db, table, take, taken = _taking_a_plugin_decision(request.getfixturevalue("app"), what)
    if part == "write_journal":
        real = wj._run
        with db.write() as conn:  # a trigger whose table is gone
            real(conn, "DROP TABLE IF EXISTS temp.write_journal")
        with pytest.MonkeyPatch.context() as mp:  # `begin` would build it again
            mp.setattr(wj, "install", lambda _conn: True)
            take()
    else:
        _break(db, part)
        take()
    taken()
    loud = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(loud) == 1 and f"at a change of {table}" in loud[0]
    assert loud[0].endswith("(statement, SQLITE_ERROR)")  # the kind of fault, never its text
    assert wj.status()["state"] == "failed" and wj.status()["table"] == table
    assert _triggers_left(db) == 0


def test_a_broken_journal_leaves_a_refusal_of_the_database_as_it_is(strict_on: None) -> None:
    db = _keys_world()
    _break(db)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), write_tx(db, None) as tx:
        tx.execute("DELETE FROM agents WHERE principal_id = 'lead'")  # its key points at it
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), write_tx(db, None) as tx:
        tx.execute("UPDATE agents SET disabled = 7 WHERE principal_id = 'lead'")
    _revoke(db)
    assert _live(db) == {AGENTS[1]}


@pytest.mark.parametrize("how", ["one trigger", "made again"])
def test_a_table_that_is_no_longer_watched_is_noticed_and_named(
    how: str, strict_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    db = _keys_world()
    with db.exclusive("a test: a table loses its triggers") as conn:
        if how == "one trigger":
            conn.execute("DROP TRIGGER temp.wj_ticket_labels_u")
        else:
            made = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ticket_labels'"
            ).fetchone()[0]
            conn.execute("DROP TABLE ticket_labels")
            conn.execute(made)
    _revoke(db)  # the change of another table goes on
    assert _live(db) == {AGENTS[1]} and wj.status()["state"] == "failed"
    assert [r.getMessage() for r in caplog.records if "switched off" in r.getMessage()] == [
        "write journal: switched off for this process (ticket_labels is not watched any more)"
    ]


def test_a_plugins_table_that_does_not_fit_is_named_and_counted(
    strict_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    db = _keys_world()
    with db.exclusive("a test: a plugin of another version") as conn:
        conn.execute("CREATE TABLE p_intake_files (project_id TEXT, file_id TEXT)")
    _revoke(db)
    _revoke(db, AGENTS[1])
    assert (wj.status()["state"], wj.unwatched(), wj.whole()) == ("on", 1, "unwatched")
    assert [r.getMessage() for r in caplog.records if "not watched" in r.getMessage()] == [
        "write journal: table p_intake_files is not watched, it does not have the shape expected"
    ]
    with db.exclusive("a test: the plugin is taken out") as conn:
        conn.execute("DROP TABLE p_intake_files")
    _revoke(db)
    assert wj.unwatched() == 0


def _pragma(db, *names: str) -> list[object]:  # noqa: ANN001
    with db.exclusive("a test: the settings of the temporary tables") as conn:
        return [conn.execute(f"PRAGMA temp.{name}").fetchone()[0] for name in names]


@pytest.mark.parametrize("where", ["a file", "in memory"])
def test_every_connection_that_writes_keeps_the_journal_in_memory_with_a_limit(
    where: str, tmp_path: Path
) -> None:
    """Every write goes through `Database`; no other module of the product installs the journal."""
    db = Database(":memory:" if where == "in memory" else tmp_path / "one.db")
    mode, cache, most = _pragma(db, "journal_mode", "cache_size", "max_page_count")
    db.close()
    assert mode == "memory" and most * 4096 <= 16_384_000
    assert cache > most  # so no page of it is ever put in a file


def _in_use(db) -> int:  # noqa: ANN001
    pages, free = _pragma(db, "page_count", "freelist_count")
    return int(pages) - int(free)  # type: ignore[call-overload]


def test_a_row_is_laid_beside_the_entries_that_can_be_its_own_only() -> None:
    many = tuple(wj.Entry("agent_keys", "update", "lead", f"fp-{n}") for n in range(500))
    every_key = wj.Entry("agent_keys", "update", "lead")
    anyone = wj.Entry("agent_keys", "update", None, "fp-7")
    scope = wj.Scope(("keys.revoke",), (*many, every_key, anyone))

    def about(*row: str | None) -> set[int]:
        return {id(e) for e in scope.about("agent_keys", *row)}  # type: ignore[arg-type]

    assert about("update", "lead", "fp-7") == {id(many[7]), id(every_key), id(anyone)}
    assert about("update", "other", "fp-7") == {id(anyone)}
    assert about("update", "other", "fp-8") == about("delete", "lead", "fp-7") == set()
    assert about("update", None, None) == set()  # a row with no object fits no named one


def _nearly_full(db) -> None:  # noqa: ANN001
    """Room for about a hundred rows more."""
    with write_tx(db, None):
        pass  # the journal is there
    with db.exclusive("a test: little room for the journal") as conn:
        pages = conn.execute("PRAGMA temp.page_count").fetchone()[0]
        conn.execute(f"PRAGMA temp.max_page_count = {pages + 2}")


COUNT = "UPDATE agent_keys SET last_used_at = coalesce(last_used_at, 0) + 1"


def test_a_change_too_large_for_the_journal_goes_on_without_it_and_once(
    strict_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    db = _keys_world()
    with write_tx(db, None) as tx:
        for n in range(400):
            agent_keys._add_key(tx, "lead", f"fp-{n}", f"digest-{n}", "agent", "nick")
    _nearly_full(db)
    with write_tx(db, None) as tx:
        tx.execute(COUNT)  # one statement, 402 rows: it stops halfway and runs again
        for _ in range(3):
            tx.execute(COUNT)
    counts = {int(r[0]) for r in db.query("SELECT last_used_at FROM agent_keys")}
    assert counts == {4}  # nothing is lost, nothing is counted twice
    with write_tx(db, None) as tx:  # right after it: an agent off, and a table nobody watches
        agent_keys.set_disabled_in_tx(tx, "lead", True)
        tx.execute("UPDATE meta SET value = value")
    assert db.query_one("SELECT disabled FROM agents WHERE principal_id = 'lead'")[0] == 1
    loud = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(loud) == 1 and loud[0].endswith("(statement, SQLITE_FULL)")
    assert wj.status()["state"] == "failed" and wj.status()["table"] == "agent_keys"
    assert _triggers_left(db) == 0 and _in_use(db) <= 20


def test_many_rows_in_one_call_are_refused_once_and_then_go(
    strict_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    """`executemany` may have used up its rows, so it never runs again by itself."""
    db = _keys_world()
    _nearly_full(db)
    many = "UPDATE agent_keys SET last_used_at = ? WHERE fingerprint = 'fp-lead'"
    with pytest.raises(sqlite3.OperationalError, match="full"), write_tx(db, None) as tx:
        tx.executemany(many, ((n,) for n in range(600)))
    assert db.query_one("SELECT max(last_used_at) FROM agent_keys")[0] is None
    assert wj.status()["state"] == "failed"
    said = [r.getMessage() for r in caplog.records if "switched off" in r.getMessage()]
    assert len(said) == 1 and said[0].endswith("(a change of many rows, SQLITE_FULL)")
    with write_tx(db, None) as tx:
        tx.executemany(many, ((n,) for n in range(600)))
    assert int(db.query_one("SELECT max(last_used_at) FROM agent_keys")[0]) == 599


def test_a_full_disk_is_not_the_journals_fault(strict_on: None) -> None:
    db = _keys_world()
    with db.exclusive("a test: the database itself is full") as conn:
        conn.execute(f"PRAGMA main.max_page_count = {_main_pages(conn)}")
    with pytest.raises(sqlite3.OperationalError, match="full"), write_tx(db, None) as tx:
        tx.execute("UPDATE agent_keys SET last_used_at = hex(randomblob(60000))")
    assert wj.status()["state"] == "on"


def _main_pages(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA main.page_count").fetchone()[0])


@pytest.mark.parametrize("what", ["off", "lead", "touch"])
def test_a_broken_journal_never_stops_switching_off_a_new_lead_or_a_request(
    what: str, strict_on: None
) -> None:
    db = _keys_world()
    with write_tx(db, None) as tx:  # an admin key, which a trigger of the database revokes
        agent_admin._make_lead(tx, "lead")
        agent_keys._add_key(tx, "lead", "fp-admin", "digest-admin", "admin", "nick")
    _break(db)
    if what == "touch":
        agent_keys.AgentKeys(db).touch(
            agent_keys.AgentIdentity("lead", "lead", "lead", False, "fp-lead")
        )
        found = db.query_one("SELECT last_used_at FROM agent_keys WHERE fingerprint = 'fp-lead'")
    else:
        if what == "off":
            with write_tx(db, None) as tx:
                agent_keys.set_disabled_in_tx(tx, "lead", True)
            found = db.query_one("SELECT disabled FROM agents WHERE principal_id = 'lead'")
        else:
            with write_tx(db, None) as tx:
                agent_admin._make_lead(tx, AGENTS[1])
            found = db.query_one(
                "SELECT is_crewhub_lead FROM agents WHERE principal_id = ?", (AGENTS[1],)
            )
    assert found is not None and found[0]
    admin = db.query_one("SELECT revoked_at FROM agent_keys WHERE fingerprint = 'fp-admin'")
    assert admin is not None and (admin[0] is None) == (what == "touch")
    assert wj.status()["state"] == "failed"


@pytest.mark.parametrize("part", ["wj_own", "wj_active"])
@pytest.mark.parametrize("what", ["sign in", "off", "password"])
def test_a_broken_journal_never_stops_signing_in_or_switching_a_person_off(
    what: str, part: str, strict_on: None
) -> None:
    db = _keys_world()
    people = AuthStore(db)
    ann = people.create_user("ann", "Ann", "member", "old")

    def sign_in(token: str, rehash: str | None = None) -> bool:
        return people.create_session_if_current(
            user_id="ann",
            expected_cred_version=ann.cred_version,
            rehash=rehash,
            token_hash=token,
            expires_at="9999",
            user_agent=None,
        )

    assert sign_in("first")
    _break(db, part)
    if what == "sign in":
        assert sign_in("second", rehash="new")
        assert people.get_session("second") is not None
    elif what == "off":
        people.update_user("ann", disabled=True)
        assert not sign_in("second")
    else:
        people.update_user("ann", password_hash="new")
    row = db.query_one("SELECT disabled, password_hash FROM users WHERE principal_id = 'ann'")
    assert row is not None and tuple(row) == ((1, "old") if what == "off" else (0, "new"))
    assert (people.get_session("first") is not None) == (what == "sign in")
    assert wj.status()["state"] == "failed" and wj.status()["table"] == "users"


def test_a_request_goes_on_when_the_last_use_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def full(*_args: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(agent_keys, "_touch_key", full)
    db, _ = world()
    who = agent_keys.AgentIdentity("lead", "lead", "lead", False, "fp")
    agent_keys.AgentKeys(db).touch(who)  # no error


def test_what_a_rollback_brings_back_does_not_stop_the_next_revoke(strict_on: None) -> None:
    db, other = _keys_world(), _keys_world()
    _break(db, "wj_active")
    _break(other, "wj_active")
    with write_tx(db, None) as tx:
        with pytest.raises(RuntimeError), tx.savepoint():
            tx.execute("UPDATE agent_keys SET last_used_at = 't'")
            raise RuntimeError("the unit is taken back, and the triggers are there again")
        assert not tx.write_journal_on and wj._triggers(tx.conn)
        agent_keys.revoke_keys_in_tx(tx, "lead", actor_id="nick")  # in the same transaction
    assert _live(db) == {AGENTS[1]}
    with other.write() as conn:  # another connection still has them
        assert wj._triggers(conn)
    _revoke(other)
    assert _live(other) == {AGENTS[1]} and _triggers_left(other) == 0


def test_a_whole_transaction_taken_back_leaves_the_next_revoke_working(strict_on: None) -> None:
    db = _keys_world()
    _break(db, "wj_active")
    with pytest.raises(RuntimeError), write_tx(db, None) as tx:
        tx.execute("UPDATE agent_keys SET last_used_at = 't'")
        raise RuntimeError("taken back")
    assert _triggers_left(db)
    with write_tx(db, None):  # the next write cleans up, so a bare write works too
        pass
    with db.write() as conn:
        conn.execute("UPDATE agent_keys SET last_used_at = 't'")
    _revoke(db)
    assert _live(db) == {AGENTS[1]} and _triggers_left(db) == 0


def _raises(code: int):  # noqa: ANN202
    error = sqlite3.OperationalError("planted")
    error.sqlite_errorcode = code
    return error


def test_only_a_write_with_a_lasting_error_is_tried_again() -> None:
    db = _keys_world()
    write = "UPDATE agent_keys SET last_used_at = 't'"
    lasting = _raises(sqlite3.SQLITE_ERROR)
    with write_tx(db, None) as tx:
        for code in (sqlite3.SQLITE_ERROR, sqlite3.SQLITE_FULL):
            assert wj.may_be_the_cause(tx, write, _raises(code)), code
        for sql in (
            "SELECT 1 FROM agent_keys", "SAVEPOINT a", "ROLLBACK TO a", "RELEASE a",
            "INSERT OR FAIL INTO agent_keys (fingerprint) VALUES ('x')",
        ):  # fmt: skip
            assert not wj.may_be_the_cause(tx, sql, lasting), sql
        for code in (
            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_LOCKED,
            sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_IOERR,
        ):  # fmt: skip
            assert not wj.may_be_the_cause(tx, write, _raises(code)), code
        with pytest.raises(sqlite3.IntegrityError) as real:
            agent_keys._add_key(tx, "lead", "fp-lead", "again", "agent", "nick")
        assert not wj.may_be_the_cause(tx, write, real.value)


def test_a_real_error_stays_itself_keeps_the_journal_and_an_open_read() -> None:
    db = _keys_world()
    with write_tx(db, None) as tx:
        before = sorted(wj._triggers(tx.conn))
        reading = tx.execute("SELECT principal_id FROM agents ORDER BY 1")
        first = reading.fetchone()
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed: agent_keys"):
            agent_keys._add_key(tx, "lead", "fp-lead", "again", "agent", "nick")
        assert first is not None and len(reading.fetchall()) == len(AGENTS) - 1
        with pytest.raises(sqlite3.OperationalError, match="no such column: missing"):
            tx.execute("UPDATE agent_keys SET scope = missing")  # tried again, and still wrong
        assert tx.write_journal_on and sorted(wj._triggers(tx.conn)) == before
        agent_keys.revoke_keys_in_tx(tx, "lead", actor_id="nick")
    assert wj.status()["state"] == "on"
    assert wj.counts()[("agent_keys", "update", "covered")] == 1  # it still watches


def test_a_revoke_works_while_a_read_is_open(strict_on: None) -> None:
    db = _keys_world()
    _break(db)
    with write_tx(db, None) as tx:
        reading = tx.execute("SELECT principal_id FROM agents")
        reading.fetchone()
        agent_keys.revoke_keys_in_tx(tx, "lead", actor_id="nick")
        assert len(reading.fetchall()) == len(AGENTS) - 1
    assert _live(db) == {AGENTS[1]}


def test_an_error_of_a_plugin_never_switches_the_journal_off() -> None:
    from crewhub_loops.contracts.plugins import PluginManifest
    from crewhub_loops.plugins.errors import PluginError
    from sdk2_context import opened_sdk2_context

    db = _keys_world()
    with db.write() as conn:
        conn.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
        conn.execute("INSERT INTO p_mine_notes VALUES (1, 'a')")
    manifest = PluginManifest.model_validate(
        {"id": "mine", "version": "1.0.0", "title": "Mine", "sdk": 2}
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    with ctx.write() as own:
        for sql, error, text in (
            ("INSERT INTO p_mine_notes (id) VALUES (1)", sqlite3.IntegrityError, "UNIQUE"),
            ("UPDATE p_mine_notes SET missing = 1", sqlite3.OperationalError, "no such column"),
            ("UPDATE agent_keys SET scope = 'admin'", PluginError, "p_mine_"),
            (
                "UPDATE p_mine_notes SET text = (SELECT wj_own() FROM write_journal_x)",
                sqlite3.OperationalError,
                "no such table: write_journal_x",
            ),
        ):
            with pytest.raises(error, match=text):
                own.execute(sql)
        assert own._tx.write_journal_on
    assert wj.status() == {"state": "on", "since": None, "table": None, "shape": False}
    assert _triggers_left(db) and _live(db) == {"lead", AGENTS[1]}


def test_an_admin_sees_the_state_of_the_journal_and_health_stays_green(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from crewhub_loops.api.routers import health
    from crewhub_loops.auth.deps import Principal

    monkeypatch.setattr(health, "_db_ok", lambda _state: True)
    monkeypatch.setattr(health, "_socket_ok", lambda _path: True)
    monkeypatch.setattr(health, "_connects", lambda *_args: True)
    for block in ("_watchdog_health", "_lane_watch"):
        monkeypatch.setattr(health, block, lambda *_args: None)
    monkeypatch.setattr(health, "_lane_wakes", lambda *_args: None)
    monkeypatch.setattr(health.project_access, "access_state", lambda _db: "active")  # no days
    settings = SimpleNamespace(
        uploads_dir=Path("/"), socket_path=Path("/x"), port=1, release_id="", install_id=""
    )
    state = SimpleNamespace(settings=settings, services={}, db=None)

    def seen(who: Principal | None) -> dict[str, object]:
        request = SimpleNamespace(state=SimpleNamespace(principal=who))
        return health.health(request, state)  # type: ignore[arg-type]

    admin = Principal("nick", "user", "N", "session", role="admin")
    quiet = {"since": None, "table": None, "shape": False, "unwatched": 0}
    quiet |= {"unknown": [], "days": None}
    assert seen(admin)["writeJournal"] == {**quiet, "state": "on"}
    monkeypatch.setenv(wj.ENV, "off")
    assert seen(admin)["writeJournal"] == {**quiet, "state": "off"}
    monkeypatch.setattr(wj, "_dead", [wj.Failure("2026-12-23T10:00:00.000Z", "agent_keys")])
    body = seen(admin)
    assert body["ok"] is True
    assert body["writeJournal"] == {
        **quiet, "state": "failed", "since": "2026-12-23T10:00:00.000Z", "table": "agent_keys",
    }  # fmt: skip
    for other in (
        None,
        Principal("eli", "user", "E", "session", role="member"),
        Principal("lead", "agent", "L", "key", agent_role="lead", operator=True),
    ):
        assert "writeJournal" not in seen(other)


@pytest.fixture(scope="class")
def on_before_the_test() -> bool:
    """A fixture of a class, a module or the session runs before the next test's own fixtures."""
    return wj.enabled()


ODD_COUNT = ("odd_table", "update", "uncovered")


@pytest.fixture(scope="class")
def left_before_the_test() -> list[bool]:
    """Before this file's own cleaning, as a test of another file would find it."""
    return ["odd.word" in wj.unknown_words(), ODD_COUNT in wj.counts()]


class TestTheNextFileIsWatched:
    def test_one_leaves_it_off(self) -> None:
        wj._off("a trial", None)
        assert not wj.enabled()

    def test_what_opens_for_the_next_is_watched(self, on_before_the_test: bool) -> None:
        assert on_before_the_test

    def test_one_leaves_a_count_and_a_word_nobody_knows(self) -> None:
        wj._note_word("odd.word")
        wj._counts[ODD_COUNT] += 1
        assert wj.unknown_words() == ["odd.word"]
        assert wj.counts()[ODD_COUNT] == 1

    def test_the_next_finds_neither(self, left_before_the_test: list[bool]) -> None:
        assert left_before_the_test == [False, False]
