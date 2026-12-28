"""CL-610.9 family (f), part 1 of 3: the TICKET and COMMENT write routes that no door test sent, through the REAL door (`real_door`: nothing overridden, so
AuthGuard, the write boundary and each route's own rule run). Who each route is open to: docs/route-access.txt and the domain rule behind it.

    PATCH  /api/tickets/{ref}               a person of any role; an agent key only on a ticket it is on (the write boundary is in `log` mode here)
    POST   /api/tickets/{ref}/comments      a person of any role, and a lead agent's key
    POST   /api/tickets/{ref}/progress      a LEAD agent's key only (`require_agent_role("lead")`)
    PATCH  /api/comments/{id}               the author only
    DELETE /api/comments/{id}               the author, or an admin

The write boundary is judged in both modes: `log` (the world's default: an agent passes where the domain lets it) and `on` (an agent with no standing is 404 `not_found`; the
standing agents pass, the comment roads also for the agent a ticket waits on and one mentioned on it). For each route: no credential is 401; every other class (the key classes, a host key, a terminal login, a person who may not) is refused with its real code; the
classes it is open to reach its own answer. A write from CrewHub World's own origin is 403 `origin_forbidden`. No secret may appear in an asserted expression: every
request goes into a variable first and an assert reads only the response. Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from door_checks import (
    EXTRA_KEYS,
    PROJECT_LEAD,
    credential_classes,
    denied,
    error_code,
    member_key,
    new_ticket,
    refetch,
)
from owner_id import OWNER_ID

WORLD = "http://127.0.0.1:8777"  # CrewHub World's own origin (CL-494): it may read a person's chat, and write nothing


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """The one app setting of this module's world: the world's origin (the fixture reads this function by name)."""
    return {"world_origin": WORLD}


def _classes(door, owner, *keep):  # type: ignore[no-untyped-def]
    """The credential classes of `credential_classes` except the named ones (the classes a route is open to)."""
    return {k: v for k, v in credential_classes(door, owner).items() if k not in keep}


def _comment(person, o, ticket, text="mine"):  # type: ignore[no-untyped-def]
    made = person.post(
        f"/api/tickets/{ticket['key']}/comments", json={"bodyMarkdown": text}, headers=o
    )
    assert made.status_code == 201
    return str(made.json()["comment"]["id"])


def test_a_ticket_is_edited_by_a_person_and_by_an_agent_only_on_its_own(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    ticket = new_ticket(owner, o, "Edit me")
    patch = lambda c, t=ticket: c.patch(
        f"/api/tickets/{t['key']}", json={"version": t["version"], "title": "New"}, headers=o
    )
    denied(patch, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        patch, _classes(door, owner, "member", "another admin"), 403, {}
    )  # every key class, a lead's too, on a ticket that is not its own
    own = door.key("boss", "lead")
    own_ticket = new_ticket(owner, o, "Boss's own", assigneeId="boss")
    by_agent = patch(own, own_ticket)  # the same agent key on a ticket assigned to it
    assert by_agent.status_code == 200
    for name, person in {
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
    }.items():
        t = new_ticket(owner, o, f"By {name}")
        done = patch(person, t)
        assert done.status_code == 200, name
        assert done.json()["ticket"]["title"] == "New", name
    stale = patch(
        owner
    )  # the version the ticket was read at is still current for the owner: the first write
    assert stale.status_code == 200
    again = patch(owner)  # and no longer after it
    assert again.status_code == 409
    assert error_code(again) == "version_conflict"


def test_a_comment_is_written_by_a_person_or_a_lead_agent(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    ticket = new_ticket(owner, o, "Talk")
    write = lambda c: c.post(
        f"/api/tickets/{ticket['key']}/comments", json={"bodyMarkdown": "hello"}, headers=o
    )
    denied(write, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(write, _classes(door, owner, "member", "another admin", "lead key"), 403, {})
    for name, client in {
        "owner": owner,
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "lead key": door.key("boss", "lead"),
    }.items():
        done = write(client)
        assert done.status_code == 201, name


def test_progress_is_a_lead_agents_alone(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    lead = door.key("boss", "lead")  # the agent exists before a ticket is assigned to it
    ticket = new_ticket(owner, o, "Moving", assigneeId="boss")
    note = lambda c: c.post(
        f"/api/tickets/{ticket['key']}/progress", json={"text": "Halfway there"}, headers=o
    )
    denied(note, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        note, {"owner": owner, **_classes(door, owner, "lead key")}, 403, {}
    )  # a person, the owner too, is not a lead agent
    done = note(lead)
    assert done.status_code == 201
    same = note(lead)  # the same line again is answered with the entry it already is
    assert same.status_code == 200


def test_a_comment_is_edited_by_its_author_alone(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    ticket = new_ticket(owner, o, "Edits")
    comment = _comment(owner, o, ticket)
    edit = lambda c, cid=comment: c.patch(
        f"/api/comments/{cid}", json={"bodyMarkdown": "edited"}, headers=o
    )
    denied(edit, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        edit, _classes(door, owner), 403, {}
    )  # not the author: another admin, a member, every key class
    lead, member = door.key("boss", "lead"), door.session("bob", "member")
    for name, client in {"owner": owner, "member": member, "lead key": lead}.items():
        mine = _comment(
            client, o, ticket, f"by {name}"
        )  # each author edits their own, and only their own
        done = edit(client, mine)
        assert done.status_code == 200, name
        assert done.json()["comment"]["body"], name
    assert edit(owner).status_code == 200


def test_a_comment_is_deleted_by_its_author_or_an_admin(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    ticket = new_ticket(owner, o, "Deletes")
    comment = _comment(owner, o, ticket)
    remove = lambda c, cid=comment: c.delete(f"/api/comments/{cid}", headers=o)
    denied(remove, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(
        remove, _classes(door, owner, "another admin"), 403, {}
    )  # a member and every key class are neither the author nor an admin
    member = door.session("bob", "member")
    mine = _comment(member, o, ticket, "member's own")
    own = remove(member, mine)  # a member deletes their own comment
    assert own.status_code == 204
    by_admin = remove(door.session("ann", "admin"))  # an admin deletes another person's comment
    assert by_admin.status_code == 204
    again = remove(owner)  # a repeat is a no-op
    assert again.status_code == 204


def _boundary_on(owner, o):  # type: ignore[no-untyped-def]
    """The write boundary switched `on` by the owner through the product's own feature switch (`PUT /api/features/global/agent_write_boundary`)."""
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


