"""CL-610.9 batch 4 (tickets): the 16 ticket WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and
`door_checks`. One table (`ROUTES`) says, for each route, how its state is made by the PRODUCT's own routes, how it is called, who it is open to and what
a success looks like. Two tests read that table:

- `test_the_door_of_a_ticket_write_route`: no credential is 401 `unauthenticated`; every class the route is not open to is 403 with its real code; and
  EVERY class the route is exempted from refusal for gets the route's own success (so a regression that refuses it fails). Each route is judged in two
  halves, `keys` and `people`, so every test stays well under the 50 ms rule.
- `test_in_boundary_mode_on_an_agent_writes_only_in_its_own_project`: the write boundary switched `on` (docs/route-access.txt: `write-boundary
  covered:ticket`): an outsider agent is told 404 `not_found`; the project's lead and an ordinary MEMBER of the project (made a member through the
  product's membership route) pass the boundary.

Who each route is open to: the route's dependency in docs/route-access.txt (`require_human`, `require_admin`, `require_user`, `require_human_or_lead`)
and the domain rule behind it. No ticket, checklist, grill, link, blocker, park or wait is a SQL row. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from datetime import UTC, datetime, timedelta

import pytest

from door_checks import (
    PROJECT_LEAD,
    Route,
    check_route,
    door_cases,
    error_code,
    half_door,
    move_to,
    new_ticket,
    refetch,
)
from owner_id import OWNER_ID

HUMANS = (
    "member",
    "another admin",
)  # a person of any role; the owner is a caller of the successes too
AGENT_OR_HUMAN = (
    "lead key",
    *HUMANS,
)  # `require_user`: a lead agent key passes too (the write boundary is in `log` mode)
# `keys`: the key classes refused, and the key that succeeds; `refused`: the people refused; the other three: ONE person who must succeed (a regression that
# refuses an exempted class fails there). One state, one caller each: every case stays well under the 50 ms rule.


def _later() -> str:
    return (datetime.now(UTC) + timedelta(hours=1)).isoformat()


# -- the state of each route, made by the product's own routes: `make(door, owner, origin, n)` returns n states ---------------------------------------


def _tickets(owner, o, n, prepare=lambda t: t):  # type: ignore[no-untyped-def]
    return [{"t": prepare(new_ticket(owner, o, f"T{i}"))} for i in range(n)]


def _pairs(owner, o, n, then=None):  # type: ignore[no-untyped-def]
    """n pairs of tickets (`t`, `other`); `then(t, other)` makes the relation, as the product's own route does."""
    states = [
        {"t": new_ticket(owner, o, f"A{i}"), "other": new_ticket(owner, o, f"B{i}")}
        for i in range(n)
    ]
    for state in states:
        if then is not None:
            state.update(then(state["t"], state["other"]))
    return states


def _blocker(owner, o):  # type: ignore[no-untyped-def]
    def make(t, other):  # type: ignore[no-untyped-def]
        assert (
            owner.post(
                f"/api/tickets/{t['key']}/blockers", json={"by": other["key"]}, headers=o
            ).status_code
            == 201
        )
        return {}

    return make


def _link(owner, o):  # type: ignore[no-untyped-def]
    def make(t, other):  # type: ignore[no-untyped-def]
        made = owner.post(
            f"/api/tickets/{t['key']}/links",
            json={"type": "ticket", "ref": other["key"]},
            headers=o,
        )
        return {"link": made.json()["link"]["id"]}

    return make


def _park(owner, o):  # type: ignore[no-untyped-def]
    def make(t):  # type: ignore[no-untyped-def]
        owner.put(
            f"/api/tickets/{t['key']}/park",
            json={"version": t["version"], "until": _later(), "reason": "waiting"},
            headers=o,
        )
        return refetch(owner, t)

    return make


def _archive(owner, o):  # type: ignore[no-untyped-def]
    def make(t):  # type: ignore[no-untyped-def]
        owner.post(f"/api/tickets/{t['key']}/archive", json={"version": t["version"]}, headers=o)
        return refetch(owner, t)

    return make


def _asked(door, owner, o, n, answered):  # type: ignore[no-untyped-def]
    """n tickets on which the project's lead agent has asked two questions (`POST .../grill`); when `answered`, the owner has answered the first (that
    answer waits to be SENT: answering every question sends by itself)."""
    lead, states = door.key(PROJECT_LEAD, "lead"), _tickets(owner, o, n)
    for state in states:
        key = state["t"]["key"]
        asked = lead.post(
            f"/api/tickets/{key}/grill",
            json={"questions": ["Which colour?", "Which size?"]},
            headers=o,
        )
        assert asked.status_code == 201
        if answered:
            answer = owner.post(
                f"/api/tickets/{key}/grill/1/answer", json={"text": "Blue"}, headers=o
            )
            assert answer.status_code == 200
    return states


