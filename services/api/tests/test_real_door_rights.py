"""CL-610.9 batch 2 (server setting): the rights and owner-decision routes through the REAL door (`real_door`: nothing overridden, so AuthGuard and
the route's own dependency run). Per route family: no credential -> 401 + `unauthenticated`; every class the route is not open to -> 403 + its
real error code; the class it IS open to -> the route's own success. Who each route is open to: docs/route-access.txt (and the domain rule the
route calls: some doors are decided inside the write, e.g. the owner of a right or a feature).

No secret may appear in an asserted expression (pytest prints the evaluated arguments of a failing assert): every request goes into a variable
first and an assert reads only the response. A plugin secret's value is made here and never printed.

Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import json
import os
import secrets

import pytest

from crewhub_loops.domain import features
from owner_id import OWNER_ID

ORIGIN = "origin"


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """One plugin that declares one secret (what `PUT /api/plugins/{id}/secrets/{name}` needs) and a key file made here."""
    folder = tmp_path / "plugins" / "vault"
    folder.mkdir(parents=True)
    manifest = {
        "id": "vault",
        "version": "0.1.0",
        "title": "vault",
        "sdk": 1,
        "secrets": ["token"],
        "hosts": ["api.example.test"],
    }
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.py").write_text("def register(ctx):\n    pass\n")
    key = tmp_path / "plugin-secrets.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o400)
    return {"plugins_dir": tmp_path / "plugins", "plugin_secrets_key_file": key}


# What a class gets where the route says nothing of it: a host key opens its own report route only (`host_not_allowed`), a terminal login
# only its own routes (`pairing_not_allowed`); every other refused class is `forbidden`.
CLASS_CODES = {"host key": "host_not_allowed", "terminal login": "pairing_not_allowed"}


def _code(response) -> str:  # type: ignore[no-untyped-def]
    return str(response.json()["error"]["code"])


def _denied(send, who: dict, status: int, code: str | dict[str, str]) -> None:  # type: ignore[no-untyped-def,type-arg]
    """Every client in `who` is refused with `status` and the error `code` (one code, or one per client name)."""
    for name, client in who.items():
        got = send(client)
        want = code if isinstance(code, str) else code.get(name, CLASS_CODES.get(name, "forbidden"))
        assert got.status_code == status, name
        assert _code(got) == want, name


def _keys(door):  # type: ignore[no-untyped-def]
    """The key classes: a lead's agent-scope key, the builder key, an ordinary probe key, the gate-sync key, a reader, a viewer and a HOST key."""
    return {
        "lead key": door.key("boss", "lead"),
        "builder key": door.key("bld", "builder"),
        "probe key": door.key("prb", "probe"),
        "gate-sync key": door.gate_sync(),
        "reader key": door.key("rdr", "reader"),
        "viewer key": door.key("vwr", "viewer"),
        "host key": door.host_key(),
    }


RIGHTS_CODES = {
    "lead key": "delegation_invalid",  # an agent needs a delegation
    "lead admin key": "delegation_invalid",
    "another admin": "owner_only",
}  # every other class: CLASS_CODES (host key, terminal login) or `forbidden`


def _rights_clients(door, owner):  # type: ignore[no-untyped-def]
    """Everyone who is not the owner, for the rights routes."""
    return {
        **_keys(door),
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "terminal login": door.login(owner),
        "lead admin key": door.key("x", "lead", scope="admin"),
    }


