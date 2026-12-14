"""CL-617: an automation's send-to that gives a subtask a new assignee tells the parent, as the manual
reassignment does (`subtasks.note_change`: the parent's `subtask` history row and its `ticket.updated`). In memory,
the real domain functions."""

import json
from types import SimpleNamespace
from typing import Any

from crewhub_loops.domain.automation_run import _apply_send_to
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from test_park_kept_every_writer import history, world


def test_an_automation_send_to_on_a_subtask_leaves_the_parent_history_line() -> None:
    db, project = world()
    parent = create_ticket(db, None, actor_id="nick", project="demo", title="parent")
    sub = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="sub",
        assignee_id="a1",
        parent=str(parent["key"]),
    )
    with write_tx(db, None) as tx:
        row = tx.query_one("SELECT * FROM projects WHERE id = ?", (project,))
        rule: Any = SimpleNamespace(id="au_test", name="hand over")  # the two fields send-to reads
        _apply_send_to(tx, rule, "a2", str(sub["id"]), row)
    key = str(sub["key"])
    assert history(db, str(parent["id"]), "subtask")[-1] == (
        "system",
        {"key": key, "assignee": "a1"},
        {"key": key, "assignee": "a2"},
    )
    payload = json.loads(
        db.conn.execute(
            "SELECT payload FROM events WHERE ticket_id = ? AND type = 'ticket.updated' ORDER BY seq DESC LIMIT 1",
            (str(parent["id"]),),
        ).fetchone()[0]
    )
    assert payload["changed"] == ["subtasks"] and payload["change"] == "assigned"
    assert payload["automation"] == {
        "id": "au_test",
        "name": "hand over",
    }  # flagged: it triggers nothing (no loop)