def test_in_boundary_mode_on_an_outsider_agent_is_told_why(real_door) -> None:  # type: ignore[no-untyped-def]
    """docs/route-access.txt: all five routes are `covered:ticket` (the comment roads `+comment-road`). With the boundary ON an agent with no standing on the
    ticket, in another project than the ticket's, is refused before the route's own rules, and told why (404 `not_a_member`): it can read the ticket with the same key."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    outsider = door.key("boss", "lead")
    ticket = new_ticket(owner, o, "Theirs")
    comment = _comment(owner, o, ticket)
    _boundary_on(owner, o)
    calls = (
        ("patch", f"/api/tickets/{ticket['key']}", {"version": ticket["version"], "title": "x"}),
        ("post", f"/api/tickets/{ticket['key']}/comments", {"bodyMarkdown": "x"}),
        ("post", f"/api/tickets/{ticket['key']}/progress", {"text": "x"}),
        ("patch", f"/api/comments/{comment}", {"bodyMarkdown": "x"}),
        ("delete", f"/api/comments/{comment}", None),
    )
    for method, path, body in calls:
        got = getattr(outsider, method)(
            path, **({"json": body} if body is not None else {}), headers=o
        )
        assert got.status_code == 404, path
        assert error_code(got) == "not_a_member", path


def test_in_boundary_mode_on_the_agents_with_standing_pass_the_boundary(real_door) -> None:  # type: ignore[no-untyped-def]
    """The project's own lead, an ordinary MEMBER agent (made a member through the product's `PUT /api/agents/{name}/projects/{slug}`) and an OPERATOR pass the
    boundary on these routes; where the domain asks for more than standing it answers itself: a member agent may comment, but not change the title (403
    `forbidden`, "write a comment instead"), and is not the author of another's comment."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    lead, member, operator = (
        door.key(PROJECT_LEAD, "lead"),
        door.key("mem", "lead"),
        EXTRA_KEYS["operator key"](door, owner, o),
    )
    assert owner.put("/api/agents/mem/projects/crewhub-loops", headers=o).status_code == 200
    ticket = new_ticket(owner, o, "Ours")
    comment = _comment(owner, o, ticket)
    _boundary_on(owner, o)
    title = lambda c, version: c.patch(
        f"/api/tickets/{ticket['key']}", json={"version": version, "title": "New"}, headers=o
    )
    say = lambda c: c.post(
        f"/api/tickets/{ticket['key']}/comments", json={"bodyMarkdown": "hi"}, headers=o
    )
    for name, agent in {"project lead": lead, "member": member, "operator": operator}.items():
        assert say(agent).status_code == 201, name
    current = refetch(owner, ticket)["version"]  # the comments above moved the version
    refused = title(member, current)  # passes the boundary, then the domain's own rule
    assert refused.status_code == 403
    assert error_code(refused) == "forbidden"
    edited = lead.patch(
        f"/api/comments/{comment}", json={"bodyMarkdown": "x"}, headers=o
    )  # not the author: the domain's rule, past the boundary
    assert edited.status_code == 403
    assert error_code(edited) == "forbidden"
    assert title(lead, current).status_code == 200  # the project's lead may change the title
    progress = lead.post(
        f"/api/tickets/{ticket['key']}/progress", json={"text": "Under way"}, headers=o
    )
    assert progress.status_code == 201