def _listed(owner, o, n):  # type: ignore[no-untyped-def]
    """n tickets that carry a checklist, as the product makes one: the project's automations are switched on, a rule puts a list on a new ticket."""
    project = "/api/projects/crewhub-loops/automations"
    assert (
        owner.put(
            project + "/settings", json={"enabled": True, "version": 0}, headers=o
        ).status_code
        == 200
    )
    rule = {
        "name": "Checks",
        "when": {"type": "created"},
        "state": "on",
        "actions": [{"type": "add_checklist", "title": "Before review", "items": ["One", "Two"]}],
    }
    assert owner.post(project, json=rule, headers=o).status_code == 201
    states = _tickets(owner, o, n)
    for state in states:
        [listing] = refetch(owner, state["t"])["checklists"]
        state.update({"list": listing["id"], "item": listing["items"][0]["id"]})
    return states


def _ready(owner, o, n):  # type: ignore[no-untyped-def]
    """n In progress tickets of a project whose `deploy` feature the owner has switched on."""
    switched = owner.put(
        "/api/projects/crewhub-loops/features",
        json={"key": "deploy", "value": True, "revision": 0},
        headers=o,
    )
    assert switched.status_code == 200
    return _tickets(owner, o, n, lambda t: move_to(owner, o, t, "in_progress"))


def _url(state, tail=""):  # type: ignore[no-untyped-def]
    return f"/api/tickets/{state['t']['key']}{tail}"


ROUTES: dict[str, Route] = {
    "archive": Route(
        lambda d, ow, o, n: _tickets(ow, o, n, lambda t: move_to(ow, o, t, "done")),
        lambda c, o, s: c.post(_url(s, "/archive"), json={"version": s["t"]["version"]}, headers=o),
        open_to=HUMANS,
        check=lambda r: r.json()["ticket"]["archivedAt"] is not None,
    ),
    "unarchive": Route(
        lambda d, ow, o, n: _tickets(
            ow, o, n, lambda t: _archive(ow, o)(move_to(ow, o, t, "done"))
        ),
        lambda c, o, s: c.post(
            _url(s, "/unarchive"), json={"version": s["t"]["version"]}, headers=o
        ),
        open_to=HUMANS,
        keys_caller="project lead",
        check=lambda r: r.json()["ticket"]["archivedAt"] is None,
    ),
    "blockers": Route(
        lambda d, ow, o, n: _pairs(ow, o, n),
        lambda c, o, s: c.post(_url(s, "/blockers"), json={"by": s["other"]["key"]}, headers=o),
        success=201,
        open_to=AGENT_OR_HUMAN,
        keys_caller="lead key",
        boundary=True,
        member_agent=(201, ""),
    ),
    "blockers-remove": Route(
        lambda d, ow, o, n: _pairs(ow, o, n, _blocker(ow, o)),
        lambda c, o, s: c.delete(_url(s, "/blockers/" + s["other"]["key"]), headers=o),
        success=204,
        open_to=AGENT_OR_HUMAN,
        keys_caller="lead key",
        boundary=True,
        member_agent=(204, ""),
    ),
    "checklist": Route(
        lambda d, ow, o, n: _listed(ow, o, n),
        lambda c, o, s: c.put(
            _url(s, f"/checklists/{s['list']}/items/{s['item']}"), json={"done": True}, headers=o
        ),
        open_to=HUMANS,
        after=lambda ow, s: next(
            line
            for line in refetch(ow, s["t"])["checklists"][0]["items"]
            if line["id"] == s["item"]
        )["done"],
    ),
    "grill": Route(  # only an agent with standing asks (the domain's `may_ask`): every person is refused, the owner too
        lambda d, ow, o, n: _tickets(ow, o, n),
        lambda c, o, s: c.post(_url(s, "/grill"), json={"questions": ["Which colour?"]}, headers=o),
        success=201,
        keys_caller="project lead",
        people_succeed=False,
        boundary=True,
        member_agent=(403, "forbidden"),
    ),
    "grill-send": Route(
        lambda d, ow, o, n: _asked(d, ow, o, n, answered=True),
        lambda c, o, s: c.post(_url(s, "/grill/send"), headers=o),
        open_to=HUMANS,
    ),
    "grill-answer": Route(
        lambda d, ow, o, n: _asked(d, ow, o, n, answered=False),
        lambda c, o, s: c.post(_url(s, "/grill/1/answer"), json={"text": "Blue"}, headers=o),
        open_to=HUMANS,
    ),
    "links": Route(
        lambda d, ow, o, n: _pairs(ow, o, n),
        lambda c, o, s: c.post(
            _url(s, "/links"), json={"type": "ticket", "ref": s["other"]["key"]}, headers=o
        ),
        success=201,
        open_to=AGENT_OR_HUMAN,
        keys_caller="lead key",
        boundary=True,
        member_agent=(201, ""),
    ),
    "links-remove": Route(
        lambda d, ow, o, n: _pairs(ow, o, n, _link(ow, o)),
        lambda c, o, s: c.delete(_url(s, "/links/" + s["link"]), headers=o),
        success=204,
        open_to=AGENT_OR_HUMAN,
        keys_caller="lead key",
        boundary=True,
        member_agent=(204, ""),
    ),
    "park": Route(
        lambda d, ow, o, n: _tickets(ow, o, n, lambda t: move_to(ow, o, t, "in_progress")),
        lambda c, o, s: c.put(
            _url(s, "/park"),
            json={"version": s["t"]["version"], "until": _later(), "reason": "waiting"},
            headers=o,
        ),
        open_to=AGENT_OR_HUMAN,
        keys_caller="lead key",
        check=lambda r: r.json()["ticket"]["parked"] is not None,
        boundary=True,
        member_agent=(200, ""),
    ),
    "unpark": Route(
        lambda d, ow, o, n: _tickets(
            ow, o, n, lambda t: _park(ow, o)(move_to(ow, o, t, "in_progress"))
        ),
        lambda c, o, s: c.delete(
            _url(s, "/park"), params={"version": s["t"]["version"]}, headers=o
        ),
        open_to=AGENT_OR_HUMAN,
        keys_caller="lead key",
        check=lambda r: r.json()["ticket"]["parked"] is None,
        boundary=True,
        member_agent=(200, ""),
    ),
    "read": Route(
        lambda d, ow, o, n: _tickets(ow, o, n),
        lambda c, o, s: c.post(_url(s, "/read"), json={"upTo": 0}, headers=o),
        open_to=HUMANS,
    ),
    "ready-for-deploy": Route(
        lambda d, ow, o, n: _ready(ow, o, n),
        lambda c, o, s: c.post(
            _url(s, "/ready-for-deploy"),
            json={"version": s["t"]["version"], "ready": True},
            headers=o,
        ),
        open_to=HUMANS,
        keys_caller="project lead",
    ),
    "rules": Route(
        lambda d, ow, o, n: _tickets(ow, o, n),
        lambda c, o, s: c.put(_url(s, "/rules"), json={"overrides": {}, "revision": 0}, headers=o),
        open_to=("another admin",),
    ),
    "withdraw": Route(
        lambda d, ow, o, n: _tickets(
            ow, o, n, lambda t: move_to(ow, o, t, "in_progress", waitingOnId="bob")
        ),
        lambda c, o, s: c.post(_url(s, "/withdraw"), headers=o),
        open_to=HUMANS,
        keys_caller="project lead",
        needs_member=True,
        boundary=True,
        member_agent=(403, "forbidden"),
    ),
}


CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_ticket_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


def test_a_member_answering_the_last_question_completes_the_grill(real_door) -> None:  # type: ignore[no-untyped-def]
    """POST /api/tickets/{ref}/grill/{position}/answer: the owner answers question 1, then a MEMBER answers question 2 (200): the last answer completes the
    round, and the answers are SENT to the agent by themselves (nothing is left unsent)."""
    door = real_door
    owner, o, member = (
        door.session(OWNER_ID, "admin"),
        {"origin": door.origin},
        door.session("bob", "member"),
    )
    [state] = _asked(door, owner, o, 1, answered=True)
    key = state["t"]["key"]
    last = member.post(f"/api/tickets/{key}/grill/2/answer", json={"text": "Large"}, headers=o)
    assert last.status_code == 200
    grill = owner.get(f"/api/tickets/{key}/grill").json()["grill"]
    assert (grill["answered"], grill["total"], grill["unsent"]) == (2, 2, 0)


@pytest.mark.parametrize("name", [n for n, route in ROUTES.items() if route.boundary])
def test_in_boundary_mode_on_an_agent_writes_only_in_its_own_project(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The write boundary (docs/route-access.txt: `write-boundary covered:ticket`), switched `on` by the owner through the product's
    `PUT /api/features/global/agent_write_boundary`. A lead agent that is not the project's lead and not a member is told why it is refused (404
    `not_a_member`: it can read the ticket with the same key); the project's own lead and an ordinary MEMBER agent (made a member through
    `PUT /api/agents/{name}/projects/{slug}`) pass the boundary: they get the route's success, or, where the DOMAIN asks for more than membership (the
    grill's `may_ask`, a wait's `may_withdraw`), the domain's own `forbidden`. In `log` mode (the test above) the outsider passes too."""
    door, route = real_door, ROUTES[name]
    owner, o, _ = half_door(door, "keys", member_exists=True)
    member, outsider, lead = (
        door.key("mem", "lead"),
        door.key("boss", "lead"),
        door.key(PROJECT_LEAD, "lead"),
    )
    assert owner.put("/api/agents/mem/projects/crewhub-loops", headers=o).status_code == 200
    seen = owner.get("/api/features/global/agent_write_boundary").json()["feature"]["revision"]
    shown = owner.post("/api/write-boundary/before-on", headers=o).json()
    on = owner.put(
        "/api/features/global/agent_write_boundary",
        json={
            "value": "on",
            "revision": seen,
            "list": {"since": shown["since"], "mark": shown["mark"]},
        },
        headers=o,
    )
    assert on.status_code == 200
    states = route.make(door, owner, o, 2)
    refused = route.send(outsider, o, states[0])
    assert refused.status_code == 404
    assert error_code(refused) == "not_a_member"
    assert route.send(lead, o, states[0]).status_code == route.success
    status, code = route.member_agent or (route.success, "")
    got = route.send(member, o, states[1])
    assert got.status_code == status
    assert code == "" or error_code(got) == code
