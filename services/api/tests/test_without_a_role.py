"""CL-853: the roles page says that somebody without a role "can read this project and change nothing
in it". Both halves, for a person and for an agent, on accounts that the product itself made."""

from typing import Any

import pytest

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.permission_check import decide_by_roles
from crewhub_loops.domain import role_contents
from crewhub_loops.domain.held_roles import kinds_and_roles
from crewhub_loops.domain.tx import write_tx
from door_checks import new_ticket
from owner_id import OWNER_ID
from project_place import role


@pytest.mark.parametrize("who", ["person", "agent"])
def test_without_a_role_everything_is_read_and_no_action_of_the_project_is_left(
    real_door: Any, who: str
) -> None:
    owner, click = real_door.session(OWNER_ID), {"origin": real_door.origin}
    ticket = new_ticket(owner, click)
    reader = (
        real_door.session("pat", role="member") if who == "person" else real_door.key("visitor")
    )
    if who == "person":  # a new person has these from the start: the owner takes them away
        for first in ("contributor", "planner", "reviewer"):
            role(owner, "take", first, "pat", "crewhub-loops", headers=click)
    for path in ("/api/projects/crewhub-loops", f"/api/tickets/{ticket['key']}"):
        assert reader.get(path).status_code == 200, path
    listed = reader.get("/api/tickets", params={"project": "crewhub-loops"})
    assert ticket["key"] in [t["key"] for t in listed.json()["tickets"]]

    with write_tx(real_door.db) as tx:
        project = tx.query_one("SELECT id FROM projects WHERE slug = 'crewhub-loops'")["id"]
        kinds, roles = kinds_and_roles(tx, "pat" if who == "person" else "visitor", project)
    assert kinds == (("member",) if who == "person" else ("agent",))
    # an agent that is no member keeps one role that holds nothing; before the first roles it had none
    nothing = [] if who == "person" else [("viewer", frozenset())]
    assert [(r.id, r.actions) for r in roles] == nothing
    for held in ((), roles):
        left = {a.id for a in catalogue.ACTIONS if a.scope != catalogue.INSTALLATION
                and decide_by_roles(a.id, kinds, lambda _, h=held: h).outcome != "deny"}  # fmt: skip
        left |= {c for c in role_contents.CHANGES
                 if role_contents.decide_change(c, {}, kinds, lambda _, h=held: h).outcome != "deny"}  # fmt: skip
        assert left == set()
