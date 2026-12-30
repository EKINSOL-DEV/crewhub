"""CL-610.9 family (f), part 2 of 3: the LABEL, ATTACHMENT and LINK write routes that no door test sent, through the REAL door (`real_door`: nothing overridden, so
AuthGuard and each route's own rule run). Who each route is open to: docs/route-access.txt and the domain rule behind it.

    POST   /api/labels                        a human ADMIN (the owner, another admin); the crewhub lead's admin key needs a delegation
    PATCH  /api/labels/{id}                   the same
    DELETE /api/labels/{id}                   the same
    POST   /api/attachments                   a person of any role, and a lead agent's key (a draft of the caller's own)
    DELETE /api/attachments/{id}              the caller's OWN attachment; anyone else's is `not_found`
    POST   /api/links/detect                  a person of any role, and a lead agent's key
    POST   /api/links/{id}/refresh            the same

The write boundary does not judge these routes (labels `exempt:project_admin_right`, attachments `exempt:own_object`, links `exempt:no_ticket`): one test shows the agent's
answers unchanged with the boundary ON. For each route: no credential is 401; every other class (the key classes, a host key, a terminal login, a person who may not) is refused with its real code; the
classes it is open to reach its own answer. A write from CrewHub World's own origin is 403 `origin_forbidden`. No secret may appear in an asserted expression: every
request goes into a variable first and an assert reads only the response. Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from door_checks import credential_classes, denied, error_code, new_ticket
from owner_id import OWNER_ID

WORLD = "http://127.0.0.1:8777"  # CrewHub World's own origin (CL-494): it may read a person's chat, and write nothing
FILE = {"file": ("note.txt", b"hello", "text/plain")}


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """The one app setting of this module's world: the world's origin (the fixture reads this function by name)."""
    return {"world_origin": WORLD}


def _classes(door, owner, *keep):  # type: ignore[no-untyped-def]
    """The credential classes of `credential_classes` except the named ones (the classes a route is open to)."""
    return {k: v for k, v in credential_classes(door, owner).items() if k not in keep}


def _label(owner, o, name):  # type: ignore[no-untyped-def]
    made = owner.post("/api/labels", json={"name": name, "color": "coral"}, headers=o)
    assert made.status_code == 201
    return dict(made.json()["label"])


def _upload(person, o):  # type: ignore[no-untyped-def]
    made = person.post("/api/attachments", files=FILE, headers=o)
    assert made.status_code == 201
    return str(made.json()["attachment"]["id"])


# the crewhub lead's admin-scope key may reach the label routes only with a delegation bound to the owner's click
LABEL_CODES = {"lead admin key": "delegation_invalid"}


def test_a_label_is_made_by_an_admin(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    make = lambda c, name="Door": c.post(
        "/api/labels", json={"name": name, "color": "coral"}, headers=o
    )
    denied(make, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(make, _classes(door, owner, "another admin"), 403, LABEL_CODES)
    assert make(owner, "By owner").status_code == 201
    done = make(door.session("ann", "admin"), "By admin")
    assert done.status_code == 201
    assert done.json()["label"]["name"] == "By admin"


def test_a_label_is_renamed_and_removed_by_an_admin(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    label = _label(owner, o, "Old")
    rename = lambda c, lab=label: c.patch(
        f"/api/labels/{lab['id']}", json={"revision": lab["revision"], "name": "New"}, headers=o
    )
    remove = lambda c, lab=label: c.delete(
        f"/api/labels/{lab['id']}", params={"revision": lab["revision"]}, headers=o
    )
    refused = _classes(
        door, owner, "another admin"
    )  # made once: a class made twice would enrol its host key twice
    for send in (rename, remove):
        denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
        denied(send, refused, 403, LABEL_CODES)
    ann = door.session("ann", "admin")
    renamed = rename(ann)
    assert renamed.status_code == 200
    assert renamed.json()["label"]["name"] == "New"
    stale = rename(owner)  # the revision the label was read at is gone
    assert stale.status_code == 409
    assert error_code(stale) == "version_conflict"
    other = _label(owner, o, "Gone")
    assert remove(ann, other).status_code == 204
    assert remove(owner, _label(owner, o, "Gone too")).status_code == 204


def test_an_attachment_is_uploaded_by_a_person_or_a_lead_agent(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    upload = lambda c: c.post("/api/attachments", files=FILE, headers=o)
    denied(upload, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(upload, _classes(door, owner, "member", "another admin", "lead key"), 403, {})
    for name, client in {
        "owner": owner,
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "lead key": door.key("boss", "lead"),
    }.items():
        done = upload(client)
        assert done.status_code == 201, name
        assert done.json()["attachment"]["filename"] == "note.txt", name


def test_an_attachment_is_deleted_by_its_own_uploader_only(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    mine = _upload(owner, o)
    remove = lambda c, aid=mine: c.delete(f"/api/attachments/{aid}", headers=o)
    denied(remove, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(remove, _classes(door, owner, "member", "another admin", "lead key"), 403, {})
    # a draft is its uploader's: for anyone else it does not exist (no admin override, no word that it does)
    denied(
        remove,
        {
            "member": door.session("bob", "member"),
            "another admin": door.session("ann", "admin"),
            "lead key": door.key("boss", "lead"),
        },
        404,
        "not_found",
    )
    assert remove(owner).status_code == 204
    again = remove(owner)  # it is gone
    assert again.status_code == 404
    assert error_code(again) == "not_found"
    bob = door.session("bob", "member")
    assert remove(bob, _upload(bob, o)).status_code == 204  # a member's own draft


def _people_and_lead(door):  # type: ignore[no-untyped-def]
    return {
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "lead key": door.key("boss", "lead"),
    }


def test_links_are_detected_by_a_person_or_a_lead_agent(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    ticket = new_ticket(owner, o, "A")
    detect = lambda c: c.post("/api/links/detect", json={"text": "see " + ticket["key"]}, headers=o)
    denied(detect, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(detect, _classes(door, owner, "member", "another admin", "lead key"), 403, {})
    for name, client in {"owner": owner, **_people_and_lead(door)}.items():
        found = detect(client)
        assert found.status_code == 200, name
        assert [m["ref"] for m in found.json()["matches"]] == [ticket["key"]], name


def _linked(door, owner, o):  # type: ignore[no-untyped-def]
    """A link made by the product's `POST /api/tickets/{ref}/links`; returns the refresh call for it."""
    one, two = new_ticket(owner, o, "A"), new_ticket(owner, o, "B")
    made = owner.post(
        f"/api/tickets/{one['key']}/links", json={"type": "ticket", "ref": two["key"]}, headers=o
    )
    assert made.status_code == 201
    link = made.json()["link"]["id"]
    return lambda c: c.post(f"/api/links/{link}/refresh", headers=o)


