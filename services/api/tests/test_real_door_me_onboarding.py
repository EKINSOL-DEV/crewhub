"""CL-610.9 (me and onboarding): the 9 WRITE routes of `/api/me/*` and `/api/onboarding/*` that no test sent through the real door, with `real_door` (nothing
overridden) and `door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (no SQL row), how it is called, who it is
open to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member` and
`another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to gets the route's own
success, each on a state of its own.

Who each is open to (docs/route-access.txt: the guard lines and the write boundary `person-only`, and the domain behind them):
- `PATCH /me/notifications`, `PUT /me/sidebar`, `PUT /me/activity-seen`, `PUT /me/panels/{panel}`: any signed-in PERSON (`require_human`: a member too), on
  THEIR OWN row. Every agent key is refused (`forbidden`): an agent has no settings of this kind.
- `PUT /me/bubbles`: a human ADMIN (`require_admin` in the route, `require_human_admin` in the domain), on their own row; a member is `forbidden`.
- `POST /onboarding/dismiss`, `/restart` and `PUT /onboarding/steps/{step}`: a human ADMIN, the owner or another admin (the wizard is the install's, not a person's).
- `PUT /onboarding/dispatch`: the OWNER only. The route guard is `require_admin`, and the DOMAIN narrows it: another admin gets 403 `owner_only`, a member
  `forbidden` at the guard. Opening dispatch needs the Inbox's lead ready (a live key its own request has used): the state makes that through the product.

`test_a_persons_write_lands_on_their_own_row_only` shows, for each `/me` route, that a write changes the CALLER's view and nobody else's (the owner, a member and
another admin each write in turn; the others' views are read before and after). State is made by the product (a project for the sidebar, an event for the activity
marker, the Inbox lead's key made and used for the dispatch). The shared door guard (`_door_guard`) and the live-path guard apply by themselves. No secret is in an
asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import pytest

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
ANY_PERSON = ("member", "another admin")
ME = "/api/me"
ONBOARDING = "/api/onboarding"
PANEL = "ticket.props"  # one of the core cards (`domain/panels.CORE_PANELS`)


def _nothing(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


def _project_id(owner) -> str:  # type: ignore[no-untyped-def]
    return str(owner.get("/api/projects/crewhub-loops").json()["project"]["id"])


def _projects(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n states for the sidebar: the seeded project's id, as the product shows it."""
    return [{"project": _project_id(owner)} for _ in range(n)]


