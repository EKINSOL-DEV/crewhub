"""CL-610.9 (users and setup): the 6 WRITE routes that make people, name leads and hand out a setup code, that no test sent through the real door:

    POST /api/users, PATCH /api/users/{id}        POST /api/leads/plan, POST /api/leads        POST /api/setup/admin        POST /api/service/setup-code (service profile)

with `real_door` (nothing overridden), the `generic` config (a fresh install: no person, setup open, `lanes_authority = db`) and, for the setup code, the service profile. The four
routes of people and leads are a table (`ROUTES`) read by this module's `check`: no credential is 401; every class the route is not open to is refused with its real code; every
class it IS open to gets the route's own success, each on a state of its own. The two setup routes are PUBLIC (credentials are never resolved) and are special in time: they work
while setup is open, once, and a person must not exist yet for a key class to exist, so they have tests of their own.

Who may call (docs/route-access.txt AND the domain behind each guard; they agree):
- `POST /users`: an ADMIN person (`require_admin`) makes MEMBERS; making an ADMIN is the OWNER's (`user_access.authorize_create`: another admin `owner_only`); the owner's own id is
  never created through the API. A member is `forbidden`, a key class `forbidden`, a host key `host_not_allowed`, a terminal login `pairing_not_allowed`.
- `PATCH /users/{id}`: an admin changes MEMBERS; every change to another admin or to the owner is the owner's (`owner_only`); nobody demotes or disables the owner, not even the
  owner (`409 owner_protected`); nobody sets their OWN password here (`validation_error`: `POST /auth/password` asks for the current one).
- `POST /leads/plan`, `POST /leads`: the OWNER's signed-in session WITH an Origin (`require_owner_session`), then the domain's `require_owner`: everything else `owner_only` or `forbidden`.
- `POST /setup/admin`: PUBLIC (route-access: `credentials never resolved`), behind a one-time token: while setup is open and the token is the issued one it makes the first admin and answers
  201 with the session and device cookies; after that every caller gets `409 setup_done`. The global guard still refuses a builder, gate-sync, reader and viewer key (`forbidden`) and
  a host key (`host_not_allowed`) before the route; a probe key is treated as anonymous.
- `POST /service/setup-code` (service profile only): answers ONLY a request that arrived on the API's UNIX SOCKET (the server address is a path, no port, which a client cannot set): any
  request on the TCP listener is `404 not_found`, as if there were no such route; on the socket, while setup is open, a code (one-time, ten minutes), else `409 setup_done`.

No Origin guard of their own on `POST /users` and `PATCH /users/{id}`: since CL-642 step 2 the global rule refuses the owner's session write without an Origin
(`origin_required`), pinned by `test_the_owners_session_may_not_make_or_change_people_without_an_origin`; every route of `ROUTES` is sent with the web app's Origin.

NOTHING OUTSIDE THE DATABASE AND THE PROCESS IS REACHED. Read from `routers/users.py`, `setup.py`, `leads.py`, `service_setup.py` and `auth/setup.py`, `auth/setup_token.py`, `auth/store.py`,
`domain/user_access.py`, `domain/desktop_lead.py`, `domain/setup_lead.py`: rows, an audit entry, an in-process event, and a password hash on an in-process thread pool (the shared door guard knows
the setup and login pools). A lead creation starts nothing and holds no key; with `installDrafts` it READS the repository's config and skills folders and writes DRAFT ROWS (never a file under
HOME). The setup code is returned in the response of the unix-socket caller only, is never logged and is never asserted by value here. The failing fakes of `test_real_door_owner_delegations`
(connections, a pty, a Claude account file by name, the host client) apply to this module too (imported fixture), and the test's own HOME must still be empty at the end. No secret is in an
asserted expression: passwords and tokens are generated in the test and used, never compared."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import json
import os
import re
import secrets
from pathlib import Path

import pytest

from crewhub_loops import earlier_copies
from crewhub_loops.auth import setup_token
from door_checks import credential_classes, denied, error_code, half_door
from owner_id import OWNER_ID
from test_real_door_owner_delegations import (  # noqa: F401  (the fixture is applied to this module too)
    CALLS,
    Door,
    _callers,
    _nothing_reaches_outside_work,
)

# CL-836: every test of this module has a real, empty HOME: the module's autouse guard checks that no route leaves anything under it (on a home that does not exist that
# check would pass by itself), and the install test lists it at its end
pytestmark = pytest.mark.usefixtures("private_home")
DOOR_CONFIG = "generic"  # a fresh install: no person yet, setup open, `lanes_authority = db`


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """The API socket (and the `keys-ready` marker a service lifespan clears) in the world's own temp folder: the default is the live install's `/run/crewhub-loops/api.sock`."""
    return {"socket_path": tmp_path / "run" / "api.sock"}


SERVER: dict[str, object] = {}
SERVICE: dict[str, object] = {"service_profile": True}
TERMINAL_LOGIN = (
    403,
    "pairing_not_allowed",
)  # a terminal login opens its own routes only: the global guard, on a public route too
HOME_MUST_STAY_EMPTY = (
    "the test's own HOME is empty: nothing of a user, a lead or a setup is written under it"
)
OWNER_ONLY = {  # `require_owner_session`: every caller that reaches it and is not the owner; the global guard refuses the other key classes first
    "member": "owner_only",
    "another admin": "owner_only",
    "lead key": "owner_only",
    "probe key": "owner_only",
}


@pytest.fixture(autouse=True)
def _the_home_stays_empty():  # type: ignore[no-untyped-def]
    yield
    home = Path(os.environ["HOME"])
    assert not home.exists() or list(home.iterdir()) == [], HOME_MUST_STAY_EMPTY


# -- state, made by the product ---------------------------------------------------------------------------------------------------------------------------------


def _fresh_ids(prefix):  # type: ignore[no-untyped-def]
    return lambda door, owner, o, n: [{"id": f"{prefix}{i}"} for i in range(n)]


def _people(prefix, role):  # type: ignore[no-untyped-def]
    """n people that exist, made by the owner through the product's own `POST /users`."""

    def make(door, owner, o, n):  # type: ignore[no-untyped-def]
        states = []
        for i in range(n):
            made = owner.post(
                "/api/users",
                json={"id": f"{prefix}{i}", "displayName": f"P {i}", "role": role},
                headers=o,
            )
            assert made.status_code == 201, (made.status_code, made.text[:120])
            states.append({"id": f"{prefix}{i}"})
        return states

    return make


