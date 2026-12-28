"""CL-853 S3 (§2.4, §2.5): a restricted person (an Intake requester) is refused everything but the restricted allowlist,
before any route runs; a marking and a conversion go through their previews; a restricted person is never promoted.

`real_door`: the real app with its plugins, real session cookies through the real login, nothing overridden. Rule 1 of
the test rules: what a restricted person reaches is what they see, and a marking writes the access data."""

from typing import Any

import pytest
from starlette.requests import Request

from crewhub_loops.api import security
from crewhub_loops.api import stream as stream_module
from crewhub_loops.api.declare import access_tables
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import events as events_router
from crewhub_loops.domain import restriction
from crewhub_loops.domain.deliveries import claim_notification
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID

pytestmark = pytest.mark.usefixtures("full_schema")  # a 400 answer asks for the schema


def _mark(real_door: Any, person: str, *, kick: bool = True) -> None:
    """The marking through the domain, previewed first, as the route does it; `kick`: the route's
    `after_commit` (the person's open streams end)."""
    preview = restriction.preview_marking(real_door.db, person, OWNER_ID, OWNER_ID)
    limiter = real_door.services.get("streams")
    restriction.mark(
        real_door.db,
        real_door.state.bus,  # as the route: the commit wakes the open streams
        person,
        actor_id=OWNER_ID,
        owner_user_id=OWNER_ID,
        expected_hash=preview["hash"],
        after_commit=(lambda: limiter.kick(person)) if kick and limiter is not None else None,
    )


def _restricted(real_door: Any, person: str) -> Any:
    """The person's own session (signed in BEFORE the marking: the cookie stays valid), then the marking."""
    client = real_door.session(person, role="member")
    _mark(real_door, person)
    return client


def _marked_at_the_first_page(
    real_door: Any, monkeypatch: pytest.MonkeyPatch, person: str, *, kick: bool
) -> None:
    """The stream's first page query marks the person (while the stream is open)."""
    real_page = stream_module._page
    done: list[bool] = []

    def page(*args: Any) -> Any:
        if not done:
            done.append(True)
            _mark(real_door, person, kick=kick)
        return real_page(*args)

    monkeypatch.setattr(stream_module, "_page", page)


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


def test_a_marking_and_a_conversion_go_through_their_previews_and_a_restricted_person_is_never_promoted(
    real_door: Any,
) -> None:
    origin = {"origin": real_door.origin}
    owner = real_door.session(OWNER_ID)
    admin = real_door.session("adam")  # another admin marks: the owner hears of it
    person = real_door.session("rosa", role="member")
    preview = admin.post("/api/users/rosa/restriction/preview", headers=origin)
    assert preview.status_code == 200, preview.json()
    assert preview.json()["state"] == "active"
    assert {
        (p["slug"], e["role"], e["source"]) for p in preview.json()["projects"] for e in p["ending"]
    } == {  # what rosa has as a person, and loses
        (p["slug"], role, "standard")
        for p in real_door.db.query("SELECT slug FROM projects")
        for role in ("contributor", "planner", "reviewer")
    }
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
    assert all(p["visible"] and not p["granting"] for p in back["projects"])  # none was chosen
    assert (
        admin.post(
            "/api/users/rosa/conversion", json={"roles": [], "hash": back["hash"]}, headers=origin
        ).status_code
        == 200
    )
    assert person.get("/api/projects").status_code == 200
    # a whole cycle later the first conversion's confirmation is refused: the same preview body, another restriction
    again = admin.post("/api/users/rosa/restriction/preview", headers=origin).json()
    assert (
        admin.post(
            "/api/users/rosa/restriction", json={"hash": again["hash"]}, headers=origin
        ).status_code
        == 200
    )
    old = admin.post(
        "/api/users/rosa/conversion", json={"roles": [], "hash": back["hash"]}, headers=origin
    )
    assert (old.status_code, old.json()["error"]["code"]) == (409, "stale")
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


