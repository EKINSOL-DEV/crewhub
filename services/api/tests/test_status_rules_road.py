"""CL-853: what the page says a rule changes for an account is what the real routes then do.

A rule says which right a move asks for, IN PLACE OF the ordinary one. Today only the rules are
asked. Whoever makes the routes ask the ordinary right by the roles too (`ENFORCING`) finds here
whether that place takes the rule: this test then also asks the moves before there is a rule."""

import pytest

from crewhub_loops.auth import permission_check
from crewhub_loops.auth.service import SESSION_COOKIE
from test_permission_parity import PROJECT, WHO, World, alive_session, first_version
from test_permission_parity import world as world

URL = f"/api/projects/{PROJECT}/access/contents"
PLAN = "move:backlog>planned:open"
RULE = {"rules": {PLAN: "ticket.close"}}


@pytest.mark.parametrize(
    ("held", "standard", "ruled"),
    [
        (("contributor", "reviewer"), False, True),  # closes, does not plan: the rule OPENS it
        (("planner",), True, False),  # plans, does not close
        (("contributor",), False, False),
        (("planner", "reviewer"), True, True),
    ],
)
def test_the_page_and_the_routes_say_the_same_about_planning(
    world: World,  # noqa: F811
    held: tuple[str, ...],
    standard: bool,
    ruled: bool,
) -> None:
    db, who = world.client.app.state.chl.db, WHO["member"]
    cookie = {"cookie": f"{SESSION_COOKIE}=parity"}

    def tries() -> list[bool]:
        moved = world.move(world.ticket(), "planned", who)
        new = {"project": PROJECT, "title": "P", "status": "planned"}
        created = world.send(who, "POST", "/api/tickets", json=new)
        assert {moved.status_code, created.status_code} <= {200, 201, 403}, moved.text
        return [moved.status_code != 403, created.status_code != 403]

    with first_version(world):
        alive_session(world, WHO["admin"])
        with db.write() as conn:
            conn.executemany(
                "INSERT INTO project_roles SELECT id,?,?,'standard',1,NULL FROM projects"
                " WHERE slug=?",
                [(who.id, role, PROJECT) for role in held],
            )
            conn.execute(
                "INSERT INTO global_features (key,value,updated_by,updated_at)"
                " VALUES ('roles_enforced','true',?,'t')",
                (WHO["admin"].id,),
            )
        try:
            page = {**RULE, "contentsRevision": 0}
            shown = world.admin("POST", f"{URL}/preview", json=page, headers=cookie).json()
            mine = [a["transitions"] for a in shown["accounts"] if a["id"] == who.id]
            row = [c for c in (mine[0] if mine else []) if c["id"] == PLAN]
            said = [(c["now"] != "deny", c["after"] != "deny") for c in row]
            assert said == ([] if standard is ruled else [(standard, ruled)])
            if permission_check.ENFORCING:
                assert tries() == [standard, standard]
            yes = {**page, "hash": shown["hash"], "reason": "A test", "acceptNobody": True}
            assert world.admin("POST", URL, json=yes, headers=cookie).status_code == 200
            assert tries() == [ruled, ruled]
        finally:
            with db.write() as conn:
                conn.execute("DELETE FROM global_features WHERE key='roles_enforced'")