def this_computer(door):  # type: ignore[no-untyped-def]
    """CL-768 (one device): the install's own computer (THE local host, with a live key): the one a door already has, or
    one enrolled as the product enrols it."""
    row = door.services["auth"].hosts.db.query_one("SELECT id FROM hosts WHERE is_local = 1")
    if row is not None:
        return row["id"]
    return door.services["auth"].hosts.enroll("lab", "ab" * 32, local=True)[0]


def _fields(door, i, host_id):  # type: ignore[no-untyped-def]
    folder = f"{os.environ['CHL_AGENT_HOME']}/chimes-{i}"
    return {
        "projectName": f"Chimes {i}",
        "projectKey": f"CH{chr(65 + i)}",
        "projectSlug": f"chimes-{i}",
        "leadName": f"chime-lead-{i}",
        "kind": "claude",
        "model": "opus",
        "effort": "medium",
        "folder": folder,
        "rootFolder": folder,
        "session": "work",
        "where": "split",
    }  # CL-768: no computer in the body (the lead runs on this install's computer)


def _cards(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n plan cards made by the product's own `POST /api/leads/plan` for a computer enrolled as the product enrols one: the fields and the digest to send back."""
    host_id = this_computer(door)
    states = []
    for i in range(n):
        fields = _fields(door, i, host_id)
        card = owner.post("/api/leads/plan", json=fields, headers=o)
        assert card.status_code == 200, (card.status_code, card.text[:160])
        assert card.json()["problems"] == []
        states.append({"fields": fields, "digest": card.json()["digest"]})
    return states


def _member(state, tail=""):  # type: ignore[no-untyped-def]
    return f"/api/users/{state['id']}{tail}"


ROUTES: dict[str, Door] = {
    "create-member": Door(  # an admin makes members
        _fresh_ids("newbie"),
        lambda c, o, s: c.post(
            "/api/users", json={"id": s["id"], "displayName": "New", "role": "member"}, headers=o
        ),
        callers=("owner", "another admin"),
        success=201,
        check=lambda r: r.json()["user"]["role"] == "member",
        after=lambda owner, s: any(
            u["id"] == s["id"] for u in owner.get("/api/users").json()["users"]
        ),
    ),
    "create-admin": Door(  # making an admin is the owner's
        _fresh_ids("boss"),
        lambda c, o, s: c.post(
            "/api/users", json={"id": s["id"], "displayName": "Boss", "role": "admin"}, headers=o
        ),
        success=201,
        codes={"another admin": "owner_only"},
        check=lambda r: r.json()["user"]["role"] == "admin",
    ),
    "patch-member": Door(  # an admin changes members
        _people("target", "member"),
        lambda c, o, s: c.patch(_member(s), json={"displayName": "Renamed"}, headers=o),
        callers=("owner", "another admin"),
        check=lambda r: r.json()["user"]["displayName"] == "Renamed",
    ),
    "patch-promote": Door(  # a promotion to admin is the owner's: an ordinary admin gets `owner_only`
        _people("promo", "member"),
        lambda c, o, s: c.patch(_member(s), json={"role": "admin"}, headers=o),
        codes={"another admin": "owner_only"},
        check=lambda r: r.json()["user"]["role"] == "admin",
    ),
    "patch-admin": Door(  # every change to another admin is the owner's
        _people("chief", "admin"),
        lambda c, o, s: c.patch(_member(s), json={"displayName": "Renamed"}, headers=o),
        codes={"another admin": "owner_only"},
        check=lambda r: r.json()["user"]["displayName"] == "Renamed",
    ),
    "leads-plan": Door(  # the card: nothing is written
        _cards,
        lambda c, o, s: c.post("/api/leads/plan", json=s["fields"], headers=o),
        codes=OWNER_ONLY,
        check=lambda r: r.json()["problems"] == [],
    ),
    "leads": Door(  # a project, its lead, its lane and an open start request for the computer's host watch: no key, no process
        _cards,
        lambda c, o, s: c.post(
            "/api/leads", json={**s["fields"], "planDigest": s["digest"]}, headers=o
        ),
        success=201,
        codes=OWNER_ONLY,
        after=lambda owner, s: (
            owner.get(f"/api/projects/{s['fields']['projectSlug']}").status_code == 200
        ),
    ),
}


def check(door, name):  # type: ignore[no-untyped-def]
    spec = ROUTES[name]
    owner = door.session(OWNER_ID, "admin")
    origin = {"origin": door.origin}
    classes = credential_classes(door, owner, terminal_login=False)
    states = spec.make(door, owner, origin, 1 + len(spec.callers))
    send = lambda client: spec.send(client, origin, states[0])
    denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    refused = {k: v for k, v in {**classes, "owner": owner}.items() if k not in spec.callers}
    refused["terminal login"] = door.login(owner)
    denied(send, refused, 403, spec.codes)
    for caller, client in _callers(door, owner, classes, spec, states).items():
        state = states[1 + spec.callers.index(caller)]
        got = spec.send(client, origin, state)
        assert got.status_code == spec.success, (name, caller, got.status_code, got.text[:160])
        assert spec.check(got), (name, caller)
        assert spec.after(owner, state), (name, caller)


@pytest.mark.parametrize("name", list(ROUTES))
def test_the_door_of_a_user_or_lead_route(real_door, name) -> None:  # type: ignore[no-untyped-def]
    check(real_door, name)


@pytest.mark.parametrize("name", ["leads-plan", "leads"])
def test_the_owners_session_without_an_origin_is_refused_on_the_lead_routes(
    real_door, name
) -> None:  # type: ignore[no-untyped-def]
    """A click from the web app: the OWNER's signed-in session with NO Origin header is `403 origin_required` (`require_owner_session`), and nothing is made."""
    owner = real_door.session(OWNER_ID, "admin")
    spec = ROUTES[name]
    (state,) = spec.make(real_door, owner, {"origin": real_door.origin}, 1)
    got = spec.send(owner, {}, state)
    assert got.status_code == 403 and error_code(got) == "origin_required", (
        got.status_code,
        got.text[:160],
    )
    assert owner.get(f"/api/projects/{state['fields']['projectSlug']}").status_code == 404


def test_the_owners_session_may_not_make_or_change_people_without_an_origin(real_door) -> None:  # type: ignore[no-untyped-def]
    """CL-642 step 2 (this test pinned the step before it): `POST /users` and `PATCH /users/{id}` have no Origin guard of their own; the owner's session without an Origin is
    now refused by the global rule (`AuthGuard`): `403 origin_required`, and nothing is made or changed (the same requests WITH the web app's Origin then succeed)."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    body = {"id": "noorigin", "displayName": "No Origin", "role": "member"}
    made = owner.post("/api/users", json=body)
    assert made.status_code == 403 and error_code(made) == "origin_required"
    assert all(u["id"] != "noorigin" for u in owner.get("/api/users").json()["users"])
    assert owner.post("/api/users", json=body, headers=origin).status_code == 201
    changed = owner.patch("/api/users/noorigin", json={"displayName": "Still"})
    assert changed.status_code == 403 and error_code(changed) == "origin_required"
    shown = {u["id"]: u for u in owner.get("/api/users").json()["users"]}
    assert shown["noorigin"]["displayName"] == "No Origin"


def test_nobody_changes_the_owner_the_owner_included_and_nobody_sets_their_own_password_here(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """The domain's own rules behind the door (`user_access`): another admin cannot touch the owner (`owner_only`); not even the owner demotes or disables the owner (`409 owner_protected`:
    the installation would have no owner); an account's own password is not set through this route (`validation_error`); and the owner's own id is never created."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    admin = door.session("ann", "admin")
    origin = {"origin": door.origin}
    taken = admin.patch(f"/api/users/{OWNER_ID}", json={"displayName": "Mine now"}, headers=origin)
    assert taken.status_code == 403 and error_code(taken) == "owner_only"
    for body in ({"disabled": True}, {"role": "member"}):
        kept = owner.patch(f"/api/users/{OWNER_ID}", json=body, headers=origin)
        assert kept.status_code == 409 and error_code(kept) == "owner_protected", body
    own = owner.patch(
        f"/api/users/{OWNER_ID}", json={"password": secrets.token_urlsafe(18)}, headers=origin
    )
    assert own.status_code == 400 and error_code(own) == "validation_error"
    renamed = admin.patch("/api/users/ann", json={"displayName": "Ann B"}, headers=origin)
    assert renamed.status_code == 200  # an ordinary admin edits their OWN display name (admitted)
    assert renamed.json()["user"]["displayName"] == "Ann B"
    squat = owner.post(
        "/api/users",
        json={"id": OWNER_ID, "displayName": "Owner again", "role": "member"},
        headers=origin,
    )
    assert squat.status_code == 403 and error_code(squat) == "owner_only"


