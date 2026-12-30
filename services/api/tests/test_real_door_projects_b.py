"""CL-610.9 (projects, part B): the 11 automation WRITE routes of a project that no test sent through the real door, with `real_door` (nothing overridden)
and `door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (no SQL row), how it is called, who it is open
to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member`
and `another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to (the project's own
lead on a proposal) gets the route's own success, each on a state of its own.

Who each is open to: docs/route-access.txt, the router (`refuse_admin_key` on the whole router: an admin-scope key never reaches automations) and the
domain rule behind each guard. The writes are a person's (`require_admin`: the owner or another human admin); the read-only `validate` and `preview` are
open to every signed-in principal; a PROPOSAL is a lead agent's of THIS project, with its own key: the project's named lead, or an enabled internal lead that is a member of the project
(`_may_propose`).

Nothing here runs an automation: every state is a draft, the switch of the project stays off unless the route under test is the switch, and no event
that would make an automation run is made; `validate` and `preview` run fully (they only read). No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import pytest

from door_checks import (
    EXTRA_KEYS,
    OUTSIDE,
    PROJECT_LEAD,
    Route,
    check_route,
    denied,
    door_cases,
    half_door,
)
from roles_stand import roles_off

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
READERS = (
    "lead key",
    "member",
    "another admin",
)  # who may validate and preview: every signed-in principal the guard knows
AGENTS = ("crewhub lead key", "operator key", "project lead key", "project admin key")
READ_ONLY = (
    "preview",
    "validate",
)  # open to every agent below; the other routes are a person's (or the project lead's proposal)
AUTOMATIONS = "/api/projects/crewhub-loops/automations"


def _rule(name: str = "Label new tickets", **more):  # type: ignore[no-untyped-def]
    return {
        "name": name,
        "when": {"type": "created"},
        "actions": [{"type": "add_label", "label": "board"}],
        **more,
    }


def _automation(owner, o, name):  # type: ignore[no-untyped-def]
    """A draft automation made by the product's `POST .../automations`; returns its id and version."""
    made = owner.post(AUTOMATIONS, json=_rule(name), headers=o)
    assert made.status_code == 201, (made.status_code, made.text[:200])
    one = made.json()["automation"]
    return {"id": one["id"], "version": one["version"], "name": name}


