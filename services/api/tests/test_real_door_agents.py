"""CL-610.9 batch 5 (agents): the 18 agent WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and `door_checks`.
One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes, how it is called, who it is open to, what the route's own
codes are for the classes it refuses, and what a success is. `door_checks.check_route` reads it, in the halves `keys`, `refused`, `owner`, `member` and
`another admin`: no credential is 401 `unauthenticated`; every class the route is not open to is 403 with its real code; every class it IS open to gets
the route's own success (or, where success would do heavy or outside work, its FIRST refusal after the door: said per route in `success` and `success_code`).

Who each is open to: the route's dependency in docs/route-access.txt and the domain rule behind it (`agent_admin`, `agents`, `export`, `cutover`). Every
agent is made by the product's `POST /api/agents` (the owner's session); no row is written by SQL. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import os

import pytest

from crewhub_loops.domain import export
from door_checks import Route, check_route, door_cases
from owner_id import OWNER_ID

OWNER_ONLY = {
    "another admin": "owner_only"
}  # a second human admin is refused by the domain: the owner's act
DELEGATED = {
    "lead key": "delegation_invalid",
    "lead admin key": "delegation_invalid",
    **OWNER_ONLY,
}  # an agent needs a delegation the owner clicked
BLANK = dict.fromkeys(export.FILES, "")  # three empty files: a bundle the export takes
CHECKSUMS = dict.fromkeys(export.FILES, "0" * 64)


def _agents(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n plain lead agents made by the product's `POST /api/agents` (the owner's session), with the revision the product answers."""
    states = []
    for i in range(n):
        made = owner.post(
            "/api/agents",
            json={"name": f"w{i}", "displayName": f"W{i}", "herdrSession": "door"},
            headers=o,
        )
        assert made.status_code == 201
        states.append({"name": f"w{i}", "revision": made.json()["agent"]["revision"]})
    return states


def _bots(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n external bots that write, made by the product's `POST /api/agents` (the owner's session)."""
    states = []
    for i in range(n):
        bot = {"name": f"b{i}", "displayName": f"B{i}", "external": True}
        made = owner.post("/api/agents", json=bot, headers=o)
        assert made.status_code == 201, made.text
        states.append({"name": f"b{i}", "revision": made.json()["agent"]["revision"]})
    return states


def _lanes(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n agents with a claude lane, made by the product's `PUT /api/agents/{name}/lane` (what `crewhub agent start` writes)."""
    states = _agents(door, owner, o, n)
    for state in states:
        lane = {
            "session": "door",
            "pane": "door:1",
            "kind": "claude",
            "model": "opus",
            "effort": "high",
            "cwd": f"{os.environ['CHL_AGENT_HOME']}/{state['name']}",
            "accountId": 1,
        }
        made = owner.put(_url(state, "/lane"), json=lane, headers=o)
        assert made.status_code == 200
        state["lane"] = made.json()["revision"]
    return states