@pytest.mark.parametrize("kick", [True, False], ids=["the kick", "the revalidation"])
def test_an_open_stream_ends_when_its_person_is_marked(
    real_door: Any, monkeypatch: pytest.MonkeyPatch, kick: bool
) -> None:
    """The stream ends at the marking's kick; a marking without a kick is caught by the revalidation, which compares
    `restricted`. The test records WHY the stream ended (the route's own `ended` and `revalidate`, watched), never the
    clock: a broken kick or revalidation ends the stream only at its age limit (two seconds here), with no reason recorded."""
    who = f"sk{int(kick)}"
    person = real_door.session(who, role="member")
    revalidate = (
        60.0 if kick else 0.0
    )  # the kick needs no revalidation; without it, revalidate at every check
    monkeypatch.setattr(
        stream_module, "TIMING", stream_module.Timing(max_age=2.0, revalidate=revalidate)
    )
    _marked_at_the_first_page(real_door, monkeypatch, who, kick=kick)
    reasons: list[str] = []
    real_stream = events_router.stream_events

    def watched(*args: Any, ended: Any = None, revalidate: Any = None, **kwargs: Any) -> Any:
        def kicked() -> bool:
            if ended():
                reasons.append("kicked")
                return True
            return False

        def checked() -> None:
            try:
                revalidate()
            except ApiError as refused:
                reasons.append(f"revalidation: {refused.code}")
                raise

        return real_stream(*args, ended=kicked, revalidate=checked, **kwargs)

    monkeypatch.setattr(events_router, "stream_events", watched)
    answer = person.get("/api/events/stream", params={"after": 0})
    assert answer.status_code == 200
    assert reasons == (["kicked"] if kick else ["revalidation: unauthenticated"])


def test_a_marking_while_the_stream_is_set_up_refuses_the_stream(
    real_door: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marking that commits between the boundary's judgement and the stream's admission (here: during the seed
    query of a live stream) is seen before the stream is admitted."""
    person = real_door.session("sally", role="member")
    real_tail = events_router.visible_tail

    def tail(*args: Any, **kwargs: Any) -> Any:
        _mark(real_door, "sally")
        return real_tail(*args, **kwargs)

    monkeypatch.setattr(events_router, "visible_tail", tail)
    monkeypatch.setattr(stream_module, "TIMING", stream_module.Timing(max_age=5.0))
    answer = person.get("/api/events/stream")
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "forbidden")


def test_a_queued_notification_to_a_person_marked_since_is_dropped(real_door: Any) -> None:
    real_door.session("nell", role="member")
    with real_door.db.write() as conn:
        conn.execute(
            "INSERT INTO notifications (id, recipient_id, code, created_at, subject, dedupe_key)"
            " VALUES ('nt-1', 'nell', 'note', 't', 'a notice', 'k:nt-1')"
        )
    _mark(real_door, "nell")
    with pytest.raises(ApiError) as refused:
        claim_notification(real_door.db, "nt-1")
    assert "restricted" in refused.value.message
    assert real_door.db.query_one("SELECT 1 FROM notifications WHERE id = 'nt-1'") is None


def test_restriction_previews_show_the_current_name_and_disabled_state(real_door: Any) -> None:
    origin = {"origin": real_door.origin}
    admin = real_door.session(OWNER_ID)
    real_door.session("rosa", role="member")
    path = "/api/users/rosa"
    first = admin.post(f"{path}/restriction/preview", headers=origin).json()
    assert first["disabled"] is False
    changed = admin.patch(path, json={"displayName": "Rosa P.", "disabled": True}, headers=origin)
    assert changed.status_code == 200
    stale = admin.post(f"{path}/restriction", json={"hash": first["hash"]}, headers=origin)
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale")
    fresh = admin.post(f"{path}/restriction/preview", headers=origin).json()
    assert (fresh["displayName"], fresh["disabled"]) == ("Rosa P.", True)
    assert (
        admin.post(f"{path}/restriction", json={"hash": fresh["hash"]}, headers=origin).status_code
        == 200
    )
    back = admin.post(f"{path}/conversion/preview", json={"roles": []}, headers=origin).json()
    assert (back["displayName"], back["disabled"]) == ("Rosa P.", True)
    assert (
        admin.post(
            f"{path}/conversion", json={"roles": [], "hash": back["hash"]}, headers=origin
        ).status_code
        == 200
    )
    again = admin.post(f"{path}/restriction/preview", headers=origin).json()
    assert again["disabled"] is True
