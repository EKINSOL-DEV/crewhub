"""CL-610.9 family (e): the DM, notification, quick-ask, start, remote-session and assistant WRITE routes that no door test sent (the family has 17 write routes; 9 were unsent, and all 9 are here; DM send and start-request already had a door request as the setup of another test, and are judged here too), through the REAL door (`real_door`:
nothing overridden, so AuthGuard and each route's own dependency run). Who each route is open to: docs/route-access.txt and the router files.

    POST /api/quick-ask                              a person (`require_human`)
    POST /api/remotes                                the owner (another admin `owner_only`; the crewhub lead's admin key needs a delegation)
    PUT  /api/assistant                              the owner (`owner_only` for another admin)
    POST /api/dm/threads/{agent}/messages            a human admin, to an enabled lead
    PUT  /api/dm/threads/{agent}/read                a human admin
    POST /api/dm/messages/{id}/reply                 the thread's own agent key
    POST /api/dm/terminal-wait                       an enabled agent of a project (its own key)
    POST /api/agents/{name}/start-request            the owner (`owner_only`)
    POST /api/projects/{slug}/start/clone            the owner's own signed-in session, from the web app (an Origin)
    POST /api/notifications/{id}/claim and /sent     the router agent only (`postman`)

For each route: no credential is 401; every other class (the key classes, a person of each role, a host key, a terminal login) is refused with its real code; the
class(es) it is open to reach the route's own answer. No secret may appear in an asserted expression: every request goes into a variable first and an assert reads only
the response. Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from door_checks import credential_classes, denied, error_code
from owner_id import OWNER_ID

WORLD = "http://127.0.0.1:8777"  # CrewHub World's own origin (CL-494): it may read a person's chat, and write nothing


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """The one app setting of this module's world: the world's origin (the fixture reads this function by name)."""
    return {"world_origin": WORLD}


# `require_owner_session` says `owner_only` to everyone it judges; the key classes that never reach it (an agent that is not a lead or a probe) are `forbidden` first
GUARD_FORBIDS = {
    "builder key": "forbidden",
    "gate-sync key": "forbidden",
    "reader key": "forbidden",
    "viewer key": "forbidden",
}


def _classes(door, owner, *keep):  # type: ignore[no-untyped-def]
    """The credential classes of `credential_classes` except the named ones (the classes a route is open to)."""
    return {k: v for k, v in credential_classes(door, owner).items() if k not in keep}


def test_quick_ask_is_a_persons(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    ask = lambda c: c.post(
        "/api/quick-ask", json={"text": "What is next?", "target": "inbox"}, headers=o
    )
    refused = _classes(door, owner, "member", "another admin")
    denied(ask, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(ask, refused, 403, {})
    for name, client in {
        "owner": owner,
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
    }.items():
        done = ask(client)
        assert done.status_code == 201, name
        assert done.json()["ticket"]["kind"] == "question", name


def test_the_assistant_is_chosen_by_the_owner(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    put = lambda c: c.put("/api/assistant", json={"agentId": None}, headers=o)
    denied(put, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(put, _classes(door, owner, "another admin"), 403, {})
    other = put(door.session("ann", "admin"))
    assert other.status_code == 403
    assert error_code(other) == "owner_only"
    done = put(owner)
    assert done.status_code == 200


def test_the_dm_routes_of_a_person_and_of_the_thread_agent(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    door.key(
        "x", "lead", scope="admin"
    )  # makes the seeded crewhub lead `loop-lead` where the world lacks it
    lead = door.key("loop-lead", "lead")
    send = lambda c: c.post(
        "/api/dm/threads/loop-lead/messages",
        json={"clientId": "door-1", "bodyMarkdown": "hello"},
        headers=o,
    )
    agents = _classes(door, owner, "another admin")  # a human admin may write to the lead's thread
    denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(send, agents, 403, {})
    sent = send(owner)
    assert sent.status_code == 200
    message = sent.json()["message"]["id"]
    ann = door.session("ann", "admin")  # every human admin may write to a lead's thread
    by_another = ann.post(
        "/api/dm/threads/loop-lead/messages",
        json={"clientId": "door-ann", "bodyMarkdown": "hi"},
        headers=o,
    )
    assert by_another.status_code == 200
    read = lambda c: c.put(
        "/api/dm/threads/loop-lead/read", json={"lastReadMessageId": message}, headers=o
    )
    denied(read, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(read, agents, 403, {})
    marked = read(owner)
    assert marked.status_code == 204
    marked_by_another = read(
        door.session("ann", "admin")
    )  # every human admin marks their own cursor
    assert marked_by_another.status_code == 204
    reply = lambda c: c.post(
        f"/api/dm/messages/{message}/reply",
        json={"clientId": "door-2", "bodyMarkdown": "answer"},
        headers=o,
    )
    denied(reply, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        reply,
        {
            "owner": owner,
            "another admin": door.session("ann", "admin"),
            **{k: v for k, v in agents.items() if k != "lead admin key"},
        },
        403,
        {},
    )
    answered = reply(lead)  # the thread's own agent, by its agent-scope key
    assert answered.status_code == 200
    again = reply(
        agents["lead admin key"]
    )  # the same agent by its admin-scope key (a lead's key of another scope is the same agent)
    assert again.status_code == 200


def test_terminal_wait_is_an_enabled_project_agents_own(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    wait = lambda c: c.post("/api/dm/terminal-wait", json={}, headers=o)
    denied(wait, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        wait, {"owner": owner, **_classes(door, owner, "lead key")}, 403, {}
    )  # a person, the admin-scope key of a lead, a builder, a reader, a viewer, a probe, a host key, a login
    done = wait(
        door.key("boss", "lead")
    )  # an enabled agent of a project, by its own agent-scope key
    assert done.status_code == 201
    again = wait(door.key("boss", "lead"))  # asking again at once is held back
    assert again.status_code == 429
    assert error_code(again) == "too_many_attempts"


def test_a_lead_start_is_asked_by_the_owner(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    door.make_agent("alpha", "lead")
    ask = lambda c: c.post("/api/agents/alpha/start-request", headers=o)
    denied(ask, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(ask, _classes(door, owner, "another admin", "member"), 403, {})
    denied(
        ask,
        {"another admin": door.session("ann", "admin"), "member": door.session("bob", "member")},
        403,
        "owner_only",
    )
    done = ask(owner)
    assert done.status_code == 202


def test_clone_now_is_the_owners_own_click(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    clone = lambda c, h=o: c.post("/api/projects/crewhub-loops/start/clone", headers=h)
    denied(clone, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        clone,
        {
            **_classes(door, owner),
            "another admin": door.session("ann", "admin"),
            "member": door.session("bob", "member"),
        },
        403,
        GUARD_FORBIDS,
        "owner_only",
    )
    noclick = clone(owner, {})
    assert noclick.status_code == 403
    assert error_code(noclick) == "origin_required"
    refused = clone(owner)  # the click: the project has no start to clone
    assert refused.status_code == 404  # the project has no start to clone
    assert error_code(refused) == "not_found"


def test_the_notification_routes_are_the_routers(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    claim = lambda c: c.post("/api/notifications/nt_0/claim", headers=o)
    sent = lambda c: c.post(
        "/api/notifications/nt_0/sent", json={"outcome": "sent", "claimId": "x"}, headers=o
    )
    classes = {"owner": owner, "member": door.session("bob", "member"), **_classes(door, owner)}
    for send in (claim, sent):
        denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
        denied(send, classes, 403, {})
    router = door.key("postman", "lead")
    unknown = claim(
        router
    )  # the router is admitted: its own answer for a notification that does not exist
    assert unknown.status_code == 404
    assert error_code(unknown) == "not_found"
    told = sent(router)
    assert told.status_code == 404, told.status_code
    assert error_code(told) == "not_found"


def test_a_write_from_the_worlds_origin_is_refused_for_everyone(real_door) -> None:  # type: ignore[no-untyped-def]
    """CrewHub World's origin may only read (CL-494): a write from it is 403 `origin_forbidden` before any route runs, for a person the route admits too."""
    door, w = real_door, {"origin": WORLD}
    owner = door.session(OWNER_ID, "admin")
    door.key("x", "lead", scope="admin")
    read = owner.get(
        "/api/dm/threads", headers=w
    )  # the setting is live: the same origin may READ a person's chat
    assert read.status_code == 200
    writes = (
        ("post", "/api/quick-ask", {"text": "x", "target": "inbox"}),
        ("put", "/api/assistant", {"agentId": None}),
        ("post", "/api/dm/threads/loop-lead/messages", {"clientId": "w-1", "bodyMarkdown": "hi"}),
        ("put", "/api/dm/threads/loop-lead/read", {"lastReadMessageId": "dm_0"}),
        ("post", "/api/agents/loop-lead/start-request", None),
        ("post", "/api/projects/crewhub-loops/start/clone", None),
        ("post", "/api/remotes", {"hostId": "hs_0", "alias": "a", "session": "s", "label": "l"}),
    )
    for method, path, body in writes:
        got = getattr(owner, method)(path, json=body, headers=w)
        assert got.status_code == 403, path
        assert error_code(got) == "origin_forbidden", path
    for _method, path, body in (
        ("post", "/api/dm/terminal-wait", {}),
        ("post", "/api/dm/messages/dm_0/reply", {"clientId": "w-2", "bodyMarkdown": "x"}),
        ("post", "/api/notifications/nt_0/claim", None),
        ("post", "/api/notifications/nt_0/sent", {"outcome": "sent", "claimId": "x"}),
    ):
        got = door.key("boss", "lead").post(
            path, json=body, headers=w
        )  # an agent key never travels from a page
        assert got.status_code == 403, path
        assert error_code(got) == "origin_forbidden", path
