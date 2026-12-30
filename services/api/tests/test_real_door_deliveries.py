"""CL-610.9 (deliveries): the 9 delivery WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and `door_checks`. One table
(`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (no SQL row), how it is called, who it is open to, the real code of each class it
refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member` and `another admin`: no credential is 401;
every class the route is not open to is 403 with its real code; every class it IS open to gets the route's own success, each on a state of its own.

Who each is open to (docs/route-access.txt: the guard lines and the write boundary `exempt:system_role` / `exempt:own_object`, and the domain behind them):
- claim, started, forwarded, retry-later, uncertain, unroutable: the ROUTER agent only, `require_agent_role("router")`: the install's `postman`. Every other
  agent (a lead, an operator, the crewhub lead's key, a project-admin agent), a person (the owner too) and the key classes of the tables are `forbidden`.
- requeue: an OPERATOR, `require_operator`: a human admin (the owner, another admin) or an agent with the operator flag (`oper` made by the product, and
  the seeded lead `loop-lead`, which the tests' seed-world/agents.yaml flags `operator: true`). A member, the router and every other agent are `forbidden`.
- settle (CL-925): the same OPERATOR as requeue; here it only counts (what it settles is in test_settle_notices.py).
- seen: any AGENT (`require_agent`), and the domain makes it the recipient's own delivery: another agent is `forbidden` ("Not your delivery"); a person is
  `forbidden`.

State is made by the postman's own routes: a delivery by the product (a ticket assigned to a lead makes a `new_ticket` delivery), `claim`, `started`,
`uncertain` and `unroutable` by the router key through their routes. Nothing here starts herdr, an agent, a process, a timer or a thread of ours, and the shared door guard (`_door_guard` in conftest.py,
tests/nothing_starts.py) proves it: it fails a test that calls a process starter or leaves a thread, a task or a queued job behind. `started` has no effect
the API shows (it stamps the attempt's start); its success is the 204 and an unchanged claimed delivery. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import pytest

from crewhub_loops.domain import deliveries
from door_checks import (
    EXTRA_KEYS,
    PROJECT_LEAD,
    Route,
    check_route,
    denied,
    door_cases,
    half_door,
    new_ticket,
)

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
D = "/api/deliveries"
OPERATOR_ROUTES = ("requeue", "settle")
MEMBER_LEAD = "plead"  # the member lead agent that `project member lead key` makes


def _names(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


def _pending(door, owner, o, n, assignees=None):  # type: ignore[no-untyped-def]
    """n pending deliveries, made by the product: a ticket assigned to a lead (`loop-lead`, or the agent named for each state) makes its `new_ticket` delivery.
    Returns the delivery ids as the product lists them."""
    who = assignees or [PROJECT_LEAD] * n
    ids = []
    for i, assignee in enumerate(who):
        ticket = new_ticket(owner, o, f"D{i}", assigneeId=assignee)
        listed = owner.get(D, params={"state": "pending"}).json()["deliveries"]
        ids.append(next(d["id"] for d in listed if d["ticketId"] == ticket["id"]))
    return [{"id": i} for i in ids]


def _claimed(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n claimed deliveries, claimed by the router key through the product's `POST /api/deliveries/claim` (the attempt it answers)."""
    _pending(door, owner, o, n)
    router = door.key("postman", "lead")
    states = []
    with pytest.MonkeyPatch.context() as patch:
        # one recipient has one delivery in hand at a time (CL-925); this is about who may call, for n at once
        patch.setattr(deliveries, "_IN_HAND_SQL", "('')")
        for _ in range(n):
            got = router.post(f"{D}/claim", headers=o)
            assert got.status_code == 200, (got.status_code, got.text[:200])
            states.append({"id": got.json()["delivery"]["id"], "attempt": got.json()["attemptId"]})
    return states


def _through(path: str, body: dict[str, str]):  # type: ignore[no-untyped-def]
    def make(door, owner, o, n):  # type: ignore[no-untyped-def]
        states = _claimed(door, owner, o, n)
        router = door.key("postman", "lead")
        for state in states:
            done = router.post(
                f"{D}/{state['id']}/{path}", json={"attemptId": state["attempt"], **body}, headers=o
            )
            assert done.status_code in (200, 204), (done.status_code, done.text[:200])
        return states

    return make


_started = _through("started", {})
_uncertain = _through("uncertain", {"code": "timeout"})


