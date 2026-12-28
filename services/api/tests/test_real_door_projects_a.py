"""CL-610.9 (projects, part A): the 15 core project WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and
`door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (no SQL row), how it is called, who it is open
to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member`
and `another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to (the extra agent
keys too) gets the route's own success, each on a state of its own.

Who each is open to: docs/route-access.txt and the domain rule behind each guard (`require_admin`, `require_admin_or_lead` with the domain's human-admin
rule, `require_human`, `require_human_or_project_admin`, `require_owner`). The crewhub lead's ADMIN-scope key reaches the admin-scope routes and is then
refused by the domain (`delegation_invalid`: an agent's write needs a delegation bound to the owner's click), except where the domain gives it a door of its
own (the project lead: `patch-lead`).

Where a success would start work outside the process (the deploy reads the branch's commit over the network; the image goes to the decode worker) the
route is judged as far as its own first refusal AFTER the door, and the table says which: `deploys` stops at the route's own precondition
(`feature_off`: the deploy feature is off), `image-put` at the empty file. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from dataclasses import replace

import pytest

from door_checks import (
    EXTRA_KEYS,
    Route,
    check_route,
    denied,
    door_cases,
    half_door,
    move_to,
    new_ticket,
)
from roles_stand import roles_off

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
ANY_HUMAN = ("member", "another admin")
PICTURE_CODES = {
    "another admin": "owner_only"
}  # a member is `forbidden` (not an admin), another admin `owner_only`
OWNER_ONLY = {
    "member": "owner_only",
    "another admin": "owner_only",
}  # the owner's routes: another person is refused by `require_owner`
PROJECTS = "/api/projects"


def _project(owner, o, tag):  # type: ignore[no-untyped-def]
    """A project made by the product's `POST /api/projects` (led by the seeded lead `loop-lead`); returns its slug and revision."""
    made = owner.post(
        PROJECTS,
        json={
            "slug": f"door-{tag}",
            "key": f"D{tag.upper()}",
            "name": f"Door {tag}",
            "leadId": "loop-lead",
        },
        headers=o,
    )
    assert made.status_code == 201, (made.status_code, made.text[:200])
    project = made.json()["project"]
    return {"slug": project["slug"], "revision": project["revision"]}