def _automations(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [_automation(owner, o, f"Draft {i}") for i in range(n)]


def _names(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{"name": f"Draft {i}"} for i in range(n)]


def _typed_projects(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n projects of the type `development` (it has draft rules), made by the product's `POST /api/projects`: the drafts belong to a type."""
    states = []
    for i in range(n):
        made = owner.post(
            "/api/projects",
            json={
                "slug": f"door-t{i}",
                "key": f"DT{chr(65 + i)}",
                "name": f"Typed {i}",
                "leadId": PROJECT_LEAD,
                "type": "development",
            },
            headers=o,
        )
        assert made.status_code == 201, (made.status_code, made.text[:200])
        states.append({"slug": made.json()["project"]["slug"]})
    return states


def _nothing(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


def _proposals(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n proposals made by the project's own lead's key, by the product's `POST .../proposals`."""
    lead = door.key(PROJECT_LEAD, "lead")
    states = []
    for i in range(n):
        made = lead.post(
            f"{AUTOMATIONS}/proposals",
            json={"automation": _rule(f"Proposed {i}"), "reason": "bugs should be labelled"},
            headers=o,
        )
        assert made.status_code == 201, (made.status_code, made.text[:200])
        one = made.json()["automation"]
        states.append({"id": one["id"], "version": one["version"]})
    return states


ROUTES: dict[str, Route] = {
    "create": Route(
        _names,
        lambda c, o, s: c.post(AUTOMATIONS, json=_rule(s["name"]), headers=o),
        success=201,
        open_to=HUMAN_ADMINS,
    ),
    "drafts-install": Route(
        _typed_projects,
        lambda c, o, s: c.post(f"/api/projects/{s['slug']}/automations/drafts/install", headers=o),
        success=201,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            len(owner.get(f"/api/projects/{s['slug']}/automations").json()["automations"]) > 0
        ),
    ),
    "layout": Route(
        _nothing,
        lambda c, o, s: c.put(f"{AUTOMATIONS}/layout", json={"nodes": {}, "version": 0}, headers=o),
        open_to=HUMAN_ADMINS,
    ),
    "preview": Route(  # read only: run fully
        _nothing,
        lambda c, o, s: c.post(f"{AUTOMATIONS}/preview", json={"automation": _rule()}, headers=o),
        open_to=READERS,
        keys_caller="lead key",
        extra_keys=AGENTS,  # `require_user`: every agent that is not an admin-scope key reads
    ),
    "validate": Route(  # read only: run fully
        _nothing,
        lambda c, o, s: c.post(f"{AUTOMATIONS}/validate", json={"automation": _rule()}, headers=o),
        open_to=READERS,
        keys_caller="lead key",
        extra_keys=AGENTS,  # `require_user`: every agent that is not an admin-scope key reads
    ),
    "propose": Route(
        _nothing,
        lambda c, o, s: c.post(
            f"{AUTOMATIONS}/proposals",
            json={"automation": _rule("Proposed"), "reason": "bugs should be labelled"},
            headers=o,
        ),
        success=201,
        open_to=(),
        keys_caller="project lead",
        extra_keys=(
            "project member lead key",
        ),  # `_may_propose`: an enabled, internal lead agent that is a member of THIS project, with its own key
        people_succeed=False,  # a person does not propose: the owner is refused too
        outsider=True,
        codes={"lead key": "not_a_member"},
        statuses={"lead key": 404},
    ),
    "proposal-open": Route(
        _proposals,
        lambda c, o, s: c.post(
            f"{AUTOMATIONS}/proposals/{s['id']}/open", json={"version": s["version"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
    ),
    "proposal-decline": Route(
        _proposals,
        lambda c, o, s: c.post(
            f"{AUTOMATIONS}/proposals/{s['id']}/decline", json={"version": s["version"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
    ),
    "settings": Route(  # the switch of the project: nothing is `on`, so nothing runs
        _nothing,
        lambda c, o, s: c.put(
            f"{AUTOMATIONS}/settings", json={"enabled": True, "version": 0}, headers=o
        ),
        open_to=HUMAN_ADMINS,
    ),
    "delete": Route(
        _automations,
        lambda c, o, s: c.delete(
            f"{AUTOMATIONS}/{s['id']}", params={"version": s["version"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
    ),
    "update": Route(
        _automations,
        lambda c, o, s: c.put(
            f"{AUTOMATIONS}/{s['id']}",
            json={**_rule("Renamed"), "version": s["version"]},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_an_automation_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


@pytest.mark.parametrize("name", [n for n in ROUTES if n not in READ_ONLY])
def test_no_agent_has_a_door_into_the_writes_except_the_project_lead_proposing(
    real_door, name
) -> None:  # type: ignore[no-untyped-def]
    """The project's own lead (`loop-lead`), a lead that is a member of the project, the crewhub lead's ordinary key, an operator and an agent holding the
    project-administration right are refused on every write of the table with 403 `forbidden`: a person's writes are a person's, and a proposal is the lead
    of THIS project's (the named lead and the member lead succeed in the table; the other three are not leads of this project)."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        "crewhub lead key": EXTRA_KEYS["crewhub lead key"](real_door, owner, origin),
        "operator key": EXTRA_KEYS["operator key"](real_door, owner, origin),
        "project admin key": EXTRA_KEYS["project admin key"](real_door, owner, origin),
    }
    if name != "propose":
        identities["project lead"] = real_door.key(PROJECT_LEAD, "lead")
        identities["project member lead key"] = EXTRA_KEYS["project member lead key"](
            real_door, owner, origin
        )
    states = route.make(real_door, owner, origin, len(identities))
    for (who, client), state in zip(identities.items(), states, strict=True):
        outside = name == "propose" and who in OUTSIDE  # asked first whether it is a member
        status, code = (404, "not_a_member") if outside else (403, "forbidden")
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, status, code)


def test_with_the_roles_off_the_route_itself_refuses_a_proposal_of_an_outsider(real_door) -> None:  # type: ignore[no-untyped-def]
    """The answer of before the project roles: nobody asks first whether the agent is a member."""
    owner, origin, clients = half_door(real_door, "keys", outsider=True)
    roles_off(real_door.db)
    asked = {
        "lead key": clients["lead key"],
        **{k: EXTRA_KEYS[k](real_door, owner, origin) for k in OUTSIDE},
    }
    route = ROUTES["propose"]
    states = route.make(real_door, owner, origin, len(asked))
    for (who, client), state in zip(asked.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, 403, "forbidden")
