"""CL-853: what the page says a rule changes for an account is what the real routes then do.

A rule says which right a move asks for, IN PLACE OF the ordinary one. Whoever asks both turns the
first case red: there the rule opens the move for somebody whose roles do not plan."""

from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.auth.service import SESSION_COOKIE
from project_place import role
from test_permission_parity import PROJECT, WHO, World, alive_session
from test_permission_parity import world as world

URL = f"/api/projects/{PROJECT}/access/contents"
PLAN = "move:backlog>planned:open"
RULE = {PLAN: "ticket.close"}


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
    who = WHO["member"]
    cookie = {"cookie": f"{SESSION_COOKIE}=parity"}

    def tries() -> list[bool]:
        moved = world.move(world.ticket(), "planned", who)
        new = {"project": PROJECT, "title": "P", "status": "planned"}
        created = world.send(who, "POST", "/api/tickets", json=new)
        assert {moved.status_code, created.status_code} <= {200, 201, 403}, moved.text
        return [moved.status_code != 403, created.status_code != 403]

    alive_session(world, WHO["admin"])
    owner = partial(world.admin, "POST", headers=cookie)
    page = SimpleNamespace(post=owner)  # the roles page
    first = {"contributor", "planner", "reviewer"}  # what a new person has

    def hold(now: set[str], then: set[str]) -> None:
        for change, names in (("give", then - now), ("take", now - then)):
            for name in sorted(names):
                role(page, change, name, who.id, PROJECT)

    def asked(rules: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
        """What is sent, and what the page then shows."""
        saved = world.admin("GET", URL, headers=cookie).json()["contentsRevision"]
        body = {"rules": rules, "contentsRevision": saved}
        return body, owner(f"{URL}/preview", json=body).json()

    def save(body: dict[str, Any], shown: dict[str, Any]) -> None:
        yes = {**body, "hash": shown["hash"], "reason": "A test", "acceptNobody": True}
        assert owner(URL, json=yes).status_code == 200

    hold(first, set(held))
    try:
        body, shown = asked(RULE)
        mine = [a["transitions"] for a in shown["accounts"] if a["id"] == who.id]
        row = [c for c in (mine[0] if mine else []) if c["id"] == PLAN]
        said = [(c["now"] != "deny", c["after"] != "deny") for c in row]
        assert said == ([] if standard is ruled else [(standard, ruled)])
        assert tries() == [standard, standard]
        save(body, shown)
        assert tries() == [ruled, ruled]
    finally:  # one world for the file: the next case starts without the rule
        save(*asked({}))
        hold(set(held), first)