def _events(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n states for the activity marker: a ticket made by the product, so the feed has an event, and the latest event's seq as the product's own feed says it
    (`GET /api/activity`, newest first; CL-638: not a `SELECT MAX(seq)` on the table)."""
    new_ticket(owner, o, "Something happened")
    feed = owner.get("/api/activity", params={"limit": 1})
    assert feed.status_code == 200, feed.status_code
    (latest,) = feed.json()["items"]
    assert latest["seq"] > 0
    return [{"seq": int(latest["seq"])} for _ in range(n)]


def _lead_ready(door, owner, o, n):  # type: ignore[no-untyped-def]
    """Dispatch can be opened once the Inbox's lead has a live agent key that its own request has used: the key is made as the product makes one and used once
    (`GET /api/agents/me/queue`, the server stamps the use); `unitsConfirmed` in the call stands in for the team probe's snapshot."""
    lead = owner.get("/api/projects/inbox").json()["project"]["lead"]["id"]
    key = door.key(lead, "lead")
    assert key.get("/api/agents/me/queue").status_code == 200
    return [{} for _ in range(n)]


def _step_state(owner, step: str) -> str:  # type: ignore[no-untyped-def]
    steps = owner.get(ONBOARDING).json()["steps"]
    return str(next(s["state"] for s in steps if s["step"] == step))


def _route(send, make=_nothing, open_to=HUMAN_ADMINS, **more) -> Route:  # type: ignore[no-untyped-def]
    return Route(make, send, open_to=open_to, **more)


def _put(path: str, body, make=_nothing, open_to=ANY_PERSON, **more) -> Route:  # type: ignore[no-untyped-def]
    """A route that is a PUT of a body that may name a piece of the state (`s`): `body` is a dict or a function of that state."""
    return _route(
        lambda c, o, s: c.put(path, json=body(s) if callable(body) else body, headers=o),
        make,
        open_to,
        **more,
    )


ROUTES: dict[str, Route] = {
    "notifications": _route(
        lambda c, o, s: c.patch(
            f"{ME}/notifications", json={"types": {"new_ticket": False}}, headers=o
        ),
        open_to=ANY_PERSON,
    ),
    "sidebar": _put(
        f"{ME}/sidebar",
        lambda s: {"items": [{"projectId": s["project"], "favorite": True}]},
        _projects,
    ),
    "activity-seen": _put(
        f"{ME}/activity-seen",
        lambda s: {"seq": s["seq"]},
        _events,
        check=lambda response: response.json()["seq"] > 0,
    ),
    "panel": _put(f"{ME}/panels/{PANEL}", {"folded": True}),
    "bubbles": _put(
        f"{ME}/bubbles", {"pinnedAgentIds": [PROJECT_LEAD]}, open_to=HUMAN_ADMINS
    ),  # an admin's: a member is refused at the guard
    # the wizard is the install's: a human admin
    **{
        f"onboarding-{act}": _route(
            lambda c, o, s, act=act: c.post(f"{ONBOARDING}/{act}", headers=o)
        )
        for act in ("dismiss", "restart")
    },
    "onboarding-step": _put(  # `skipped` is always allowed (`done` needs the facts ready)
        f"{ONBOARDING}/steps/tools",
        {"state": "skipped"},
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: _step_state(owner, "tools") == "skipped",
    ),
    "onboarding-dispatch": _put(  # the OWNER only: the guard lets any admin in, the domain says `owner_only`
        f"{ONBOARDING}/dispatch",
        {"enabled": True, "unitsConfirmed": True},
        _lead_ready,
        open_to=(),
        codes={"another admin": "owner_only"},
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_me_or_onboarding_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


@pytest.mark.parametrize("name", list(ROUTES))
def test_no_agent_key_is_given_a_row_of_its_own(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """What an agent gets: nothing. These are people's settings and the install's wizard; the project's lead (`loop-lead`, an operator by seed), the crewhub lead's
    ordinary key, an operator and an agent holding the project-administration right are each `forbidden` (403), not given a row of their own."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    kinds = ("crewhub lead key", "operator key", "project admin key", "project lead key")
    identities = {who: EXTRA_KEYS[who](real_door, owner, origin) for who in kinds}
    for (who, client), state in zip(
        identities.items(), route.make(real_door, owner, origin, len(kinds)), strict=True
    ):
        denied(
            lambda c, s=state: route.send(c, origin, s),
            {who: client},
            403,
            "forbidden",
            "forbidden",
        )


# -- a write lands on the CALLER's row only -------------------------------------------------------------------------------------------------------------
# What a person reads back after the write of the same name (a comparable view of THEIR row).
READS = {
    "notifications": lambda c: c.get(f"{ME}/notifications").json()["types"]["new_ticket"],
    "sidebar": lambda c: c.get(f"{ME}/sidebar").json(),
    "activity-seen": lambda c: c.get("/api/auth/me").json()["principal"]["activitySeenSeq"],
    "panel": lambda c: c.get(f"{ME}/panels").json(),
    "bubbles": lambda c: c.get(f"{ME}/bubbles").json(),
}


@pytest.mark.parametrize("name", list(READS))
def test_a_persons_write_lands_on_their_own_row_only(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The owner, another admin and (where the route is theirs) a member each write in turn, with the SAME call the door table sends: the writer's own view
    changes, and every other person's view, read before and after, is exactly what it was."""
    route, read = ROUTES[name], READS[name]
    owner, origin, _ = half_door(real_door, "owner")
    people = {"owner": owner, "another admin": real_door.session("ann", "admin")}
    if "member" in route.open_to:
        people["member"] = real_door.session("bob", "member")
    [state] = route.make(real_door, owner, origin, 1)
    for writer in people:
        before = {who: read(c) for who, c in people.items()}
        assert route.send(people[writer], origin, state).status_code == 200, writer
        after = {who: read(c) for who, c in people.items()}
        assert after[writer] != before[writer], writer  # their own row moved
        others = [who for who in people if who != writer]
        assert [after[who] for who in others] == [before[who] for who in others], writer
