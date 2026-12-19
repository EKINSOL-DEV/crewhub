"""CL-853 S3 (§2.4, §2.5): a restricted person (an Intake requester) is refused everything but the restricted allowlist,
before any route runs; a marking and a conversion go through their previews; a restricted person is never promoted.

`real_door`: the real app with its plugins, real session cookies through the real login, nothing overridden. Rule 1 of
the test rules: what a restricted person reaches is what they see, and a marking writes the access data."""

from typing import Any

import pytest
from starlette.requests import Request

from crewhub_loops.api import security
from crewhub_loops.api.declare import access_tables
from crewhub_loops.api.security import iter_api_routes, restricted_refusal
from crewhub_loops.auth.deps import restricted_routes
from crewhub_loops.domain import restriction
from owner_id import OWNER_ID


def _restricted(real_door: Any, person: str) -> Any:
    """The person's own session (signed in BEFORE the marking: the cookie stays valid), then the marking through the
    domain, previewed first, as the route does it."""
    client = real_door.session(person, role="member")
    preview = restriction.preview_marking(real_door.db, person, OWNER_ID, OWNER_ID)
    restriction.mark(
        real_door.db,
        None,
        person,
        actor_id=OWNER_ID,
        owner_user_id=OWNER_ID,
        expected_hash=preview["hash"],
    )
    return client


def _walk_scope(app: Any, method: str, template: str) -> dict[str, Any]:
    """A request for the route, every path parameter filled with one plain value."""
    path = template
    while "{" in path:
        start = path.index("{")
        path = path[:start] + "v1" + path[path.index("}", start) + 1 :]
    return {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "app": app,
        "headers": [],
    }


def test_a_restricted_session_reaches_the_allowlist_only_in_every_class_of_route(
    real_door: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _restricted(real_door, "rina")
    # 1. anonymous routes whose credentials are never resolved: open, and the person is never resolved there
    resolved: list[str] = []
    real_resolve = security.resolve_principal

    def recording(request: Request) -> Any:
        resolved.append(request.url.path)
        return real_resolve(request)

    monkeypatch.setattr(security, "resolve_principal", recording)
    for method, path in sorted(access_tables()["public_never_resolved"]):
        person.request(method, path)
    assert resolved == []
    # 2. an optional-caller route: health on the allowlist, its body cut to the signed-in state
    health = person.get("/api/health")
    assert resolved == ["/api/health"]  # the recorder works: this one is resolved
    assert health.status_code == 200
    body = health.json()
    assert set(body) == {"ok", "version", "checks", "principal"}
    assert body["principal"] == {"id": "rina", "kind": "user", "displayName": "Rina"}
    # 3. authenticated routes: the allowlist answers, a list route is 403, an object route 404, the stream 403
    me = person.get("/api/auth/me").json()["principal"]
    assert (me["id"], me["restricted"]) == ("rina", True)
    answers = {
        path: person.get(path).status_code
        for path in ("/api/projects", "/api/projects/alpha", "/api/events/stream")
    }
    assert answers == {"/api/projects": 403, "/api/projects/alpha": 404, "/api/events/stream": 403}


def test_every_mounted_route_but_the_allowlist_is_refused_to_a_restricted_person(
    real_door: Any,
) -> None:
    """Every mounted route, the plugins' included, through the boundary's own judgement (the function the guard
    calls for a restricted principal): exactly the allowlist passes, an object route is 404, the rest 403."""
    app = real_door.app
    walked: dict[tuple[str, str], int] = {}
    for route in iter_api_routes(app):
        for method in sorted(route.methods or ()):
            refusal = restricted_refusal(_walk_scope(app, method, route.path))
            walked[(method, route.path)] = 0 if refusal is None else refusal.status
    assert any(path.startswith("/api/plugins/") for _, path in walked)
    assert {road for road, status in walked.items() if status == 0} == restricted_routes()
    assert {status for road, status in walked.items() if road not in restricted_routes()} <= {
        403,
        404,
    }
    assert all(status == 404 for (_, path), status in walked.items() if "{" in path)


def test_a_marking_and_a_conversion_go_through_their_previews_and_a_restricted_person_is_never_promoted(
    real_door: Any,
) -> None:
    origin = {"origin": real_door.origin}
    owner = real_door.session(OWNER_ID)
    admin = real_door.session("adam")  # another admin marks: the owner hears of it
    person = real_door.session("rosa", role="member")
    preview = admin.post("/api/users/rosa/restriction/preview", headers=origin)
    assert preview.status_code == 200, preview.json()
    assert preview.json()["state"] == "unseeded" and preview.json()["projects"] == []
    stale = admin.post("/api/users/rosa/restriction", json={"hash": "0" * 64}, headers=origin)
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale")
    assert (
        admin.post(
            "/api/users/rosa/restriction", json={"hash": preview.json()["hash"]}, headers=origin
        ).status_code
        == 200
    )
    assert (
        real_door.services["streams"].generation("rosa") == 1
    )  # her open streams end at the commit
    assert person.get("/api/projects").status_code == 403
    promoted = owner.patch("/api/users/rosa", json={"role": "admin"}, headers=origin)
    assert (promoted.status_code, promoted.json()["error"]["code"]) == (409, "convert_first")
    notices = owner.get(
        "/api/events", params={"notify": "true", "types": "restriction.updated"}
    ).json()["events"]
    assert [(e["payload"]["principalId"], e["notify"]) for e in notices] == [
        ("rosa", "access_restriction")
    ]
    back = admin.post(
        "/api/users/rosa/conversion/preview", json={"roles": []}, headers=origin
    ).json()
    assert all(
        p["visible"] and not p["granting"] for p in back["projects"]
    )  # unseeded: no role written
    assert (
        admin.post(
            "/api/users/rosa/conversion", json={"roles": [], "hash": back["hash"]}, headers=origin
        ).status_code
        == 200
    )
    assert person.get("/api/projects").status_code == 200
    # created restricted, in the account's own transaction
    made = admin.post(
        "/api/users",
        json={"id": "rita", "displayName": "Rita", "role": "member", "restricted": True},
        headers=origin,
    )
    assert (made.status_code, made.json()["user"]["restricted"]) == (201, True)
    assert (
        admin.post("/api/users/adam/restriction/preview", headers=origin).status_code == 403
    )  # never themselves
    assert (
        admin.post(f"/api/users/{OWNER_ID}/restriction/preview", headers=origin).status_code == 409
    )  # nor an admin
