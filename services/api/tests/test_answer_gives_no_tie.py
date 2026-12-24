"""CL-853: an answer in Review that hands the wait on, over the real road, and what the ties make
of that wait: the lead got it from crewhub and nobody asked it, an agent that asked did ask."""

from typing import Any

import pytest

from crewhub_loops.auth import write_boundary
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import ties
from crewhub_loops.domain.comments import create_comment
from crewhub_loops.domain.projects import update_project
from crewhub_loops.domain.tickets import update_ticket
from test_status_rules import _in_force, _make
from test_status_rules_open import (  # noqa: F401 - the fixture
    CONTRIBUTOR,
    QUESTION,
    _answered,
    _give,
    db,
    save,
)

REPLACED = (
    "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
    " SELECT 'leader', id, 'ada', '2020' FROM projects WHERE lead_id = 'leader';"
    "UPDATE projects SET lead_id = 'mate' WHERE lead_id = 'leader'"
)
# The world of these tests has 't' as its time, which comes after every real one. Here everybody and
# their roles are from long ago, and crewhub kept the changes since.
LONG_AGO = (
    "DROP TRIGGER trg_project_access_revisions_upd;"
    "UPDATE project_access_revisions SET saved_at = '2020';"
    "UPDATE principals SET created_at = '2020';"
    "UPDATE agent_projects SET added_at = '2020';"
    "INSERT INTO audit_entries (ts, actor_id, action) VALUES ('2020', 'ada', 'users.update')"
)


def _tie(database: Any, who: str) -> tuple[str, Any]:
    [ticket] = database.query("SELECT * FROM tickets WHERE waiting_on_id = ?", (who,))
    on = ("ticket", str(ticket["id"]))
    return (
        write_boundary.given_by(database, who, ticket, "waiting_on"),
        ties.held(database, who, "comment.create", on),
    )


@pytest.mark.parametrize("since", ["", REPLACED], ids=["still the lead", "replaced"])
def test_the_wait_that_the_lead_gets_by_itself_is_no_tie(db: Database, since: str) -> None:  # noqa: F811
    _said, stands = _answered(db, ask=False, then=LONG_AGO)
    assert stands[1] == "leader"
    with db.write() as conn:
        for statement in filter(None, since.split(";")):
            conn.execute(statement)
    assert _tie(db, "leader") == ("automation", None)


def test_the_wait_that_goes_back_to_who_asked_is_one(db: Database) -> None:  # noqa: F811
    _said, stands = _answered(db, ask=True, then=LONG_AGO)
    assert stands[1] == "mate"
    assert _tie(db, "mate") == ("another", "waiting_on")


@pytest.mark.parametrize(
    ("asker", "replaced", "goes_to"),
    [("leader", True, "mate"), ("leader", False, "leader"), ("far", False, "far")],
    ids=["a lead that was replaced", "the lead", "somebody from outside that a person assigned"],
)
def test_an_assignee_that_asked_gets_the_wait_only_while_its_ticket_still_counts(
    db: Database,  # noqa: F811
    asker: str,
    replaced: bool,
    goes_to: str,
) -> None:
    """A lead that is replaced keeps its tickets, and no tie with them: an answer to what it asked
    before gives it none back."""
    save(db, roles={"contributor": sorted(CONTRIBUTOR.actions - {"ticket.move_work"})})
    _give(db, "sam", "contributor")
    ticket = _make(db, "ada", "review", assignee_id=asker)
    with db.write() as conn:
        for statement in LONG_AGO.split(";"):
            conn.execute(statement)
    key, version = str(ticket["id"]), ticket["version"]
    waits = {"waiting_on_id": "sam"}
    update_ticket(db, None, key, actor_id="sam", version=version, changes=waits)
    create_comment(db, None, key, actor_id=asker, body={}, body_text=QUESTION)
    if replaced:
        update_project(db, None, "alpha", actor_id="ada", lead_id="mate")
    _in_force(db)
    create_comment(db, None, key, actor_id="sam", body={}, body_text="Yes")
    [now] = db.query("SELECT waiting_on_id FROM tickets WHERE id = ?", (key,))
    assert now["waiting_on_id"] == goes_to
    assert (ties.held(db, asker, "comment.create", ("ticket", key)) is None) == replaced
