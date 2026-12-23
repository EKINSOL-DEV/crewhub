"""CL-856: what a requester reads of their accepted ticket, whole, as it is sent. It shows the
priority, the labels, the assignee and the milestone. It leaves out the links, the subtasks and the
history: a new field in the answer is red here until somebody decides about it."""

import json
from typing import Any

import pytest

from crewhub_loops.domain import board
from crewhub_loops.domain.tx import write_tx
from test_intake_kept_check import LOOSE, Desk
from test_intake_kept_check import desk as desk
from test_intake_service import ADMIN, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app

NO = "Wreden"
HIDDEN = "Wverborgen"  # in everything that stays out


@pytest.fixture
def ticket(desk: Desk) -> str:
    """The key of an accepted ticket on which everything is filled in."""
    desk.publish(LOOSE)
    desk.submit()
    named = {"scope": desk.item()["scope"], "classes": ["copy"], "reason": HIDDEN}
    desk.ok(TRIAGER, "POST", "/clarifications", named)
    note = {"scope": desk.item()["scope"], "body": HIDDEN, "attachmentIds": []}
    desk.ok(TRIAGER, "POST", "/notes", note)
    target = {"scope": desk.item()["scope"], "destination": "planned"}
    key = str(desk.ok(TRIAGER, "POST", "/acceptances", target))
    with desk.app.db.write() as conn:
        for table, columns, row in (
            ("labels", "id,project_id,name,color,created_at", "'lb','pr_1','Print','mist','t'"),
            ("milestones", "id,project_id,number,title,created_by,created_at,updated_at,position",
             "'ms','pr_1',1,'Spring','jo','t','t',1"),
        ):  # fmt: skip
            conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({row})")
        conn.execute("UPDATE tickets SET priority='high', assignee_id='jo', milestone_id='ms'")
        conn.execute("INSERT INTO ticket_labels SELECT id, 'lb' FROM tickets")
        conn.execute(
            "INSERT INTO links (id,ticket_id,type,ref,url,title,status,added_by,created_at)"
            " SELECT 'ln',id,'web',?1,'https://example.com/' || ?1,?1,?1,'jo','t' FROM tickets",
            (HIDDEN,),
        )
        conn.execute(
            "INSERT INTO ticket_history (ticket_id,actor_id,field,old,new,ts)"
            " SELECT id,'jo','title',?1,?1,'t' FROM tickets",
            (json.dumps(HIDDEN),),
        )
        conn.execute(
            "INSERT INTO tickets (id,key,project_id,number,title,body_text,kind,status,parent_id,sub_number,"
            "created_by,created_at,updated_at,status_changed_at)"
            " SELECT 'sub','AL-99','pr_1',99,?1,?1,'task','planned',id,1,'jo','t','t','t'"
            " FROM tickets",
            (HIDDEN,),
        )
    return key


def _own(desk: Desk) -> Any:
    [request] = desk.ok(REQUESTER, "GET", "/requests")["requests"]
    assert HIDDEN not in json.dumps(request)
    return request


def test_the_requester_reads_this_of_the_ticket_and_nothing_else(desk: Desk, ticket: str) -> None:
    assert _own(desk)["ticket"] == {
        "key": ticket,
        "title": "Heading",
        "status": "planned",
        "priority": "high",
        "labels": ["Print"],
        "assignee": "Jo",
        "milestone": "Spring",
        "body": "Text",
        "discussion": [],
        "followups": [],
    }


def move(desk: Desk, key: str, status: str, resolution: str | None = None) -> None:
    with write_tx(desk.app.db) as tx:
        [row] = tx.query("SELECT version FROM tickets WHERE key = ?", (key,))
        board.move_ticket_in_tx(
            tx,
            key,
            actor_id="jo",
            version=row["version"],
            status=status,
            after_id=None,
            resolution=resolution,
            reason=NO if resolution else None,
        )


def test_a_rejected_ticket_says_so_until_it_is_reopened(desk: Desk, ticket: str) -> None:
    with desk.app.db.write() as conn:
        conn.execute("DELETE FROM tickets WHERE id = 'sub'")
    assert _own(desk)["resolution"] is None
    move(desk, ticket, "done", "rejected")
    own = _own(desk)
    assert own["resolution"] == "rejected"
    assert NO not in json.dumps(own)
    move(desk, ticket, "planned")
    assert _own(desk)["resolution"] is None
    move(desk, ticket, "done")
    assert _own(desk)["resolution"] is None


def test_outcome_only_says_that_it_was_rejected_and_nothing_else(desk: Desk, ticket: str) -> None:
    with desk.app.db.write() as conn:
        conn.execute("DELETE FROM tickets WHERE id = 'sub'")
        conn.execute("DELETE FROM events WHERE type = 'intake.notice'")
    desk.ok(ADMIN, "PUT", "/visibility", {"revision": 0, "visibility": "outcome"})
    before = _own(desk)
    move(desk, ticket, "done", "rejected")
    own = _own(desk)
    assert own == before | {"resolution": "rejected"}
    assert own["ticket"] is None
    move(desk, ticket, "planned")
    assert _own(desk) == before
    rows = desk.app.db.query("SELECT payload FROM events WHERE type = 'intake.notice' ORDER BY seq")
    said = [json.loads(r["payload"]) for r in rows]
    assert said == [
        {"recipientId": REQUESTER.id, "what": what, "key": ticket}
        for what in ("ticket_rejected", "ticket_reopened")
    ]