def _members(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n agents that are already members of the project `crewhub-loops` (the owner adds them through the product's membership route)."""
    states = _agents(door, owner, o, n)
    for state in states:
        assert (
            owner.put(f"/api/agents/{state['name']}/projects/crewhub-loops", headers=o).status_code
            == 200
        )
    return states


def _bundle(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{"files": BLANK} for _ in range(n)]


def _installed(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n generations, made by the product's `POST /api/agents/export`."""
    states = []
    for _ in range(n):
        made = owner.post("/api/agents/export", json={"files": BLANK}, headers=o)
        assert made.status_code == 200
        states.append({"generation": made.json()["generation"]["id"]})
    return states


def _url(state, tail=""):  # type: ignore[no-untyped-def]
    return f"/api/agents/{state['name']}{tail}"


PNG = (
    b"\x89PNG\r\n\x1a\n" + b"0" * 20
)  # not a picture the upload accepts: the route's first refusal after the door is its media-type check

ROUTES: dict[str, Route] = {
    "create": Route(
        lambda d, ow, o, n: [{"name": f"new{i}"} for i in range(n)],
        lambda c, o, s: c.post(
            "/api/agents",
            json={"name": s["name"], "displayName": "New", "herdrSession": "door"},
            headers=o,
        ),
        success=201,
        codes=DELEGATED,
    ),
    "crewhub-lead": Route(
        lambda d, ow, o, n: _agents(d, ow, o, n),
        lambda c, o, s: c.put(
            "/api/agents/crewhub-lead",
            json={"name": s["name"], "revision": s["revision"]},
            headers=o,
        ),
        codes=OWNER_ONLY,
    ),
    "cutover": Route(  # activation would replace the host's files: only as far as its first refusal (409 "An owner approval is required while files decide")
        lambda d, ow, o, n: [{} for _ in range(n)],
        lambda c, o, s: c.post(
            "/api/agents/cutover",
            json={"approvalId": "0" * 64, "files": BLANK, "pluginText": "", "revision": 0},
            headers=o,
        ),
        success=409,
        success_code="conflict",
        codes=OWNER_ONLY,
    ),
    "cutover-approve": Route(  # an approval is a plan to replace the host's files: only as far as its first refusal (409 "The inventory is already managed")
        lambda d, ow, o, n: [{} for _ in range(n)],
        lambda c, o, s: c.post(
            "/api/agents/cutover/approve",
            json={
                "generation": "g",
                "diffHash": "0" * 64,
                "files": BLANK,
                "pluginText": "",
                "revision": 0,
                "rehearsals": {},
            },
            headers=o,
        ),
        success=409,
        success_code="conflict",
        codes=OWNER_ONLY,
    ),
    "cutover-rollback": Route(  # nothing is active here: the rollback is the route's own no-op (200, authority `files`, no approval)
        lambda d, ow, o, n: [{} for _ in range(n)],
        lambda c, o, s: c.post("/api/agents/cutover/rollback", json={"revision": 0}, headers=o),
        codes=OWNER_ONLY,
    ),
    "export": Route(
        _bundle,
        lambda c, o, s: c.post("/api/agents/export", json={"files": s["files"]}, headers=o),
        open_to=("another admin",),
        extra_keys=(
            "crewhub lead key",
        ),  # the enabled crewhub lead's ordinary key: `export.require_access` admits it
    ),
    "export-diff": Route(
        _bundle,
        lambda c, o, s: c.post("/api/agents/export/diff", json={"files": s["files"]}, headers=o),
        open_to=("another admin",),
        extra_keys=(
            "crewhub lead key",
        ),  # the enabled crewhub lead's ordinary key: `export.require_access` admits it
    ),
    "export-installed": Route(  # installing is the host's act, which a test never does: the route's first refusal after the door (409 "These are not the checksums of this generation")
        _installed,
        lambda c, o, s: c.post(
            f"/api/agents/export/{s['generation']}/installed",
            json={"checksums": CHECKSUMS},
            headers=o,
        ),
        success=409,
        success_code="export_mismatch",
        open_to=("another admin",),
        extra_keys=(
            "crewhub lead key",
        ),  # the enabled crewhub lead's ordinary key: `export.require_access` admits it
    ),
    "patch": Route(
        _agents,
        lambda c, o, s: c.patch(
            _url(s), json={"displayName": "Renamed", "revision": s["revision"]}, headers=o
        ),
        codes=DELEGATED,
    ),
    "coordinator": Route(
        _agents,
        lambda c, o, s: c.put(
            _url(s, "/coordinator"), json={"value": True, "revision": s["revision"]}, headers=o
        ),
        codes=OWNER_ONLY,
    ),
    "operator": Route(
        _agents,
        lambda c, o, s: c.put(
            _url(s, "/operator"), json={"value": True, "revision": s["revision"]}, headers=o
        ),
        codes=OWNER_ONLY,
    ),
    "external-limits": Route(  # less than it had, which every admin may set; more is the owner's (`test_external_limits.py`)
        _bots,
        lambda c, o, s: c.put(
            _url(s, "/external-limits"),
            json={"perHour": 5, "wakes": [], "revision": s["revision"]},
            headers=o,
        ),
        open_to=("another admin",),
    ),
    "image-put": Route(  # a picture is decoded by a worker (a process): only as far as the route's first refusal (415 "Send multipart/form-data with a boundary")
        _agents,
        lambda c, o, s: c.put(
            _url(s, "/image"), content=PNG, headers={**o, "content-type": "image/png"}
        ),
        success=415,
        success_code="unsupported_media_type",
        codes=OWNER_ONLY,
    ),
    "image-delete": Route(
        _agents,
        lambda c, o, s: c.delete(_url(s, "/image"), headers=o),
        success=204,
        codes=OWNER_ONLY,
    ),
    "lane-account": Route(  # a lane with the same account: the route's own no-op (`unchanged`)
        _lanes,
        lambda c, o, s: c.put(
            _url(s, "/lane/account"), json={"accountId": 1, "revision": s["lane"]}, headers=o
        ),
        check=lambda r: r.json()["outcome"] == "unchanged",
        open_to=("another admin",),
        extra_keys=(
            "operator key",
        ),  # an enabled OPERATOR agent (made one by the owner) is admitted too
        codes={"member": "not_your_team", "lead key": "not_your_team"},
    ),
    "lane-model": Route(
        _lanes,
        lambda c, o, s: c.put(
            _url(s, "/lane/model"),
            json={"model": "sonnet", "effort": "low", "revision": s["lane"]},
            headers=o,
        ),
        check=lambda r: r.json()["outcome"] == "changed",
        open_to=("another admin",),
        extra_keys=(
            "operator key",
        ),  # an enabled OPERATOR agent (made one by the owner) is admitted too
        codes={"member": "not_your_team", "lead key": "not_your_team"},
    ),
    "lane-permission-mode": Route(  # the owner's own session only
        _lanes,
        lambda c, o, s: c.put(
            _url(s, "/lane/permission-mode"),
            json={"permissionMode": "bypassPermissions", "revision": s["lane"]},
            headers=o,
        ),
        check=lambda r: r.json()["outcome"] == "changed",
        codes=dict.fromkeys(
            ("lead key", "probe key", "lead admin key", "member", "another admin"), "owner_only"
        ),  # the guard asks for the owner's session first
    ),
    "project-add": Route(
        _agents,
        lambda c, o, s: c.put(_url(s, "/projects/crewhub-loops"), headers=o),
        codes={
            "lead admin key": "delegation_invalid",
            **OWNER_ONLY,
        },  # a lead of agent scope is `forbidden` (admin or the lead's admin key only)
    ),
    "project-remove": Route(  # ending a membership only takes access away: any human admin may
        _members,
        lambda c, o, s: c.delete(_url(s, "/projects/crewhub-loops"), headers=o),
        open_to=("another admin",),
        codes={"lead admin key": "delegation_invalid"},
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_an_agent_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


def test_only_the_owner_gives_an_external_bot_more(real_door) -> None:  # type: ignore[no-untyped-def]
    owner, o = real_door.session(OWNER_ID), {"origin": real_door.state.settings.public_url}
    (bot,), (lead,) = _bots(real_door, owner, o, 1), _agents(real_door, owner, o, 1)

    def give(who, wakes, per_hour):  # type: ignore[no-untyped-def]
        body = {"perHour": per_hour, "wakes": wakes, "revision": bot["revision"]}
        return who.put(_url(bot, "/external-limits"), json=body, headers=o)

    admin = real_door.session("another-admin", "admin")
    for wakes, per_hour in (([lead["name"]], 20), ([], 21), ([lead["name"]], 5)):
        refused = give(admin, wakes, per_hour)
        assert (refused.status_code, refused.json()["error"]["code"]) == (403, "owner_only")
    assert give(real_door.key(bot["name"]), [lead["name"]], 20).status_code == 403
    assert give(owner, [lead["name"]], 60).status_code == 200
    shown = next(a for a in owner.get("/api/agents").json()["agents"] if a["id"] == bot["name"])
    assert shown["externalLimits"] == {"perHour": 60, "wakes": [lead["name"]]}