def _projects(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [_project(owner, o, f"p{i}") for i in range(n)]


def _archived(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n archived projects, by the product's `POST /api/projects/{slug}/archive`."""
    states = _projects(door, owner, o, n)
    for state in states:
        done = owner.post(
            f"{PROJECTS}/{state['slug']}/archive", json={"revision": state["revision"]}, headers=o
        )
        assert done.status_code == 200, (done.status_code, done.text[:200])
        state["revision"] = done.json()["project"]["revision"]
    return states


def _with_new_lead(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n projects and the lead agent `newlead` (made by `POST /api/agents`) they can be handed to."""
    from door_checks import _agent_made_by_the_owner

    _agent_made_by_the_owner(owner, o, "newlead")
    return _projects(door, owner, o, n)


def _names(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n names for projects that do not exist yet (the route makes them)."""
    return [{"tag": f"n{i}"} for i in range(n)]


def _order(door, owner, o, n):  # type: ignore[no-untyped-def]
    """The order the product shows now: its revision and the slugs of the active projects."""
    shown = owner.get(PROJECTS).json()
    return [
        {
            "revision": shown["orderRevision"],
            "slugs": [p["slug"] for p in shown["projects"]],
        }
        for _ in range(n)
    ]


def _on(owner, o, slug, feature):  # type: ignore[no-untyped-def]
    """The feature switched on by the product's `PUT .../features`, on the revision the product shows (a seeded project may have set it)."""
    shown = owner.get(f"{PROJECTS}/{slug}/features").json()["features"]
    seen = next(f for f in shown if f["key"] == feature)
    if seen["value"] is True:
        return
    on = owner.put(
        f"{PROJECTS}/{slug}/features",
        json={"key": feature, "value": True, "revision": seen["revision"]},
        headers=o,
    )
    assert on.status_code == 200, (on.status_code, on.text[:200])


def _milestones_on(door, owner, o, n):  # type: ignore[no-untyped-def]
    """The seeded project with its milestones feature switched on by the product's route (one state; the project stays the same for the caller)."""
    _on(owner, o, "crewhub-loops", "milestones")
    return [{} for _ in range(n)]


def _done_tickets(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n states, each with a Done ticket of `crewhub-loops` the caller has seen (id and version), made by the product's routes."""
    states = []
    for i in range(n):
        ticket = move_to(owner, o, new_ticket(owner, o, f"T{i}"), "done")
        states.append({"tickets": [{"id": ticket["id"], "version": ticket["version"]}]})
    return states


def _releases_ready(door, owner, o, n):  # type: ignore[no-untyped-def]
    """The seeded project with its releases feature on and one Done ticket to release (a project holds one draft: one state)."""
    _on(owner, o, "crewhub-loops", "releases")
    return _done_tickets(door, owner, o, 1) * n


def _seeded(owner):  # type: ignore[no-untyped-def]
    return owner.get(f"{PROJECTS}/crewhub-loops").json()["project"]


def _seeded_states(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{"slug": "crewhub-loops", "revision": _seeded(owner)["revision"]} for _ in range(n)]


def _seeded_revision(door, owner, o, n):  # type: ignore[no-untyped-def]
    """The revision of the seeded project as the OWNER's session reads it, outside the identity under review (a world holds one success of this route per
    half, so every state's revision is still current when its PATCH is sent)."""
    return [{"revision": _seeded(owner)["revision"]} for _ in range(n)]


# DELETE of the picture is a 204 (also when there was none); the route is the owner's.
ROUTES: dict[str, Route] = {
    "create": Route(
        _names,
        lambda c, o, s: c.post(
            PROJECTS,
            json={
                "slug": f"door-{s['tag']}",
                "key": f"D{s['tag'].upper()}",
                "name": "Door",
                "leadId": "loop-lead",
            },
            headers=o,
        ),
        success=201,
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
        after=lambda owner, s: owner.get(f"{PROJECTS}/door-{s['tag']}").status_code == 200,
    ),
    "order": Route(
        _order,
        lambda c, o, s: c.put(
            f"{PROJECTS}/order",
            json={"orderRevision": s["revision"], "slugs": s["slugs"]},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
    ),
    "patch": Route(  # on the seeded project: the project-admin right of the extra key is granted there
        _seeded_revision,
        lambda c, o, s: c.patch(
            f"{PROJECTS}/crewhub-loops",
            json={"revision": s["revision"], "name": "Renamed"},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        extra_keys=("project admin key",),
        codes={"lead admin key": "delegation_invalid"},
        after=lambda owner, s: _seeded(owner)["name"] == "Renamed",
    ),
    "patch-lead": Route(  # the one thing the crewhub lead's own admin-scope key may change on a project (CL-236): who leads it
        _with_new_lead,
        lambda c, o, s: c.patch(
            f"{PROJECTS}/{s['slug']}",
            json={"revision": s["revision"], "leadId": "newlead"},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,  # with the project roles on that key needs the owner's click; off: the test below
        after=lambda owner, s: (
            owner.get(f"{PROJECTS}/{s['slug']}").json()["project"]["lead"]["id"] == "newlead"
        ),
    ),
    "archive": Route(
        _projects,
        lambda c, o, s: c.post(
            f"{PROJECTS}/{s['slug']}/archive", json={"revision": s["revision"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
    ),
    "restore": Route(
        _archived,
        lambda c, o, s: c.post(
            f"{PROJECTS}/{s['slug']}/restore", json={"revision": s["revision"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
    ),
    "archive-done": Route(
        _done_tickets,
        lambda c, o, s: c.post(
            f"{PROJECTS}/crewhub-loops/archive-done", json={"tickets": s["tickets"]}, headers=o
        ),
        open_to=ANY_HUMAN,
    ),
    "features": Route(
        _projects,
        lambda c, o, s: c.put(
            f"{PROJECTS}/{s['slug']}/features",
            json={"key": "milestones", "value": True, "revision": 0},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
    ),
    "rules": Route(
        _projects,
        lambda c, o, s: c.put(
            f"{PROJECTS}/{s['slug']}/rules",
            json={"changes": [{"key": "review_max_rounds", "value": 3, "revision": 0}]},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
    ),
    "release-target": Route(
        _projects,
        lambda c, o, s: c.put(
            f"{PROJECTS}/{s['slug']}/release-target",
            json={"projectRevision": s["revision"], "repoId": None},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
    ),
    "plugin": Route(
        _projects,
        lambda c, o, s: c.put(
            f"{PROJECTS}/{s['slug']}/plugins/hello",
            json={"enabled": True, "revision": 0},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,  # the guard is `require_human`; the domain's `set_enabled` asks for a human admin
    ),
    "image-put": Route(  # the picture goes to the decode worker (a process): judged as far as the empty file, which is refused before any decoding
        _projects,
        lambda c, o, s: c.put(
            f"{PROJECTS}/{s['slug']}/image",
            files={"file": ("door.png", b"", "image/png")},
            headers=o,
        ),
        success=400,
        success_code="validation_error",
        open_to=(),
        codes=PICTURE_CODES,
    ),
    "image-delete": Route(
        _projects,
        lambda c, o, s: c.delete(f"{PROJECTS}/{s['slug']}/image", headers=o),
        success=204,
        open_to=(),
        codes=PICTURE_CODES,
    ),
    "deploys": Route(  # a success reads the branch's commit over the network: judged as far as the route's own first refusal (the deploy feature is off)
        _projects,
        lambda c, o, s: c.post(f"{PROJECTS}/{s['slug']}/deploys", headers=o),
        success=409,
        success_code="feature_off",
        open_to=(),
        codes=OWNER_ONLY,
    ),
    "milestone-create": Route(
        _milestones_on,
        lambda c, o, s: c.post(
            f"{PROJECTS}/crewhub-loops/milestones", json={"title": "First"}, headers=o
        ),
        success=201,
        open_to=ANY_HUMAN,
        extra_keys=("project admin key",),
        codes={"lead admin key": "delegation_invalid"},
    ),
    "release-create": Route(
        _releases_ready,
        lambda c, o, s: c.post(
            f"{PROJECTS}/crewhub-loops/releases", json={"tickets": s["tickets"]}, headers=o
        ),
        success=201,
        open_to=ANY_HUMAN,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_project_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


def test_with_the_roles_off_the_key_of_the_crewhub_lead_chooses_the_lead(real_door) -> None:  # type: ignore[no-untyped-def]
    roles_off(real_door.db)
    key = "lead admin key"
    route = replace(ROUTES["patch-lead"], open_to=(*HUMAN_ADMINS, key), keys_caller=key)
    check_route(real_door, route, "keys")


# The crewhub lead's AGENT-scope key is refused with `admin_scope_required` where the route's rule asks for the crewhub lead by name; elsewhere it is an
# ordinary agent (`forbidden`).
AGENT_SCOPE_OF_THE_LEAD = {
    name: "admin_scope_required" for name in ("patch", "patch-lead", "milestone-create")
}
# The agents that DO have a door are shown succeeding in the table: the project-admin right on `patch` and `milestone-create`.
RIGHT_HOLDER_ROUTES = ("patch", "milestone-create")


@pytest.mark.parametrize("name", list(ROUTES))
def test_agents_without_a_door_are_refused_whatever_their_standing(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The lead agent of the project (`loop-lead`: leading a project is not administering it), the crewhub lead's ordinary key, an operator agent and (where
    the route has no door for it) an agent that holds the project-administration right are refused on every route of the table, each with its real 403."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        "project lead": real_door.key("loop-lead", "lead"),
        "crewhub lead key": EXTRA_KEYS["crewhub lead key"](real_door, owner, origin),
        "operator key": EXTRA_KEYS["operator key"](real_door, owner, origin),
    }
    if name not in RIGHT_HOLDER_ROUTES:
        identities["project admin key"] = EXTRA_KEYS["project admin key"](real_door, owner, origin)
    states = route.make(real_door, owner, origin, len(identities))
    codes = {"crewhub lead key": AGENT_SCOPE_OF_THE_LEAD.get(name, "forbidden")}
    for (who, client), state in zip(identities.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, 403, codes, "forbidden")