def test_agent_rights_are_listed_by_the_owner(real_door) -> None:  # type: ignore[no-untyped-def]
    """GET /api/agent-rights (server setting): the OWNER's (another admin: `owner_only`; an agent needs a delegation, so even the crewhub lead's
    admin-scope key gets `delegation_invalid`)."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    refused = _rights_clients(door, owner)
    listing = lambda c: c.get("/api/agent-rights")
    _denied(listing, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(listing, refused, 403, RIGHTS_CODES)
    seen = listing(owner)
    assert seen.status_code == 200
    assert seen.json()["rights"] == []


def test_agent_rights_are_granted_by_the_owner(real_door) -> None:  # type: ignore[no-untyped-def]
    """POST /api/agent-rights: the same door as the list."""
    door, origin = real_door, {ORIGIN: real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    door.make_agent("worker", "lead")
    refused = _rights_clients(door, owner)
    grant = lambda c: c.post(
        "/api/agent-rights", json={"agentId": "worker", "right": "project_admin"}, headers=origin
    )
    _denied(grant, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(grant, refused, 403, RIGHTS_CODES)
    granted = grant(owner)
    assert granted.status_code == 201


def test_an_agent_right_is_revoked_by_any_human_admin(real_door) -> None:  # type: ignore[no-untyped-def]
    """POST /api/agent-rights/{id}/revoke: revoking only takes access away, so ANY enabled human admin may, not only the owner (domain/rights.py
    `reduce_only`, CL-70). A member, an agent (a lead needs a delegation), a key class and a terminal login are refused."""
    door, origin = real_door, {ORIGIN: real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    door.make_agent("worker", "lead")
    granted = owner.post(
        "/api/agent-rights", json={"agentId": "worker", "right": "project_admin"}, headers=origin
    )
    right_id = granted.json()["right"]["id"]
    revoke = lambda c: c.post(f"/api/agent-rights/{right_id}/revoke", headers=origin)
    refused = _rights_clients(door, owner)
    another_admin = refused.pop("another admin")
    _denied(revoke, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(revoke, refused, 403, RIGHTS_CODES)
    done = revoke(
        another_admin
    )  # a non-owner admin: the one place where "another admin" is allowed
    assert done.status_code == 200
    assert done.json()["right"]["revokedBy"] == "ann"


@pytest.mark.parametrize(
    "path",
    [
        "/api/owner-requests/context/crewhub-lead",
        "/api/owner-requests/context/key-use?name=worker",
    ],
    ids=["crewhub-lead", "key-use"],
)
def test_owner_request_contexts_are_the_terminal_logins(real_door, path) -> None:  # type: ignore[no-untyped-def]
    """GET /api/owner-requests/context/{crewhub-lead,key-use}: open to a terminal login (`chp_`, `require_pairing`) ONLY: every other
    class (a person, the owner's own session and another admin included, and every key class) is refused."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    door.make_agent("worker", "lead")
    who = {
        **_keys(door),
        "owner": owner,
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "lead admin key": door.key("x", "lead", scope="admin"),
    }
    send = lambda c: c.get(path)
    _denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(send, who, 403, {})
    got = send(door.login(owner))
    assert got.status_code == 200


def test_decline_an_owner_request_is_the_owners_click(real_door) -> None:  # type: ignore[no-untyped-def]
    """POST /api/owner-requests/{id}/decline: the owner's signed-in session WITH an Origin (`owner_session_with_origin`); a terminal login asks
    (`project.lead`), the owner declines. Everything else is refused before the request is even looked up."""
    door, origin = real_door, {ORIGIN: real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    door.make_agent("worker", "lead")
    terminal = door.login(owner)
    context = terminal.get("/api/owner-requests/context/project", params={"slug": "crewhub-loops"})
    assert context.status_code == 200
    payload = {"slug": "crewhub-loops", "revision": context.json()["revision"], "leadId": "worker"}
    asked = terminal.post(
        "/api/owner-requests", json={"operation": "project.lead", "payload": payload}
    )
    assert asked.status_code == 201
    request_id = asked.json()["request"]["id"]
    decline = lambda c, h=origin: c.post(f"/api/owner-requests/{request_id}/decline", headers=h)
    codes = {
        "lead key": "owner_only",
        "member": "owner_only",
        "another admin": "owner_only",
        "lead admin key": "forbidden",  # not in the admin-key route table: the guard refuses it first
    }  # every other class: CLASS_CODES or `forbidden`
    refused = {
        **_keys(door),
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "terminal login": terminal,
        "lead admin key": door.key("x", "lead", scope="admin"),
    }
    _denied(decline, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(decline, refused, 403, codes)
    no_origin = decline(owner, {})  # a click comes from the web app: an Origin that is PRESENT
    assert no_origin.status_code == 403
    assert _code(no_origin) == "origin_required"
    done = decline(owner)
    assert done.status_code == 200
    assert done.json()["request"]["state"] == "declined"


def _secret_clients(door, owner):  # type: ignore[no-untyped-def]
    return {
        **_keys(door),
        "member": door.session("bob", "member"),
        "terminal login": door.login(owner),
        "lead admin key": door.key("x", "lead", scope="admin"),
    }


def test_a_plugin_secret_is_set_by_a_human_admin_and_never_comes_back(real_door) -> None:  # type: ignore[no-untyped-def]
    """PUT /api/plugins/{id}/secrets/{name}: a signed-in human ADMIN (the owner or another admin), never an agent key, a member or a terminal
    login. The value is made here; no response may carry it."""
    door, origin = real_door, {ORIGIN: real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    refused = _secret_clients(door, owner)
    value = secrets.token_urlsafe(24)  # made here: never printed, never in an asserted expression
    put = lambda c: c.put("/api/plugins/vault/secrets/token", json={"value": value}, headers=origin)
    _denied(put, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(put, refused, 403, {})
    stored = put(door.session("ann", "admin"))  # another admin: allowed
    assert stored.status_code == 200
    leaked = value in stored.text
    assert not leaked


def test_a_plugin_secret_is_removed_by_a_human_admin(real_door) -> None:  # type: ignore[no-untyped-def]
    """DELETE /api/plugins/{id}/secrets/{name}: the same door as the set."""
    door, origin = real_door, {ORIGIN: real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    refused = _secret_clients(door, owner)
    remove = lambda c: c.delete("/api/plugins/vault/secrets/token", headers=origin)
    _denied(remove, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(remove, refused, 403, {})
    value = secrets.token_urlsafe(24)  # made here
    set_first = owner.put("/api/plugins/vault/secrets/token", json={"value": value}, headers=origin)
    assert set_first.status_code == 200
    removed = remove(door.session("ann", "admin"))  # another admin: allowed
    assert removed.status_code == 200
    leaked = value in removed.text
    assert not leaked


def test_a_global_feature_is_read_by_anyone_signed_in(real_door) -> None:  # type: ignore[no-untyped-def]
    """GET /api/features/global/{key}: `require_user` (a person, a lead's agent-scope key and the crewhub lead's ADMIN-scope key, which
    route-access.txt lists), but not the builder, an ordinary probe, a reader, a viewer, a host key or a terminal login. The gate-sync identity
    (`gate-sync-read`) reads exactly `gate_slots` and `light_slots`: any other key is `forbidden` for it."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    read = lambda c, key=features.BUBBLES: c.get(f"/api/features/global/{key}")
    refused = {
        k: v for k, v in _keys(door).items() if k != "lead key"
    }  # gate-sync is in it: it may not read `bubbles`
    refused["terminal login"] = door.login(owner)
    _denied(read, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(read, refused, 403, {})
    allowed = {
        "lead key": door.key("boss", "lead"),
        "lead admin key": door.key("x", "lead", scope="admin"),
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
        "owner": owner,
    }
    for name, client in allowed.items():
        seen = read(client)
        assert seen.status_code == 200, name
    gate_sync = refused["gate-sync key"]
    for key in (features.GATE_SLOTS, features.LIGHT_SLOTS):
        seen = read(gate_sync, key)
        assert seen.status_code == 200, key


def test_a_global_feature_is_set_by_the_owner(real_door) -> None:  # type: ignore[no-untyped-def]
    """PUT /api/features/global/{key}: `require_admin` (a person who is an admin), then the domain asks for the OWNER: another admin is
    `owner_only`. Every key class and a terminal login is refused by the guard."""
    door, origin = real_door, {ORIGIN: real_door.origin}
    key = features.BUBBLES
    owner = door.session(OWNER_ID, "admin")
    revision = owner.get(f"/api/features/global/{key}").json()["feature"]["revision"]
    put = lambda c: c.put(
        f"/api/features/global/{key}", json={"value": False, "revision": revision}, headers=origin
    )
    refused = {
        **_keys(door),
        "member": door.session("bob", "member"),
        "terminal login": door.login(owner),
        "lead admin key": door.key("x", "lead", scope="admin"),
    }
    _denied(put, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(put, refused, 403, {})
    other = put(door.session("ann", "admin"))
    assert other.status_code == 403
    assert _code(other) == "owner_only"
    done = put(owner)
    assert done.status_code == 200
    assert done.json()["feature"]["value"] is False


def test_needs_login_is_for_operators(real_door) -> None:  # type: ignore[no-untyped-def]
    """GET /api/needs-login (`require_operator`: an admin, or an agent with the operator flag)."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    refused = {
        **_keys(door),
        "member": door.session("bob", "member"),
        "terminal login": door.login(owner),
        "lead admin key": door.key("x", "lead", scope="admin"),
    }
    codes: dict[str, str] = {}
    read = lambda c: c.get("/api/needs-login")
    _denied(read, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(read, refused, 403, codes)
    operator = door.key("opr", "lead")
    with door.db.write() as conn:
        conn.execute("UPDATE agents SET is_operator = 1 WHERE principal_id = 'opr'")
    for name, client in {
        "an operator agent": operator,
        "another admin": door.session("ann", "admin"),
        "owner": owner,
    }.items():
        seen = read(client)
        assert seen.status_code == 200, name


def test_the_project_key_check_is_an_admins(real_door) -> None:  # type: ignore[no-untyped-def]
    """GET /api/projects/key-check?key=... (`require_admin`: a human admin; the admin-scope key is refused by it, `forbidden`)."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    refused = {
        **_keys(door),
        "member": door.session("bob", "member"),
        "terminal login": door.login(owner),
        "lead admin key": door.key("x", "lead", scope="admin"),
    }
    codes: dict[str, str] = {}
    check = lambda c: c.get("/api/projects/key-check", params={"key": "ZZQ"})
    _denied(check, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(check, refused, 403, codes)
    for name, client in {"another admin": door.session("ann", "admin"), "owner": owner}.items():
        got = check(client)
        assert got.status_code == 200, name