def _seen_states(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n pending deliveries: the first to the project's lead `loop-lead`, the others to the member lead `plead` (made by the product's routes)."""
    if n > 1:
        EXTRA_KEYS["project member lead key"](door, owner, o)
    return _pending(door, owner, o, n, [PROJECT_LEAD] + [MEMBER_LEAD] * (n - 1))


def _delivery(owner, s) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return dict(owner.get(f"{D}/{s['id']}").json())


def _attempt(s) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {"attemptId": s["attempt"]}


ROUTES: dict[str, Route] = {
    "claim": Route(
        _pending,
        lambda c, o, s: c.post(f"{D}/claim", headers=o),
        open_to=(),
        extra_keys=("router key",),
        people_succeed=False,
        after=lambda owner, s: any(
            d["state"] == "claimed" for d in owner.get(D).json()["deliveries"]
        ),
    ),
    "started": Route(
        _claimed,
        lambda c, o, s: c.post(f"{D}/{s['id']}/started", json=_attempt(s), headers=o),
        success=204,
        open_to=(),
        extra_keys=("router key",),
        people_succeed=False,
        after=lambda owner, s: _delivery(owner, s)["state"] == "claimed",
    ),
    "forwarded": Route(
        _claimed,
        lambda c, o, s: c.post(f"{D}/{s['id']}/forwarded", json=_attempt(s), headers=o),
        success=204,
        open_to=(),
        extra_keys=("router key",),
        people_succeed=False,
        after=lambda owner, s: _delivery(owner, s)["state"] == "forwarded",
    ),
    "retry-later": Route(
        _claimed,
        lambda c, o, s: c.post(
            f"{D}/{s['id']}/retry-later", json={**_attempt(s), "code": "session_down"}, headers=o
        ),
        open_to=(),
        extra_keys=("router key",),
        people_succeed=False,
        after=lambda owner, s: _delivery(owner, s)["state"] == "pending",
    ),
    "uncertain": Route(
        _claimed,
        lambda c, o, s: c.post(
            f"{D}/{s['id']}/uncertain", json={**_attempt(s), "code": "timeout"}, headers=o
        ),
        open_to=(),
        extra_keys=("router key",),
        people_succeed=False,
        after=lambda owner, s: _delivery(owner, s)["state"] == "uncertain",
    ),
    "unroutable": Route(
        _claimed,
        lambda c, o, s: c.post(
            f"{D}/{s['id']}/unroutable", json={**_attempt(s), "code": "agent_missing"}, headers=o
        ),
        open_to=(),
        extra_keys=("router key",),
        people_succeed=False,
        # CL-925: a missing lane is looked for during ten minutes before the server gives up
        after=lambda owner, s: _delivery(owner, s)["lastError"] == "agent_missing",
    ),
    "requeue": Route(  # an operator: a human admin, or an agent with the operator flag; on a delivery the router left uncertain
        _uncertain,
        lambda c, o, s: c.post(f"{D}/{s['id']}/requeue", headers=o),
        success=204,
        open_to=HUMAN_ADMINS,
        extra_keys=(
            "operator key",
            "project lead key",
        ),  # `loop-lead` is seeded with the operator flag (tests/fixtures/seed-world/agents.yaml)
        after=lambda owner, s: _delivery(owner, s)["state"] == "pending",
    ),
    "settle": Route(  # an operator, as `requeue`; without `expect` it counts and changes nothing
        _pending,
        lambda c, o, s: c.post(
            f"{D}/settle",
            json={"recipientId": PROJECT_LEAD, "before": "2026-01-01T00:00:00Z"},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        extra_keys=("operator key", "project lead key"),
        after=lambda owner, s: _delivery(owner, s)["state"] == "pending",
    ),
    "seen": Route(  # the recipient's own delivery: the lead `loop-lead`, or the member lead `plead` on its own
        _seen_states,
        lambda c, o, s: c.post(f"{D}/{s['id']}/seen", headers=o),
        success=204,
        open_to=(),
        keys_caller="project lead",
        extra_keys=("run agent key",),
        people_succeed=False,
        after=lambda owner, s: _delivery(owner, s)["seenAt"] is not None,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_delivery_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


ROUTER_ROUTES = ("claim", "started", "forwarded", "retry-later", "uncertain", "unroutable")


@pytest.mark.parametrize("name", list(ROUTES))
def test_agents_the_route_does_not_admit_are_refused(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """Every agent the route does not name is `forbidden` (403): on the router routes the project's lead, a member lead, the crewhub lead's ordinary key, an
    operator and a project-admin agent; on `requeue` the same and the router; on `seen` the router, the crewhub lead, an operator and a project-admin agent, and
    the lead and the member lead each on the OTHER's delivery. A refusal changes nothing, so one state serves every agent of a route."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        "crewhub lead key": EXTRA_KEYS["crewhub lead key"](real_door, owner, origin),
        "project admin key": EXTRA_KEYS["project admin key"](real_door, owner, origin),
    }
    if name not in OPERATOR_ROUTES:
        identities["operator key"] = EXTRA_KEYS["operator key"](real_door, owner, origin)
    if name not in ROUTER_ROUTES:
        identities["router key"] = EXTRA_KEYS["router key"](real_door, owner, origin)
    if name == "seen":
        states = route.make(real_door, owner, origin, 2)
        identities["project lead"] = real_door.key(PROJECT_LEAD, "lead")
        identities["member lead"] = real_door.key(MEMBER_LEAD, "lead")
        runs = {who: states[0] for who in identities}
        runs["project lead"] = states[1]  # the lead on the member lead's delivery
    else:
        states = route.make(real_door, owner, origin, 1)
        if (
            name not in OPERATOR_ROUTES
        ):  # `loop-lead` carries the operator flag in the seed: it is an operator, and requeues
            identities["project lead"] = real_door.key(PROJECT_LEAD, "lead")
        identities["member lead"] = EXTRA_KEYS["project member lead key"](real_door, owner, origin)
        runs = {who: states[0] for who in identities}
    for who, state in runs.items():
        denied(
            lambda c, s=state: route.send(c, origin, s),
            {who: identities[who]},
            403,
            "forbidden",
            "forbidden",
        )
