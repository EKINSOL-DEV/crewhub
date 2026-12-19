"""CL-853 S4 (§2.7): the write journal is a per-connection TEMP object, can be switched off, only
observes (counts and logs table + operation + rows, once per table), and a move or a label edit that
opens its scope is covered. In memory, the real domain functions."""

import logging
from pathlib import Path

import pytest

from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.tickets import create_ticket, update_ticket
from crewhub_loops.domain.tx import write_tx
from test_park_kept_every_writer import world

READY = "lb_awaiting_deploy"


@pytest.fixture(autouse=True)
def _fresh_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wj.ENV, raising=False)
    wj.reset_process_state()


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


def test_a_write_outside_a_scope_is_logged_once_per_table_with_no_row_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, _ = world()
    wj.reset_process_state()
    with caplog.at_level(logging.WARNING, logger=wj.log.name):
        create_ticket(db, None, actor_id="nick", project="demo", title="secret title")
        create_ticket(db, None, actor_id="nick", project="demo", title="secret title 2")
    lines = [r.getMessage() for r in caplog.records]
    assert lines == ["write journal: table tickets, insert: 1 row(s) outside an authorized scope"]
    assert wj.counts()[("tickets", "insert", "uncovered")] == 2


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
