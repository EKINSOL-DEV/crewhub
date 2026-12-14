"""CL-610.9 batch 1: the key and session routes through the REAL door (`real_door`: nothing overridden, so AuthGuard and the route's own
dependency run). For each route family: no credential -> 401, a class the route is not open to -> 403 AND the API's error code, the class it is
open to -> the route's own success. Who each route is open to: docs/route-access.txt. Every key and password is made here and never printed.

No secret may appear in an asserted expression: pytest's assertion rewriting prints the evaluated arguments and attributes of a failing assert.
So every request is sent on its own line into a variable, and an assert reads only the response (its status, its error code, a public field).

Denied cases run first (they change nothing), the success case last (a revoke or a logout cannot be repeated)."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import hashlib
import secrets

from crewhub_loops.auth.hosts import FINGERPRINT_LEN
from other_host import record_other_host
from owner_id import OWNER_ID


def _code(response) -> str:  # type: ignore[no-untyped-def]
    return str(response.json()["error"]["code"])


def _denied(send, who: dict, status: int, code: str | dict[str, str]) -> None:  # type: ignore[no-untyped-def,type-arg]
    """Every client in `who` is refused with `status` and the error `code` (one code, or one per client name)."""
    for name, client in who.items():
        got = send(client)
        want = code if isinstance(code, str) else code[name]
        assert got.status_code == status, name
        assert _code(got) == want, name


def _classes(door):  # type: ignore[no-untyped-def]
    """Every class that is not a person: a lead key, the builder key, a reader and a viewer."""
    return {
        "lead key": door.key("boss", "lead"),
        "builder key": door.key("bld", "builder"),
        "reader key": door.key("rdr", "reader"),
        "viewer key": door.key("vwr", "viewer"),
    }


def _digest() -> str:
    return hashlib.sha256(("chl_" + secrets.token_urlsafe(32)).encode()).hexdigest()  # made here


def test_register_and_revoke_an_agent_key(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    door.key("worker", "lead")
    member = door.session("bob", "member")
    refused = {**_classes(door), "member": member}
    register = lambda c: c.post(
        "/api/agents/worker/keys", json={"digest": _digest(), "expectViewer": False}, headers=origin
    )
    _denied(register, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(
        register, refused, 403, "forbidden"
    )  # an agent-scope lead key too: only an ADMIN-scope key is open (next test)
    done = register(door.session(OWNER_ID, "admin"))
    assert done.status_code == 201
    fingerprint = done.json()["fingerprint"]
    assert len(fingerprint) == FINGERPRINT_LEN
    revoke = lambda c: c.post(f"/api/agents/worker/keys/{fingerprint}/revoke", headers=origin)
    _denied(revoke, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(revoke, refused, 403, "forbidden")
    revoked = revoke(door.session(OWNER_ID, "admin"))
    assert revoked.status_code == 204


def test_the_crewhub_lead_registers_only_the_first_key_of_a_fresh_agent(real_door) -> None:  # type: ignore[no-untyped-def]
    """docs/route-access.txt: POST /api/agents/{name}/keys is an ADMIN-SCOPE route. The enabled crewhub lead's admin-scope key (made as the
    product makes it) registers the FIRST key of a plain lead agent that has none; an agent-scope key may not; a second key is a takeover."""
    door, origin = real_door, {"origin": real_door.origin}
    door.session(OWNER_ID, "admin")  # an admin-scope key needs the owner's account to exist
    door.make_agent("fresh", "lead")  # eligible: a plain lead, no key yet
    door.key("worker", "lead")  # not eligible for a first key: it already has one
    register = lambda c, name: c.post(
        f"/api/agents/{name}/keys", json={"digest": _digest()}, headers=origin
    )
    agent_scope = door.key("boss", "lead")
    refused = register(agent_scope, "fresh")
    assert refused.status_code == 403
    assert _code(refused) == "forbidden"  # an agent-scope key may not register keys
    admin_scope = door.key(
        "any", "lead", scope="admin"
    )  # the seeded crewhub lead's admin-scope key
    taken = register(admin_scope, "worker")
    assert taken.status_code == 409
    assert _code(taken) == "conflict"  # only a first key
    done = register(admin_scope, "fresh")
    assert done.status_code == 201
    assert len(done.json()["fingerprint"]) == FINGERPRINT_LEN
    again = register(admin_scope, "fresh")
    assert again.status_code == 409
    assert _code(again) == "conflict"  # now it has one


def test_revoke_a_host_key(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    host_id, fingerprint, _ = door.services["auth"].hosts.enroll("lab", _digest(), local=True)
    revoke = lambda c: c.post(f"/api/hosts/{host_id}/keys/{fingerprint}/revoke", headers=origin)
    _denied(revoke, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(revoke, {**_classes(door), "member": door.session("bob", "member")}, 403, "forbidden")
    # CL-768: only THIS computer's key is revoked from the web; another recorded host's key is 404 and stays live
    other_id, other_fp = record_other_host(door.services["auth"].hosts.db, "other-lab", _digest())
    other = door.session(OWNER_ID, "admin").post(
        f"/api/hosts/{other_id}/keys/{other_fp}/revoke", headers=origin
    )
    assert other.status_code == 404
    live = door.services["auth"].hosts.db.query_one(
        "SELECT revoked_at FROM host_keys WHERE fingerprint = ?", (other_fp,)
    )
    assert live["revoked_at"] is None
    revoked = revoke(door.session(OWNER_ID, "admin"))
    assert revoked.status_code == 204


def test_logout_ends_the_session(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    logout = lambda c: c.post("/api/auth/logout", headers=origin)
    _denied(logout, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(logout, _classes(door), 403, "forbidden")
    member = door.session("bob", "member")  # a person of any role may log out
    before = member.get("/api/auth/me")
    assert before.status_code == 200
    out = logout(member)
    assert out.status_code == 204
    after = member.get("/api/auth/me")
    assert after.status_code == 401  # the session is really gone


def test_patch_me_changes_the_profile(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    patch = lambda c: c.patch("/api/auth/me", json={"displayName": "Samantha"}, headers=origin)
    _denied(patch, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(patch, _classes(door), 403, "forbidden")
    done = patch(door.session("bob", "member"))
    assert done.status_code == 200
    assert done.json()["principal"]["displayName"] == "Samantha"


def test_password_change_keeps_the_caller_signed_in(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    new = secrets.token_urlsafe(18)
    change = lambda c, current="x": c.post(
        "/api/auth/password", json={"current": current, "new": new}, headers=origin
    )
    _denied(change, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    _denied(change, _classes(door), 403, "forbidden")
    member = door.session("bob", "member")
    current = member.password  # type: ignore[attr-defined]  # the one the login used
    changed = change(member, current)  # a variable first: an assert never holds the password
    assert changed.status_code == 204
    still = member.get("/api/auth/me")
    assert still.status_code == 200  # the fresh cookie the route set


def test_revoke_all_cli_logins_is_the_owners_session_only(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    revoke = lambda c, h=origin: c.post("/api/cli-logins/revoke-all", headers=h)
    _denied(revoke, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    other_admin = door.session("ann", "admin")
    keys = _classes(door)
    # a lead key is refused by the route itself (owner_only); the other key classes never get that far (the guard's `forbidden`)
    codes = {
        "lead key": "owner_only",
        "builder key": "forbidden",
        "reader key": "forbidden",
        "viewer key": "forbidden",
    }
    _denied(revoke, keys, 403, codes)
    _denied(
        revoke,
        {"member": door.session("bob", "member"), "another admin": other_admin},
        403,
        "owner_only",
    )
    owner = door.session(OWNER_ID, "admin")
    no_origin = revoke(owner, {})  # a write must come from the web app: an Origin that is PRESENT
    assert no_origin.status_code == 403
    assert (
        _code(no_origin) == "origin_required"
    )  # not owner_only: the owner is known, the Origin is missing
    done = revoke(owner)
    assert done.status_code == 200
    assert done.json() == {"revoked": 0}