def test_an_admin_may_set_a_members_password_and_it_is_hashed_on_the_logins_own_pool(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """The password hash runs on an in-process pool; the member can then sign in with a password generated here and never printed or compared."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    origin = {"origin": door.origin}
    (state,) = _people("pw", "member")(door, owner, origin, 1)
    password = secrets.token_urlsafe(18)
    done = owner.patch(_member(state), json={"password": password}, headers=origin)
    assert done.status_code == 200 and done.json()["user"]["hasPassword"] is True
    signed_in = door.anonymous().post(
        "/api/auth/login", json={"id": state["id"], "password": password}, headers=origin
    )
    assert signed_in.status_code == 200


FULL_CONFIG = {
    "_config": ""
}  # a world on the repository's full config (project types and their automation drafts), the default being this module's `generic`


@pytest.mark.parametrize("real_door", [FULL_CONFIG], ids=["full-config"], indirect=True)
def test_a_lead_made_with_install_drafts_reads_the_types_drafts_and_writes_draft_rows_only(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """`installDrafts` on lead creation: the plan READS the repository's draft file for the project's type and the click installs exactly that snapshot as DRAFT ROWS (switched off). It
    reads config and skills and writes rows: the test's own HOME is still EMPTY afterwards and no process was started or connection made (the failing fakes and the shared guard)."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    origin = {"origin": door.origin}
    host_id = this_computer(door)
    fields = {**_fields(door, 0, host_id), "projectType": "development", "installDrafts": True}
    card = owner.post("/api/leads/plan", json=fields, headers=origin)
    assert card.status_code == 200, card.status_code
    planned = card.json()["drafts"]
    assert (
        card.json()["problems"] == [] and planned
    )  # the type has drafts, listed by name on the card
    made = owner.post(
        "/api/leads", json={**fields, "planDigest": card.json()["digest"]}, headers=origin
    )
    assert made.status_code == 201, made.status_code
    assert made.json()["drafts"] is not None
    stored = owner.get(f"/api/projects/{fields['projectSlug']}/automations")
    assert stored.status_code == 200
    rows = stored.json()["automations"]  # the STORED rows, read through the product
    assert sorted(row["name"] for row in rows) == sorted(
        planned
    )  # exactly the planned drafts exist, by name
    assert {row["state"] for row in rows} == {
        "draft"
    }  # as the domain makes them: drafts, nothing switched on
    assert (
        stored.json()["settings"]["enabled"] is False
    )  # the project's automations switch is untouched (OFF)
    assert owner.get(f"/api/projects/{fields['projectSlug']}").status_code == 200
    assert list(Path(os.environ["HOME"]).iterdir()) == []  # nothing was installed under HOME


# -- the setup routes: public, once, in time ---------------------------------------------------------------------------------------------------------------------


def _limited_keys(route: str) -> dict[str, tuple[int, str] | None]:
    """The `limited-key` lines of docs/route-access.txt for one route: the key kinds the global guard answers itself on a public route (None: treated as anonymous)."""
    text = (Path(__file__).resolve().parents[3] / "docs" / "route-access.txt").read_text()
    found: dict[str, tuple[int, str] | None] = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if (
            len(fields) > 3
            and fields[0] == "POST"
            and fields[1] == route
            and fields[2] == "limited-key"
        ):
            kind, _, answer = fields[3].partition(": ")
            found[kind] = (
                None if answer == "anonymous" else (int(answer.split()[0]), answer.split()[1])
            )
    return found


KEY_KIND = {
    "builder key": "builder",
    "gate-sync key": "gate-sync",
    "host key": "host",
    "probe key": "probe",
    "reader key": "reader",
    "viewer key": "viewer",
}


def _the_guards_word_or(classes, listed, otherwise):  # type: ignore[no-untyped-def]
    """Per class: what route-access lists for its kind (the guard answers it), else `otherwise` (the route's own answer)."""
    return {
        name: (
            listed[KEY_KIND[name]]
            if KEY_KIND.get(name) in listed and listed[KEY_KIND[name]]
            else otherwise
        )
        for name in classes
    }


def _setup_body(token):  # type: ignore[no-untyped-def]
    return {"token": token, "id": OWNER_ID, "name": "Owner", "password": secrets.token_urlsafe(18)}


def test_setup_admin_makes_the_first_admin_once_and_only_with_the_issued_token(
    real_door, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """A fresh install (setup open, no person): a host key is refused by the guard BEFORE the route and does not use the token up; a well-formed token that was never issued is refused and
    does not close setup; the issued token makes the first admin (201, the session and device cookies, never compared); the same token again is `409 setup_done`, and so is every caller."""
    door = real_door
    anonymous = door.anonymous()
    monkeypatch.setattr(earlier_copies, "newest_day", lambda *_: "2026-11-18")
    before = anonymous.get("/api/setup/status").json()
    assert (before["needsSetup"], before["earlierCopy"]) == (True, "2026-11-18")
    token, _ = setup_token.issue(
        door.db, ttl_s=600
    )  # the product's own issue, as `crewhub service setup-code` asks it
    via_host = door.host_key().post("/api/setup/admin", json=_setup_body(token))
    assert via_host.status_code == 403 and error_code(via_host) == "host_not_allowed"
    other = token[:-1] + ("A" if token[-1] != "A" else "B")  # well formed, never issued
    stranger = anonymous.post("/api/setup/admin", json=_setup_body(other))
    assert stranger.status_code == 401 and error_code(stranger) == "setup_token_invalid"
    assert anonymous.get("/api/setup/status").json()["needsSetup"] is True
    made = anonymous.post("/api/setup/admin", json=_setup_body(token))
    assert made.status_code == 201, made.status_code
    assert made.json()["user"]["role"] == "admin"
    assert sorted(made.cookies.keys()) == ["chl_device", "chl_session"]
    after = anonymous.get("/api/setup/status").json()
    assert (after["needsSetup"], after["earlierCopy"]) == (False, None)  # nothing for a stranger
    again = anonymous.post("/api/setup/admin", json=_setup_body(token))
    assert again.status_code == 409 and error_code(again) == "setup_done"


def test_after_setup_every_class_gets_the_closed_answer_or_the_guards_own_refusal(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """The route is public: credentials are never resolved, so once setup is done every caller (the owner, a member, a lead key, a terminal login) gets `409 setup_done`, except the key kinds
    the global guard answers itself (docs/route-access.txt `limited-key` lines, read here: builder, gate-sync, reader, viewer `forbidden`; host `host_not_allowed`; probe is anonymous); a terminal login is `pairing_not_allowed` (it opens its own routes only)."""
    door = real_door
    token, _ = setup_token.issue(
        door.db, ttl_s=600
    )  # issued while setup is open; the persons made below close it
    owner, origin, classes = half_door(door, "keys")
    everyone = {
        "anonymous": door.anonymous(),
        **classes,
        "member": door.session("bob", "member"),
        "owner": owner,
        "terminal login": door.login(owner),
    }
    listed = _limited_keys("/api/setup/admin")
    assert set(listed) == {"builder", "gate-sync", "host", "probe", "reader", "viewer"} | {
        "terminal-login",
        "admin-scope",
        "owner-session",
    }  # CL-607: the file drives every kind of caller through the guard
    assert (
        listed["terminal-login"] == TERMINAL_LOGIN
    )  # what the file says is what the real door answers
    want = {
        **_the_guards_word_or(everyone, listed, (409, "setup_done")),
        "terminal login": TERMINAL_LOGIN,
    }
    for name, client in everyone.items():
        got = client.post("/api/setup/admin", json=_setup_body(token), headers=origin)
        assert (got.status_code, error_code(got)) == want[name], (name, got.status_code)


@pytest.mark.parametrize("real_door", [SERVICE], ids=["service"], indirect=True)
def test_the_setup_code_is_handed_over_the_unix_socket_only_and_only_while_setup_is_open(
    real_door, caplog
) -> None:  # type: ignore[no-untyped-def]
    """`POST /service/setup-code` on the service profile: a request on the TCP listener (the server address has a port) is `404 not_found` for everyone; on the unix socket, with setup open
    and no credential, a code in the model's JSON (never logged; used here and never compared) that really opens setup; after setup `409 setup_done`."""
    door = real_door
    caplog.set_level("DEBUG")
    tcp = door.anonymous().post("/api/service/setup-code")
    assert tcp.status_code == 404 and error_code(tcp) == "not_found"
    status, body = _on_the_unix_socket(door, "/api/service/setup-code")
    handed = (
        status == 200
    )  # booleans are computed OUTSIDE the asserts: the code is never in an asserted expression or a failure message
    assert handed, "the unix socket did not hand a code over while setup is open"
    code = json.loads(body)["code"]
    well_formed = re.fullmatch(setup_token.TOKEN_RE.pattern, code) is not None
    assert well_formed, "the code is not in the setup code's format"
    logged = any(code in record.getMessage() for record in caplog.records)
    assert not logged, "the code was written to a log"  # issued, and never written to a log
    made = door.anonymous().post("/api/setup/admin", json=_setup_body(code))
    opened = made.status_code == 201
    assert opened, "the code did not open setup"
    status, body = _on_the_unix_socket(door, "/api/service/setup-code")
    closed = status == 409 and b"setup_done" in body
    assert closed, "after setup the socket does not answer setup_done"
    echoed = code.encode() in body
    assert not echoed, "the closed answer repeats the code"


@pytest.mark.parametrize("real_door", [SERVICE], ids=["service"], indirect=True)
def test_the_setup_code_route_tells_every_class_on_the_tcp_listener_404_or_the_guards_refusal(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """Once a person exists every class can be made. On the TCP listener the route does not exist for them either (`404 not_found`), except the key kinds the global guard answers itself
    (docs/route-access.txt `limited-key` lines: builder, gate-sync, reader, viewer `forbidden`; host `host_not_allowed`; probe is anonymous)."""
    door = real_door
    owner, origin, classes = half_door(door, "keys")
    everyone = {
        "anonymous": door.anonymous(),
        **classes,
        "member": door.session("bob", "member"),
        "owner": owner,
        "terminal login": door.login(owner),
    }
    want = {
        **_the_guards_word_or(
            everyone, _limited_keys("/api/service/setup-code"), (404, "not_found")
        ),
        "terminal login": TERMINAL_LOGIN,
    }
    for name, client in everyone.items():
        got = client.post("/api/service/setup-code", headers=origin)
        assert (got.status_code, error_code(got)) == want[name], (name, got.status_code)


def test_a_plain_server_has_no_setup_code_route_even_on_the_unix_socket(real_door) -> None:  # type: ignore[no-untyped-def]
    status, body = _on_the_unix_socket(real_door, "/api/service/setup-code")
    assert status == 404, status


def _on_the_unix_socket(door, path):  # type: ignore[no-untyped-def]
    """One POST as the API's unix socket delivers it: the ASGI scope's server address is a path with no port (a client cannot set it). Driven on the world's own loop."""
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path, "raw_path": path.encode(), "query_string": b"",
        "headers": [(b"host", b"localhost"), (b"content-length", b"0")], "client": None, "server": (str(Path("/x/api.sock")), None), "scheme": "http", "root_path": "",
    }  # fmt: skip
    sent: list[dict] = []  # type: ignore[type-arg]

    async def run() -> None:
        async def receive() -> dict:  # type: ignore[type-arg]
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:  # type: ignore[type-arg]
            sent.append(message)

        await door.app(scope, receive, send)

    door.portal.call(run)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def test_the_six_routes_are_the_guards_route_access_lists() -> None:
    text = (Path(__file__).resolve().parents[3] / "docs" / "route-access.txt").read_text()
    guards = {
        (f[0], f[1]): f[3]
        for f in (line.split("\t") for line in text.splitlines() if not line.startswith("#"))
        if len(f) > 3 and f[2] == "guard"
    }
    wanted = {
        ("POST", "/api/users"): "require_admin",
        ("PATCH", "/api/users/{user_id}"): "require_admin",
        ("POST", "/api/leads"): "require_owner_session",
        ("POST", "/api/leads/plan"): "require_owner_session",
        ("POST", "/api/setup/admin"): "setup_of",
        ("POST", "/api/service/setup-code"): "-",
    }
    for key, guard in wanted.items():
        assert guard in guards[key], (key, guards[key])
