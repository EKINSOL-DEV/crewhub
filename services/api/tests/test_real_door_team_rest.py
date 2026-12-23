"""CL-610.9 family (f), part 3 of 3: the TUTORIAL, TEAM, INSTANCE and AGENT-REMOVAL write routes that no door test sent, through the REAL door (`real_door`: nothing
overridden, so AuthGuard and each route's own rule run). Who each route is open to: docs/route-access.txt and the domain rule behind it.

    PUT    /api/team/snapshot, /api/team/inputs, /api/team/runtime   the PROBE agent only (`require_agent_role("probe")`): no person, no other key
    PUT    /api/instance/brand                                       the owner only (`owner_only` for every other person and lead)
    POST   /api/tutorial, POST /api/tutorial/seen, DELETE /api/tutorial   a human admin (`require_admin`); the domain answers for the state
    DELETE /api/agents/{name}                                        the owner, another admin, or the crewhub lead's admin key (for a plain lead that is not itself)

For each route: no credential is 401; every other class (the key classes, a host key, a terminal login, a person who may not) is refused with its real code; the
classes it is open to reach its own answer. The write boundary does not judge these routes (`exempt:system_role`, `exempt:agent_administration`, `person-only`):
one test shows the answers unchanged with it ON, the mode read back first. A write from CrewHub World's own origin is 403 `origin_forbidden`. No secret may appear in
an asserted expression: every request goes into a variable first and an assert reads only the response. Denied cases run first (they change nothing), the success last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from datetime import UTC, datetime

import pytest

from door_checks import credential_classes, denied, error_code
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID

pytestmark = pytest.mark.usefixtures("full_schema")  # a 400 answer asks for the schema

WORLD = "http://127.0.0.1:8777"  # CrewHub World's own origin (CL-494): it may read a person's chat, and write nothing


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """The one app setting of this module's world: the world's origin (the fixture reads this function by name)."""
    return {"world_origin": WORLD}


def _classes(door, owner, *keep):  # type: ignore[no-untyped-def]
    """The credential classes of `credential_classes` except the named ones (the classes a route is open to)."""
    return {k: v for k, v in credential_classes(door, owner).items() if k not in keep}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _agent(owner, o, name):  # type: ignore[no-untyped-def]
    made = owner.post(
        "/api/agents", json={"name": name, "displayName": name, "herdrSession": "door"}, headers=o
    )
    assert made.status_code == 201
    return name


def _team_door(real_door, path, body, bad) -> None:  # type: ignore[no-untyped-def]
    """The probe's own write: no credential 401; a person (the owner too) and every other key class 403 `forbidden` (the host key and the terminal login by their
    own codes); a malformed body from the probe 400; a valid one 204."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    put = lambda c, b=body: c.put(path, json=b, headers=o)
    denied(put, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(put, {"owner": owner, **_classes(door, owner, "probe key")}, 403, {})
    probe = door.key("prb", "probe")
    refused = put(probe, bad)
    assert refused.status_code == 400
    assert error_code(refused) == "validation_error"
    assert put(probe).status_code == 204


def test_the_team_snapshot_is_the_probes_alone(real_door) -> None:  # type: ignore[no-untyped-def]
    _team_door(real_door, "/api/team/snapshot", {"v": 1, "ts": _now(), "sessions": []}, {"v": 2})


def test_the_team_inputs_are_the_probes_alone(real_door) -> None:  # type: ignore[no-untyped-def]
    _team_door(real_door, "/api/team/inputs", {"v": 1, "inputs": []}, {"v": 2})


def test_the_team_runtime_is_the_probes_alone(real_door) -> None:  # type: ignore[no-untyped-def]
    _team_door(real_door, "/api/team/runtime", {"v": 1, "lanes": []}, {"v": 2})


def test_the_instance_brand_is_the_owners(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    name = lambda c, sub="Our crew": c.put(
        "/api/instance/brand", json={"subtitle": sub, "markColour": ""}, headers=o
    )
    denied(name, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    # every other person and a lead's agent key is `owner_only`; the key classes that never reach the domain are `forbidden` first
    denied(
        name,
        {
            "member": door.session("bob", "member"),
            "another admin": door.session("ann", "admin"),
            "lead key": door.key("boss", "lead"),
        },
        403,
        "owner_only",
    )
    denied(
        name,
        {k: v for k, v in _classes(door, owner, "member", "another admin", "lead key").items()},
        403,
        {},
    )
    bad = owner.put(
        "/api/instance/brand", json={"subtitle": "x", "markColour": "not-a-colour"}, headers=o
    )
    assert bad.status_code == 400
    assert error_code(bad) == "validation_error"
    done = name(owner)
    assert done.status_code == 200
    assert done.json()["subtitle"] == "Our crew"


def test_the_tutorial_is_started_by_an_admin_when_its_step_is_ready(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    start = lambda c: c.post("/api/tutorial", headers=o)
    denied(start, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(start, _classes(door, owner, "another admin"), 403, {})  # a member and every key class
    for name, admin in {"owner": owner, "another admin": door.session("ann", "admin")}.items():
        early = start(
            admin
        )  # a human admin reaches the domain, which says the onboarding step is not ready
        assert early.status_code == 409, name
        assert error_code(early) == "step_not_ready", name


def test_the_tutorial_is_marked_seen_and_removed_by_an_admin(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    seen = lambda c: c.post("/api/tutorial/seen", headers=o)
    remove = lambda c: c.delete("/api/tutorial", headers=o)
    refused = _classes(door, owner, "another admin")
    for send in (seen, remove):
        denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
        denied(send, refused, 403, {})
        for name, admin in {"owner": owner, "another admin": door.session("ann", "admin")}.items():
            none = send(admin)  # nothing was started: the domain's own answer
            assert none.status_code == 404, name
            assert error_code(none) == "not_found", name


def test_an_agent_is_removed_by_an_admin_or_the_crewhub_lead(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    for name in ("gone-1", "gone-2", "gone-3", "gone-4"):
        _agent(owner, o, name)
    remove = lambda c, name="gone-1": c.delete(f"/api/agents/{name}", headers=o)
    denied(remove, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(remove, _classes(door, owner, "another admin", "lead admin key"), 403, {})
    assert remove(owner, "gone-1").status_code == 200
    assert remove(door.session("ann", "admin"), "gone-2").status_code == 200
    crewhub_lead = door.key(
        "x", "lead", scope="admin"
    )  # the crewhub lead's admin-scope key: a plain lead that is not itself
    assert remove(crewhub_lead, "gone-3").status_code == 200
    itself = remove(crewhub_lead, "loop-lead")  # only a plain lead that is not itself
    assert itself.status_code == 403
    assert error_code(itself) == "not_your_team"
    protected = remove(owner, "postman")  # the install's router is protected from everyone
    assert protected.status_code == 409
    assert error_code(protected) == "conflict"
    # the destructive targets, as the product decides: an ordinary agent (a lead, a builder) has no removal right at all, not even over itself or over its own
    # builder: the route admits an admin or the crewhub lead only (403 `forbidden`); the install's own lead is refused to the owner too (409 `conflict`)
    lead, builder = door.key("boss", "lead"), door.key("bld", "builder")
    own_builder = _agent(
        owner, o, "worker"
    )  # a builder that IS the lead's own: a member of a project that `boss` leads, set up through the product
    made = owner.post(
        "/api/projects",
        json={"slug": "boss-work", "key": "BW", "name": "Boss work", "leadId": "boss"},
        headers=o,
    )
    assert made.status_code == 201
    assert owner.put(f"/api/agents/{own_builder}/projects/boss-work", headers=o).status_code == 200
    seeded = door.db.query_one("SELECT principal_id FROM agents WHERE is_builder_reader = 1")[
        "principal_id"
    ]  # `door.key(.., "builder")` is the install's shared builder
    refusals = (
        ("an ordinary lead removing its own builder", remove(lead, own_builder), 403, "forbidden"),
        (
            "an ordinary agent (the builder) removing itself",
            remove(builder, seeded),
            403,
            "forbidden",
        ),
        ("an ordinary lead removing itself", remove(lead, "boss"), 403, "forbidden"),
        ("the owner removing the install's lead", remove(owner, "loop-lead"), 409, "conflict"),
    )
    for what, got, status, code in refusals:
        assert got.status_code == status, what
        assert error_code(got) == code, what
    listed = {agent["id"] for agent in owner.get("/api/agents").json()["agents"]}
    assert {
        own_builder,
        seeded,
        "boss",
        "loop-lead",
    } <= listed  # every one of the four targets is still there


def test_in_boundary_mode_on_these_routes_answer_as_before(real_door) -> None:  # type: ignore[no-untyped-def]
    """The routes are `exempt:system_role` (team), `exempt:agent_administration` (brand, agent removal) or `person-only` (tutorial): the write boundary does not judge
    them. With it switched ON (the product's `PUT /api/features/global/agent_write_boundary`, the effective mode read back) the probe still writes (204), an
    ordinary agent is still `forbidden` (never a 404 that was not before), and the crewhub lead's key still removes a plain lead."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    probe, outsider = door.key("prb", "probe"), door.key("boss", "lead")
    crewhub_lead = door.key("x", "lead", scope="admin")
    _agent(owner, o, "gone-on")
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
    assert (
        owner.get("/api/write-boundary/record?days=1").json()["mode"] == "on"
    )  # the effective mode, read back before anything is asserted of it
    assert probe.put("/api/team/inputs", json={"v": 1, "inputs": []}, headers=o).status_code == 204
    team = outsider.put("/api/team/inputs", json={"v": 1, "inputs": []}, headers=o)
    assert team.status_code == 403
    assert error_code(team) == "forbidden"
    brand = outsider.put("/api/instance/brand", json={"subtitle": "x", "markColour": ""}, headers=o)
    assert brand.status_code == 403
    assert error_code(brand) == "owner_only"
    assert crewhub_lead.delete("/api/agents/gone-on", headers=o).status_code == 200


def test_a_write_from_the_worlds_origin_is_refused_for_everyone(real_door) -> None:  # type: ignore[no-untyped-def]
    """CrewHub World's origin may only read (CL-494): a write from it is 403 `origin_forbidden` before any route runs, for a person the route admits too."""
    door, w = real_door, {"origin": WORLD}
    owner = door.session(OWNER_ID, "admin")
    seen = owner.get(
        "/api/dm/threads", headers=w
    )  # the setting is live: the same origin may READ a person's chat
    assert seen.status_code == 200
    writes = (
        ("put", "/api/instance/brand", {"json": {"subtitle": "x", "markColour": ""}}),
        ("post", "/api/tutorial", {}),
        ("post", "/api/tutorial/seen", {}),
        ("delete", "/api/tutorial", {}),
        ("delete", "/api/agents/gone", {}),
    )
    for method, path, kw in writes:
        got = getattr(owner, method)(path, headers=w, **kw)
        assert got.status_code == 403, path
        assert error_code(got) == "origin_forbidden", path
    probe = door.key("prb", "probe")  # an agent key never travels from a page
    for path, body in (
        ("/api/team/snapshot", {"v": 1, "ts": _now(), "sessions": []}),
        ("/api/team/inputs", {"v": 1, "inputs": []}),
        ("/api/team/runtime", {"v": 1, "lanes": []}),
    ):
        got = probe.put(path, json=body, headers=w)
        assert got.status_code == 403, path
        assert error_code(got) == "origin_forbidden", path