def test_in_boundary_mode_on_a_waiting_or_mentioned_agent_may_only_comment(real_door) -> None:  # type: ignore[no-untyped-def]
    """The standing rules of the comment roads (write_boundary.py): the agent a ticket WAITS ON, and an agent MENTIONED on an open ticket, may comment there
    (`+comment-road`); every other road stays closed to them (the same 404 as an outsider)."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    waiting, mentioned = door.key("wait", "lead"), door.key("ment", "lead")
    ticket = new_ticket(owner, o, "Pending")
    held = owner.patch(
        f"/api/tickets/{ticket['key']}",
        json={"version": ticket["version"], "waitingOnId": "wait"},
        headers=o,
    )
    assert held.status_code == 200
    mention = owner.post(
        f"/api/tickets/{ticket['key']}/comments",
        json={"bodyMarkdown": "Please look, @ment"},
        headers=o,
    )
    assert mention.status_code == 201
    _boundary_on(owner, o)
    version = held.json()["ticket"]["version"]
    for name, agent in {"waiting on": waiting, "mentioned": mentioned}.items():
        said = agent.post(
            f"/api/tickets/{ticket['key']}/comments", json={"bodyMarkdown": "On it"}, headers=o
        )
        assert said.status_code == 201, name
        closed = agent.patch(
            f"/api/tickets/{ticket['key']}", json={"version": version, "title": "x"}, headers=o
        )
        assert closed.status_code == 404, name
        assert error_code(closed) == "not_a_member", name


def test_agents_with_standing_change_a_title_and_an_author_deletes_its_own_comment(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """`require_may_edit_text`: an agent changes a title as the ticket's creator, its assignee, the project's lead or an operator; and a comment's author, an
    agent too, deletes its own comment (a normal comment's author or an admin)."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    agent, lead, operator = (
        member_key(door, "boss"),
        door.key(PROJECT_LEAD, "lead"),
        EXTRA_KEYS["operator key"](door, owner, o),
    )
    own = agent.post(
        "/api/tickets",
        json={"project": "crewhub-loops", "title": "By the agent", "kind": "task"},
        headers=o,
    )
    assert own.status_code == 201
    mine = own.json()["ticket"]
    other = new_ticket(owner, o, "By a person", assigneeId="boss")
    for name, caller, ticket in (("creator", agent, mine), ("assignee", agent, other)):
        done = caller.patch(
            f"/api/tickets/{ticket['key']}",
            json={"version": ticket["version"], "title": f"As {name}"},
            headers=o,
        )
        assert done.status_code == 200, name
    theirs = new_ticket(owner, o, "Someone else's")
    for name, caller in (("project lead", lead), ("operator", operator)):
        done = caller.patch(
            f"/api/tickets/{theirs['key']}",
            json={"version": theirs["version"], "title": f"As {name}"},
            headers=o,
        )
        assert done.status_code == 200, name
        theirs = dict(owner.get(f"/api/tickets/{theirs['key']}").json()["ticket"])
    spoken = agent.post(
        f"/api/tickets/{theirs['key']}/comments", json={"bodyMarkdown": "mine"}, headers=o
    )
    assert spoken.status_code == 201
    removed = agent.delete(
        f"/api/comments/{spoken.json()['comment']['id']}", headers=o
    )  # its OWN comment
    assert removed.status_code == 204


def test_a_write_from_the_worlds_origin_is_refused_for_everyone(real_door) -> None:  # type: ignore[no-untyped-def]
    """CrewHub World's origin may only read (CL-494): a write from it is 403 `origin_forbidden` before any route runs, for a person the route admits too."""
    door, w = real_door, {"origin": WORLD}
    owner = door.session(OWNER_ID, "admin")
    ticket = new_ticket(owner, {"origin": door.origin}, "World")
    comment = _comment(owner, {"origin": door.origin}, ticket)
    seen = owner.get(
        "/api/dm/threads", headers=w
    )  # the setting is live: the same origin may READ a person's chat
    assert seen.status_code == 200
    writes = (
        ("patch", f"/api/tickets/{ticket['key']}", {"version": ticket["version"], "title": "x"}),
        ("post", f"/api/tickets/{ticket['key']}/comments", {"bodyMarkdown": "x"}),
        ("patch", f"/api/comments/{comment}", {"bodyMarkdown": "x"}),
        ("delete", f"/api/comments/{comment}", None),
    )
    for method, path, body in writes:
        got = getattr(owner, method)(
            path, **({"json": body} if body is not None else {}), headers=w
        )
        assert got.status_code == 403, path
        assert error_code(got) == "origin_forbidden", path
    got = door.key("boss", "lead").post(
        f"/api/tickets/{ticket['key']}/progress", json={"text": "x"}, headers=w
    )  # an agent key never travels from a page
    assert got.status_code == 403
    assert error_code(got) == "origin_forbidden"
