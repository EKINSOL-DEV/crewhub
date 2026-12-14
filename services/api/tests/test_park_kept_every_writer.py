"""CL-616: every writer that hands over a parked ticket leaves the hold-kept note (`park_kept` history row,
`parked_kept_at`, `parked_kept_for`), as the manual reassignment does. In memory, the real domain functions.

THREAT MODEL: an honest gap between writers. THE INVARIANT: a parked ticket that changes hands to someone other than
its parker always carries the "hold kept" note, whoever the writer is; nothing else about any write changes (the SQL
trace of the unparked roads is identical to main: the PR body)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import features, releases
from crewhub_loops.domain.automation_run import _apply_send_to
from crewhub_loops.domain.comments import create_comment
from crewhub_loops.domain.membership_handoff import reassign_open_tickets
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.release_actions import patch_release
from crewhub_loops.domain.tickets import create_ticket, update_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import to_iso

AGENTS = ("lead", "lead2", "a1", "a2")


def world() -> tuple[Database, str]:
    db = Database(":memory:")
    migrate(db.conn)
    now = to_iso(datetime(2026, 1, 1, tzinfo=UTC))
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('nick', 'user', 'N', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('nick', 'admin', ?)", (now,)
        )
        for agent in AGENTS:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (agent, agent, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (agent,),
            )
    create_project(db, slug="demo", key="DM", name="Demo", lead_id="lead")
    with db.write() as conn:
        project = conn.execute("SELECT id FROM projects WHERE slug = 'demo'").fetchone()[0]
        for agent in AGENTS[1:]:
            conn.execute(
                "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at) VALUES (?, ?, 'nick', ?)",
                (agent, project, now),
            )
    return db, str(project)


def park(db: Database, ticket_id: str, *, by: str, assignee: str | None) -> None:
    """A park in force, written as `park.park` leaves it (In progress, the four parked_* columns)."""
    clock = datetime.now(UTC)
    with db.write() as conn:
        conn.execute(
            "UPDATE tickets SET status = 'in_progress', assignee_id = ?, parked_until = ?, parked_reason = 'waiting on the lab',"
            " parked_by = ?, parked_at = ? WHERE id = ?",
            (assignee, to_iso(clock + timedelta(days=2)), by, to_iso(clock), ticket_id),
        )


def parked_ticket(db: Database, *, by: str = "nick", assignee: str | None = "a1") -> str:
    ticket_id = str(create_ticket(db, None, actor_id="nick", project="demo", title="parked")["id"])
    park(db, ticket_id, by=by, assignee=assignee)
    return ticket_id


def history(db: Database, ticket_id: str, field: str) -> list[tuple[str, object, object]]:
    return [
        (actor, None if old is None else json.loads(old), None if new is None else json.loads(new))
        for actor, old, new in db.conn.execute(
            "SELECT actor_id, old, new FROM ticket_history WHERE ticket_id = ? AND field = ? ORDER BY id",
            (ticket_id, field),
        )
    ]


def columns(db: Database, ticket_id: str) -> dict[str, object]:
    row = db.conn.execute(
        "SELECT assignee_id, parked_until, parked_by, parked_kept_at, parked_kept_for FROM tickets WHERE id = ?",
        (ticket_id,),
    ).fetchone()
    return dict(zip(("assignee", "until", "by", "kept_at", "kept_for"), row, strict=True))


def by_hand_off(db: Database, project: str) -> tuple[str, str, str]:
    ticket = parked_ticket(db)
    with write_tx(db, None) as tx:
        reassign_open_tickets(
            tx, "nick", project, "a1"
        )  # a1 leaves the project: its tickets go to the lead
    return ticket, "nick", "lead"


def by_send_to(db: Database, project: str) -> tuple[str, str, str]:
    ticket = parked_ticket(db)
    with write_tx(db, None) as tx:
        row = tx.query_one("SELECT * FROM projects WHERE id = ?", (project,))
        _apply_send_to(tx, SimpleNamespace(id="au_test", name="hand over"), "a2", ticket, row)  # type: ignore[arg-type]
    return ticket, "system", "a2"


def draft_release(db: Database) -> tuple[Any, str]:
    """A draft release of one Done ticket: the release row and its carrier ticket (assigned to the lead)."""
    features.set_feature(db, None, "demo", "releases", True, revision=0, actor_id="nick")
    done = str(
        create_ticket(db, None, actor_id="nick", project="demo", title="shipped", status="done")[
            "id"
        ]
    )
    version = db.conn.execute("SELECT version FROM tickets WHERE id = ?", (done,)).fetchone()[0]
    made = releases.create_release(
        db,
        None,
        "demo",
        actor_id="nick",
        snapshot=[(done, int(version))],
        public_url="https://example.invalid",
    )
    return made, str(made["ticket_id"])


def set_release_lead(db: Database, made: Any, lead: str) -> None:
    patch_release(
        db,
        None,
        str(made["id"]),
        actor_id="nick",
        is_admin=True,
        revision=int(made["revision"]),
        lead_id=lead,
    )


def by_release_lead(db: Database, project: str) -> tuple[str, str, str]:
    made, carrier = draft_release(db)
    park(db, carrier, by="nick", assignee="lead")
    set_release_lead(db, made, "lead2")
    return carrier, "nick", "lead2"


def by_lead_comment(db: Database, project: str) -> tuple[str, str, str]:
    ticket = parked_ticket(db, assignee=None)  # nobody's: the project's lead takes it by commenting
    doc = {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": "on it"}]}],
    }
    create_comment(
        db,
        None,
        ticket,
        actor_id="lead",
        body={"v": 1, "profile": "ticket", "doc": doc},
        body_text="on it",
    )
    return ticket, "lead", "lead"


@pytest.mark.parametrize(
    "writer",
    [by_hand_off, by_send_to, by_release_lead, by_lead_comment],
    ids=[
        "membership hand-off",
        "automation send-to",
        "release lead change",
        "lead takes it by a comment",
    ],
)
def test_each_writer_leaves_the_kept_note_on_a_parked_ticket(
    writer: Callable[[Database, str], tuple[str, str, str]],
) -> None:
    db, project = world()
    ticket, actor, new = writer(db, project)
    old = history(db, ticket, "assignee")[-1][1]
    assert history(db, ticket, "park_kept") == [
        (actor, old, new)
    ]  # the same actor as the assignee row beside it
    after = columns(db, ticket)
    assert (
        after["assignee"] == new and after["by"] == "nick" and after["until"] is not None
    )  # the park stands
    assert after["kept_for"] == new and after["kept_at"] is not None


def test_handed_to_its_parker_the_park_is_cleared_and_no_kept_note() -> None:
    db, project = world()
    ticket = parked_ticket(db, by="lead")  # the lead parked it on a1
    with write_tx(db, None) as tx:
        reassign_open_tickets(tx, "nick", project, "a1")  # a1 leaves: the ticket goes to the lead
    assert history(db, ticket, "park_kept") == []
    assert [new for _actor, _old, new in history(db, ticket, "parked")] == [
        None
    ]  # the trigger's row
    assert columns(db, ticket) == {
        "assignee": "lead",
        "until": None,
        "by": None,
        "kept_at": None,
        "kept_for": None,
    }


def test_a_hold_kept_by_hand_then_handed_on_names_the_latest_assignee() -> None:
    db, project = world()
    ticket = parked_ticket(db)
    version = db.conn.execute("SELECT version FROM tickets WHERE id = ?", (ticket,)).fetchone()[0]
    update_ticket(
        db, None, ticket, actor_id="nick", version=int(version), changes={"assignee_id": "a2"}
    )
    assert columns(db, ticket)["kept_for"] == "a2"  # the manual road, unchanged
    with write_tx(db, None) as tx:
        reassign_open_tickets(tx, "nick", project, "a2")  # then a2 leaves the project
    assert columns(db, ticket)["kept_for"] == "lead"  # on main it still named a2
    assert [new for _actor, _old, new in history(db, ticket, "park_kept")] == ["a2", "lead"]


def test_the_same_assignee_again_is_no_change_of_hands() -> None:
    """Round 1 of the review: the release's requested lead is set to the agent that already holds
    the parked carrier (assigned by hand): main's write and `assignee` row, no kept note, no
    refresh of the kept columns."""
    db, _project = world()
    made, carrier = draft_release(db)  # the release's requested lead is the project's lead
    park(db, carrier, by="nick", assignee="lead2")  # the carrier was given to lead2 by hand
    version = db.conn.execute("SELECT version FROM tickets WHERE id = ?", (carrier,)).fetchone()[0]
    set_release_lead(db, made, "lead2")
    assert history(db, carrier, "assignee")[-1] == ("nick", "lead2", "lead2")  # as main writes it
    assert history(db, carrier, "park_kept") == []
    assert columns(db, carrier) == {
        "assignee": "lead2",
        "until": columns(db, carrier)["until"],
        "by": "nick",
        "kept_at": None,
        "kept_for": None,
    }
    assert columns(db, carrier)["until"] is not None  # the park stands
    bumped = db.conn.execute("SELECT version FROM tickets WHERE id = ?", (carrier,)).fetchone()[0]
    assert bumped == version + 1  # the write itself stays (one bump), as on main
