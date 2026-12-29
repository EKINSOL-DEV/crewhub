"""CL-610.9 batch 6 (milestones): the 11 milestone WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and
`door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes, how it is called, who it is open to, the real code
of each class it refuses, and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member` and
`another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to (the extra agent keys
too: the project's lead, an agent that holds the project-administration right, the agent that owns the milestone) gets the route's own success.

Who each is open to: docs/route-access.txt and the domain rule behind it (`require_human_or_project_admin`, `may_organise`). The milestones feature is
switched on by the product's `PUT /api/projects/{slug}/features`; every milestone, ticket, attachment, handoff and agent is made by the product's routes.
No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import pytest

from door_checks import Route, check_route, door_cases, join, new_ticket

HUMANS = (
    "member",
    "another admin",
)  # a person of any role may change a milestone; the owner is a caller of the successes too
ORGANISERS = (
    "project lead key",
    "milestone owner key",
)  # who may organise a milestone besides a person (`may_organise`)
MILESTONES = "/api/projects/crewhub-loops/milestones"


def _on(owner, o):  # type: ignore[no-untyped-def]
    """The project's milestones feature, switched on by the product's route."""
    on = owner.put(
        "/api/projects/crewhub-loops/features",
        json={"key": "milestones", "value": True, "revision": 0},
        headers=o,
    )
    assert on.status_code == 200


def _milestones(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones made by `POST /api/projects/{slug}/milestones`, owned by the agent `mowner` (so that agent organises them)."""
    from door_checks import _agent_made_by_the_owner

    _on(owner, o)
    _agent_made_by_the_owner(owner, o, "mowner")
    join(door, "mowner")
    states = []
    for i in range(n):
        made = owner.post(MILESTONES, json={"title": f"M{i}", "ownerId": "mowner"}, headers=o)
        assert made.status_code == 201
        milestone = made.json()["milestone"]
        states.append({"ref": milestone["key"], "revision": milestone["revision"]})
    return states


