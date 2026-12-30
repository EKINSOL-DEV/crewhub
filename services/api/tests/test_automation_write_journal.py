"""CL-853: a rule acts as system on the event's ticket, one effect at a time."""

from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automation_run, automations
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_park_kept_every_writer import park

RULE = automations.RuleView("au_1", "Triage", 0, {"type": "created"}, {}, (), False)


def update(action: str, tid: str, *groups: str) -> wj.Scope:
    entry = wj.Entry("tickets", "update", tid, columns=frozenset(groups), actions=(action,))
    return wj.Scope((action,), (entry,))


def written(tx: Tx) -> list[wj.Scope]:
    return [
        tx.write_scopes[row["scope_id"]]
        for row in tx.query("SELECT scope_id FROM temp.write_journal ORDER BY seq")
    ]


def test_system_uses_the_project_label_then_asks_without_borrowing_the_outer_action(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = project_db
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="Triage")
    tid = ticket["id"]
    project = db.query_one("SELECT * FROM projects WHERE id = ?", (ticket["project_id"],))
    assert project
    with db.write() as conn:
        conn.executemany(
            "INSERT INTO labels (id, project_id, name, color, created_at)"
            " VALUES (?, ?, 'triage', 'mist', ?)",
            [
                ("global", None, ticket["created_at"]),
                ("local", project["id"], ticket["created_at"]),
            ],
        )

    emit = Tx.emit

    def at_event(tx: Tx, event: str, **kwargs: Any) -> int:
        assert kwargs["actor_id"] == "system" and kwargs["ticket_id"] == tid
        # Only the enclosing action is left when events are published.
        assert [r[0] for r in tx.query("SELECT scope_id FROM temp.write_scope_open")] == [1]
        return emit(tx, event, **kwargs)

    monkeypatch.setattr(Tx, "emit", at_event)
    with write_tx(db) as tx, wj.authorize(tx, ("ticket.set_fields",), ()):
        label = {"type": "add_label", "label": "triage"}
        agent = {"type": "ask", "agent": "@lead", "instruction": "Check the plan"}
        person = {"type": "ask_person", "person": "@creator", "question": "Can we start?"}
        for action in (label, agent, person):
            assert automation_run._apply(tx, RULE, action, tid, project)["ok"]
        for action in (label, person):
            assert automation_run._apply(tx, RULE, action, tid, project)["skipped"]
        # The outer action, two label writes, one agent wait and two person wait writes.
        assert len(tx.write_scopes) == 6
        entry = wj.Entry("ticket_labels", "insert", tid, key="local", actions=("add_label",))
        assert written(tx) == [
            wj.Scope(("add_label",), (entry,)),
            update("add_label", tid, "bookkeeping"),
            update("ask", tid, "wait", "bookkeeping"),
            update("ask_person", tid, "wait", "bookkeeping"),
            update("ask_person", tid, "wait"),
        ]
    after = get_ticket(db, tid)
    assert (after["waiting_on_id"], after["waiting_asker_id"]) == ("ada", "system")
    assert after["version"] == ticket["version"] + 3


@pytest.mark.parametrize("parker", [None, "ada", "leader"])
def test_send_only_includes_park_when_it_keeps_or_clears_one(
    project_db: Database, parker: str | None
) -> None:
    db = project_db
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="Hand over")
    tid = ticket["id"]
    if parker:
        park(db, tid, by=parker, assignee=None)
    with write_tx(db) as tx:
        project = tx.query_one("SELECT * FROM projects WHERE id = ?", (ticket["project_id"],))
        assert project
        assert automation_run._apply_send_to(tx, RULE, "@lead", tid, project)["ok"]
        assert automation_run._apply_send_to(tx, RULE, "@lead", tid, project)["skipped"]
        assert len(tx.write_scopes) == 1
        groups = ["assign", "bookkeeping"] + (["park"] if parker else [])
        # Returning to the parker also clears the park by trigger, on the same ticket.
        assert written(tx) == [update("send_to", tid, *groups)] * (2 if parker == "leader" else 1)
    after = get_ticket(db, tid)
    assert after["assignee_id"] == "leader"
    assert after["parked_by"] == ("ada" if parker == "ada" else None)
    assert after["parked_kept_for"] == ("leader" if parker == "ada" else None)