def test_a_link_is_refreshed_by_every_person(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    refresh = _linked(door, owner, o)
    denied(refresh, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(refresh, _classes(door, owner, "member", "another admin", "lead key"), 403, {})
    for name, person in {
        "owner": owner,
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
    }.items():
        assert refresh(person).status_code == 200, (
            name
        )  # each one performs the call through its own real session


def test_a_link_is_refreshed_by_a_lead_agent(real_door) -> None:  # type: ignore[no-untyped-def]
    door, o = real_door, {"origin": real_door.origin}
    refresh = _linked(door, door.session(OWNER_ID, "admin"), o)
    assert refresh(door.key("boss", "lead")).status_code == 200


def test_in_boundary_mode_on_the_exempt_routes_judge_the_agent_as_before(real_door) -> None:  # type: ignore[no-untyped-def]
    """docs/route-access.txt: labels are `exempt:project_admin_right`, attachments `exempt:own_object`, links `exempt:no_ticket`: the write boundary does not judge
    them. With it switched ON (the product's `PUT /api/features/global/agent_write_boundary`) an agent with no standing anywhere still uploads, detects links and
    refreshes one, still deletes its OWN attachment (204) and still cannot touch a label (403): nothing becomes 404 `not_found` that was not before."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    outsider = door.key("boss", "lead")
    one, two = new_ticket(owner, o, "A"), new_ticket(owner, o, "B")
    link = owner.post(
        f"/api/tickets/{one['key']}/links", json={"type": "ticket", "ref": two["key"]}, headers=o
    ).json()["link"]["id"]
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
    mine = _upload(outsider, o)  # an agent's own draft
    assert outsider.delete(f"/api/attachments/{mine}", headers=o).status_code == 204
    assert (
        outsider.post(
            "/api/links/detect", json={"text": "see " + two["key"]}, headers=o
        ).status_code
        == 200
    )
    assert outsider.post(f"/api/links/{link}/refresh", headers=o).status_code == 200
    label = outsider.post("/api/labels", json={"name": "x", "color": "coral"}, headers=o)
    assert label.status_code == 403
    assert error_code(label) == "forbidden"


def test_a_write_from_the_worlds_origin_is_refused_for_everyone(real_door) -> None:  # type: ignore[no-untyped-def]
    """CrewHub World's origin may only read (CL-494): a write from it is 403 `origin_forbidden` before any route runs, for a person the route admits too."""
    door, w = real_door, {"origin": WORLD}
    owner = door.session(OWNER_ID, "admin")
    o = {"origin": door.origin}
    label, attachment = _label(owner, o, "World"), _upload(owner, o)
    seen = owner.get(
        "/api/dm/threads", headers=w
    )  # the setting is live: the same origin may READ a person's chat
    assert seen.status_code == 200
    writes = (
        ("post", "/api/labels", {"json": {"name": "x", "color": "coral"}}),
        (
            "patch",
            f"/api/labels/{label['id']}",
            {"json": {"revision": label["revision"], "name": "x"}},
        ),
        ("delete", f"/api/labels/{label['id']}", {"params": {"revision": label["revision"]}}),
        ("post", "/api/attachments", {"files": FILE}),
        ("delete", f"/api/attachments/{attachment}", {}),
        ("post", "/api/links/detect", {"json": {"text": "x"}}),
        ("post", "/api/links/lk_0/refresh", {}),
    )
    for method, path, kw in writes:
        got = getattr(owner, method)(path, headers=w, **kw)
        assert got.status_code == 403, path
        assert error_code(got) == "origin_forbidden", path
    got = door.key("boss", "lead").post(
        "/api/links/detect", json={"text": "x"}, headers=w
    )  # an agent key never travels from a page
    assert got.status_code == 403
    assert error_code(got) == "origin_forbidden"