def _with_ticket(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones, each with a ticket the caller has seen (id and version)."""
    states = _milestones(door, owner, o, n)
    for i, state in enumerate(states):
        ticket = new_ticket(owner, o, f"T{i}")
        state["tickets"] = [{"id": ticket["id"], "version": ticket["version"]}]
    return states


def _attached(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones with a ticket attached by the product's `POST /api/milestones/{ref}/attach`."""
    states = _with_ticket(door, owner, o, n)
    for state in states:
        done = owner.post(
            _url(state, "/attach"),
            json={"revision": state["revision"], "tickets": state["tickets"]},
            headers=o,
        )
        assert done.status_code == 200
        state["revision"] = owner.get(_url(state)).json()["milestone"]["revision"]
        state["tickets"] = [{**t, "version": t["version"] + 1} for t in state["tickets"]]
    return states


def _done(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones that are Done (only a done or cancelled milestone can be archived), by the product's `PATCH /api/milestones/{ref}`."""
    states = _milestones(door, owner, o, n)
    for state in states:
        patched = owner.patch(
            _url(state), json={"revision": state["revision"], "state": "done"}, headers=o
        )
        assert patched.status_code == 200
        state["revision"] = patched.json()["milestone"]["revision"]
    return states


def _archived(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n archived milestones (restorable, deletable)."""
    states = _done(door, owner, o, n)
    for state in states:
        done = owner.post(_url(state, "/archive"), json={"revision": state["revision"]}, headers=o)
        assert done.status_code == 200
        state["revision"] = done.json()["milestone"]["revision"]
    return states


def _recipient(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones with a ticket attached, and the agent `worker` they can be handed off to (made by `POST /api/agents`)."""
    from door_checks import _agent_made_by_the_owner

    states = _attached(door, owner, o, n)
    _agent_made_by_the_owner(owner, o, "worker")
    return states


def _handoff_body(owner, o, state, i=0):  # type: ignore[no-untyped-def]
    """What the product's own preview says a hand-off to `worker` takes now: the snapshot to send back."""
    shown = owner.post(_url(state, "/handoff/preview"), json={"recipientId": "worker"}, headers=o)
    assert shown.status_code == 200
    return {
        "revision": state["revision"],
        "recipientId": "worker",
        "tickets": [{"id": t["id"], "version": t["version"]} for t in shown.json()["included"]],
        "requestId": f"req-door-{state['ref']}-{i}",
    }


def _ready(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones ready for a hand-off: the body is the one the product's preview asked for."""
    states = _recipient(door, owner, o, n)
    for i, state in enumerate(states):
        state["body"] = _handoff_body(owner, o, state, i)
    return states


def _handed(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n milestones with a hand-off made by the product's `POST /api/milestones/{ref}/handoff`."""
    states = _recipient(door, owner, o, n)
    for state in states:
        made = owner.post(_url(state, "/handoff"), json=_handoff_body(owner, o, state), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        state["handoff"] = made.json()["handoff"]["id"]
        state["revision"] = owner.get(_url(state)).json()["milestone"]["revision"]
    return states


def _url(state, tail=""):  # type: ignore[no-untyped-def]
    return f"/api/milestones/{state['ref']}{tail}"


ROUTES: dict[str, Route] = {
    "patch": Route(
        _milestones,
        lambda c, o, s: c.patch(
            _url(s), json={"revision": s["revision"], "title": "Renamed"}, headers=o
        ),
        open_to=HUMANS,
        extra_keys=("project admin key",),
        codes={"lead admin key": "delegation_invalid"},
    ),
    "move": Route(
        _milestones,
        lambda c, o, s: c.post(
            _url(s, "/move"), json={"revision": s["revision"], "afterId": None}, headers=o
        ),
        open_to=HUMANS,
        extra_keys=("project admin key",),
        codes={"lead admin key": "delegation_invalid"},
    ),
    "archive": Route(
        _done,
        lambda c, o, s: c.post(_url(s, "/archive"), json={"revision": s["revision"]}, headers=o),
        open_to=HUMANS,
        extra_keys=("project admin key",),
        codes={"lead admin key": "delegation_invalid"},
    ),
    "restore": Route(
        _archived,
        lambda c, o, s: c.post(_url(s, "/restore"), json={"revision": s["revision"]}, headers=o),
        open_to=HUMANS,
        extra_keys=("project admin key",),
        codes={"lead admin key": "delegation_invalid"},
    ),
    "delete": Route(
        _milestones,
        lambda c, o, s: c.delete(_url(s), params={"revision": s["revision"]}, headers=o),
        success=204,
        open_to=HUMANS,
    ),
    "attach": Route(
        _with_ticket,
        lambda c, o, s: c.post(
            _url(s, "/attach"), json={"revision": s["revision"], "tickets": s["tickets"]}, headers=o
        ),
        open_to=HUMANS,
        extra_keys=ORGANISERS,
    ),
    "detach": Route(
        _attached,
        lambda c, o, s: c.post(
            _url(s, "/detach"),
            json={"revision": s["revision"], "tickets": s["tickets"], "reason": "done"},
            headers=o,
        ),
        open_to=HUMANS,
        extra_keys=ORGANISERS,
    ),
    "tickets-new": Route(
        _milestones,
        lambda c, o, s: c.post(_url(s, "/tickets/new"), json={"title": "Prepared"}, headers=o),
        success=201,
        open_to=HUMANS,
        extra_keys=ORGANISERS,
    ),
    "handoff-preview": Route(  # what a hand-off would take now: read only, run fully
        _recipient,
        lambda c, o, s: c.post(
            _url(s, "/handoff/preview"), json={"recipientId": "worker"}, headers=o
        ),
        open_to=HUMANS,
    ),
    "handoff": Route(  # the hand-off is a delivery row of the database (the postman carries it later): run fully
        _ready,
        lambda c, o, s: c.post(_url(s, "/handoff"), json=s["body"], headers=o),
        success=201,
        open_to=HUMANS,
    ),
    "handoff-withdraw": Route(
        _handed,
        lambda c, o, s: c.post(
            _url(s, f"/handoffs/{s['handoff']}/withdraw"),
            json={"revision": s["revision"]},
            headers=o,
        ),
        open_to=HUMANS,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_milestone_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)
