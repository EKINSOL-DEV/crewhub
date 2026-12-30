"""CL-610.9 (owner delegations): the 9 WRITE routes that decide who may act FOR the owner, and the Claude account settings, that no test sent through the real door:

    POST /api/owner-requests/{id}/approve, /execute, /pane       POST /api/delegations/{id}/confirm, /decline
    POST /api/cli-logins/me/revoke, /api/cli-logins/{id}/revoke  PUT  /api/claude-accounts/{id}, /api/claude-accounts/{id}/check

with `real_door` (nothing overridden). One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes or domain functions (no SQL row), how it is called,
who succeeds, the real code of each class it refuses and what a success is. `check` (this module's own, because three of the routes are opened to a TERMINAL LOGIN, which
`door_checks.check_route` has no half for) runs: no credential is 401; every class the route is not open to is refused with its real code; every class it IS open to gets the
route's own success, each on a state of its own.

Who may call (docs/route-access.txt AND the domain behind each guard; they agree):
- `approve`, `login revoke`: the OWNER's signed-in session WITH an Origin (`owner_session_with_origin`). A lead key and a member and another admin are `owner_only`, a terminal login
  `pairing_not_allowed`, a host key `host_not_allowed`, every other class `forbidden`.
- `execute`, `pane`, `me revoke`: a TERMINAL LOGIN (`require_pairing`) and nobody else: every other class, the owner's own session included, is `forbidden` at the guard (a
  person's session sends the web app's Origin here, `_as_sent`: without one it is `origin_required` first, CL-642). `execute` and `pane` are the login's OWN request: another
  terminal login is `404 not_found`.
- `confirm`, `decline` (a delegated write): the OWNER's session, judged in the DOMAIN (`require_owner`: a member is `forbidden`, another admin `owner_only`); every key class is
  refused by the guard (`forbidden`). No Origin guard of their own; since CL-642 step 2 the global rule refuses a session write without an Origin (`origin_required`).
- `claude-accounts/{id}` (the label and directory of an account): the owner (`require_admin`, then the domain's `require_owner`: another admin `owner_only`, a member `forbidden`).
- `claude-accounts/{id}/check` (what `crewhub accounts check` found): a human ADMIN (the owner, another admin) and the crewhub lead's ADMIN key (`require_admin_or_lead`).

NOTHING OUTSIDE THE DATABASE IS REACHED. Read from `routers/owner_requests.py`, `cli_logins.py`, `inventory.py`, `agents.py` and `domain/owner_requests.py`, `delegations.py`, `host_tasks.py`,
`approval_context.py`, `agent_admin.py`, `agents.py` (`update_account`), `account_checks`, `auth/cli_logins.py`: every `execute` runs inside one database transaction (here
`project.lead` and `lead.new`: rows, an audit entry, an in-process event); `pane` writes a pane name into a lane row; a claude account is a LABEL and a DIRECTORY NAME stored as data
(the server never opens the folder), and the check route stores the word and the organisation fingerprint the CLIENT sends: the program that looks at a real credentials file
(`crewhub accounts check`) is the host client, never started here. No `subprocess`, `socket`, `http`, file read or write is reachable. `NEVER_CALLED` replaces every outside
function with a fake that FAILS the test (named in the PR body), on top of the shared door guard and the live-paths guard, which now forbids the real home's `~/.claude`,
`~/.claude-flowz` and `~/.claude.json` (a Claude account in a test lives only under its own temp HOME). No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import builtins
import io
import os
import sys
import types
from dataclasses import dataclass, field
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.service import SESSION_COOKIE
from crewhub_loops.domain import delegations
from crewhub_loops.domain.tx import write_tx
from door_checks import credential_classes, denied, error_code
from owner_id import OWNER_ID

PROJECT = "crewhub-loops"
ACCOUNT = "/api/claude-accounts/1"  # the standard account: always there, no folder

# Every outside function these routes (and the state they need) can reach, replaced by a fake that FAILS the test when it is called. Nothing below is reached today: tripwires.
NEVER_CALLED = (
    "socket.socket.connect",  # every outgoing connection: Anthropic, a host, the network
    "socket.socket.connect_ex",
    "socket.create_connection",
    "http.client.HTTPConnection.connect",
    "http.client.HTTPSConnection.connect",
    "urllib.request.urlopen",
    "pty.fork",  # a terminal for a CLI
    "pty.openpty",
    "os.openpty",
)
CREDENTIAL_NAMES = (
    ".credentials.json",
    ".claude.json",
)  # a Claude account's own files: the server never reads one, wherever it lies
CALLS: list[str] = []


def _credentials(path: object) -> bool:
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    return isinstance(path, (str, os.PathLike)) and os.fspath(path).endswith(CREDENTIAL_NAMES)


@pytest.fixture(autouse=True)
def _nothing_reaches_outside_work(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Per test: the failing fakes. `open` and `os.open` refuse a Claude account file by NAME (every other path goes through); `import crewhub` (the host client, which runs
    `crewhub accounts check` against a real credentials file and the Claude CLI) is a module that fails on any use."""
    CALLS.clear()

    def refuse(name: str):  # type: ignore[no-untyped-def]
        def fake(*args, **kwargs):  # type: ignore[no-untyped-def]
            CALLS.append(name)
            raise AssertionError(
                f"{name} was called: an owner or account route reached outside work"
            )

        return fake

    for name in NEVER_CALLED:
        monkeypatch.setattr(name, refuse(name))
    for owner_module, attribute in (
        (builtins, "open"),
        (io, "open"),
        (os, "open"),
    ):  # `io.open` is what `Path.open`, `read_text` and `write_text` call
        real = getattr(owner_module, attribute)

        def guarded(
            path, *args, _real=real, _name=f"{owner_module.__name__}.{attribute}", **kwargs
        ):  # type: ignore[no-untyped-def]
            if _credentials(path):
                CALLS.append(f"{_name}({path!r})")
                raise AssertionError(f"{_name} was called on a Claude account file: {path!r}")
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(owner_module, attribute, guarded)

    class HostClient(types.ModuleType):
        def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
            if name.startswith("__"):
                raise AttributeError(name)
            CALLS.append(f"crewhub.{name}")
            raise AssertionError(f"crewhub.{name}: the host client ran inside the API process")

    monkeypatch.setitem(sys.modules, "crewhub", HostClient("crewhub"))
    yield
    assert not CALLS, CALLS


# -- state, made by the product ---------------------------------------------------------------------------------------------------------------------------------


def _requests(door, owner, o, n, *, operation="project.lead", approved=False, executed=False):  # type: ignore[no-untyped-def]
    """n owner requests, each asked by a terminal login of its own (made as the product makes one) and, as asked, approved by the owner's click and executed by the login.
    `project.lead` changes the project's lead (a row); `lead.new` makes an agent, its key and its lane and leaves a pane to be recorded once."""
    door.make_agent("worker", "lead")
    states = []
    for i in range(n):
        terminal = door.login(owner)
        if operation == "project.lead":
            context = terminal.get("/api/owner-requests/context/project", params={"slug": PROJECT})
            assert context.status_code == 200, context.status_code
            payload = {"slug": PROJECT, "revision": context.json()["revision"], "leadId": "worker"}
        else:
            payload = {
                "name": f"newlead{i}",
                "session": "door",
                "kind": "claude",
                "model": "opus",
                "effort": "high",
                "cwd": f"{os.environ['CHL_AGENT_HOME']}/newlead{i}",
                "accountId": 1,
                "keyDigest": f"{i + 1:02x}" * 32,
            }
        asked = terminal.post(
            "/api/owner-requests", json={"operation": operation, "payload": payload}
        )
        assert asked.status_code == 201, (asked.status_code, asked.text[:160])
        state = {
            "login": terminal,
            "id": asked.json()["request"]["id"],
            "name": payload.get("name"),
        }
        if approved or executed:
            click = owner.post(f"/api/owner-requests/{state['id']}/approve", headers=o)
            assert click.status_code == 200, (click.status_code, click.text[:160])
        if executed:
            done = terminal.post(f"/api/owner-requests/{state['id']}/execute")
            assert done.status_code == 200, (done.status_code, done.text[:160])
        states.append(state)
    return states


def _logins(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n terminal logins, with the id each one is known by (`GET /api/cli-logins/me`)."""
    states = []
    for _ in range(n):
        terminal = door.login(owner)
        me = terminal.get("/api/cli-logins/me")
        assert me.status_code == 200, me.status_code
        states.append({"login": terminal, "id": me.json()["loginId"]})
    return states


def _delegations(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n delegated writes waiting for the owner's click: the owner writes to the crewhub lead (the product's DM route) and the lead's bound request is made by the product's
    `delegations.bind` (what its admin-key write does, which answers `confirmation_required`)."""
    lead = Principal(
        id="loop-lead",
        kind="agent",
        display_name="loop-lead",
        via="key",
        agent_role="lead",
        key_scope="admin",
    )
    if not door.db.query_one(
        "SELECT 1 FROM agents WHERE principal_id = 'loop-lead' AND is_crewhub_lead = 1"
    ):
        door.key(
            "x", "lead", scope="admin"
        )  # the product's road that makes `loop-lead` the crewhub lead and gives it an admin-scope key
    states = []
    for i in range(n):
        sent = owner.post(
            "/api/dm/threads/loop-lead/messages",
            json={"clientId": f"door-{i}", "bodyMarkdown": f"create the agent fs-{i}"},
            headers=o,
        )
        assert sent.status_code == 200, (sent.status_code, sent.text[:160])
        with write_tx(door.db, door.state.bus) as tx:
            row = delegations.bind(
                tx,
                lead,
                OWNER_ID,
                message_id=sent.json()["message"]["id"],
                action="agents.create",
                target_id=f"fs-{i}",
                target_name=f"fs-{i}",
                payload={
                    "name": f"fs-{i}",
                    "display_name": f"fs-{i}",
                    "herdr_session": "s",
                    "role": "lead",
                    "external": False,
                    "reader": False,
                    "viewer": False,
                },
                revision=None,
            )
        states.append({"id": str(row["id"])})
    return states


def _nothing(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


def _gone(client, path):  # type: ignore[no-untyped-def]
    """The login is ended: its own next call is 401."""
    return client.get(path).status_code == 401


def _as_sent(client, o):  # type: ignore[no-untyped-def]
    """The headers a caller sends on a terminal login's own route: a person's SESSION is a browser and sends the web app's Origin, so the route's OWN refusal is
    what is judged (CL-642 step 2: without one the global guard answers `origin_required` first); a key or a terminal login sends none, as the CLI does."""
    return o if SESSION_COOKIE in client.cookies else {}


@dataclass(frozen=True)
class Door:
    make: Any  # (door, owner, origin, n) -> n states
    send: Any  # (client, origin, state) -> response
    callers: tuple[str, ...] = (
        "owner",
    )  # who succeeds, each on a state of its own: "owner", "another admin", "lead admin key", "terminal login" (the state's own login)
    success: int = 200
    codes: dict[str, str] = field(
        default_factory=dict
    )  # the real code of a class refused by a rule of its own (else CLASS_CODES, else `forbidden`)
    others: dict[str, tuple[int, str]] = field(
        default_factory=dict
    )  # extra callers refused with another status: name -> (status, code)
    check: Any = lambda response: True
    after: Any = lambda owner, state: True


OWNER_ONLY = {
    "lead key": "owner_only",
    "member": "owner_only",
    "another admin": "owner_only",
}  # the owner's click: `owner_session`; the lead admin key is `forbidden` at the guard
ROUTES: dict[str, Door] = {
    "approve": Door(
        lambda door, owner, o, n: _requests(door, owner, o, n),
        lambda c, o, s: c.post(f"/api/owner-requests/{s['id']}/approve", headers=o),
        codes=OWNER_ONLY,
        check=lambda r: r.json()["request"]["state"] == "approved",
        after=lambda owner, s: s["id"] not in str(owner.get("/api/owner-requests/pending").json()),
    ),
    "execute": Door(  # the approved change, once: the project's lead is now `worker`
        lambda door, owner, o, n: _requests(door, owner, o, n, approved=True),
        lambda c, o, s: c.post(f"/api/owner-requests/{s['id']}/execute", headers=_as_sent(c, o)),
        callers=("terminal login",),
        others={"another terminal login": (404, "not_found")},
        check=lambda r: r.json()["result"]["project"] == PROJECT,
        after=lambda owner, s: (
            owner.get(f"/api/projects/{PROJECT}").json()["project"]["lead"]["id"] == "worker"
        ),
    ),
    "pane": Door(  # the pane of the lead the login created, recorded once
        lambda door, owner, o, n: _requests(door, owner, o, n, operation="lead.new", executed=True),
        lambda c, o, s: c.post(
            f"/api/owner-requests/{s['id']}/pane", json={"pane": "w1:p1"}, headers=_as_sent(c, o)
        ),
        callers=("terminal login",),
        others={"another terminal login": (404, "not_found")},
        check=lambda r: r.json()["pane"] == "w1:p1",
    ),
    "confirm": Door(  # the owner's click on a delegated write; the lead retries it afterwards
        _delegations,
        lambda c, o, s: c.post(f"/api/delegations/{s['id']}/confirm", headers=o),
        codes={"another admin": "owner_only"},
        check=lambda r: r.json()["delegation"]["confirmedAt"] is not None,
    ),
    "decline": Door(
        _delegations,
        lambda c, o, s: c.post(f"/api/delegations/{s['id']}/decline", headers=o),
        codes={"another admin": "owner_only"},
        check=lambda r: r.json()["delegation"]["declinedAt"] is not None,
    ),
    "withdraw": Door(
        _delegations,
        lambda c, o, s: c.post(f"/api/delegations/{s['id']}/withdraw", headers=o),
        codes={"another admin": "owner_only"},
        check=lambda r: r.json() == {"outcome": "withdrawn"},
    ),
    "me-revoke": Door(  # a terminal ends its OWN login (`crewhub logout`)
        _logins,
        lambda c, o, s: c.post("/api/cli-logins/me/revoke", headers=_as_sent(c, o)),
        callers=("terminal login",),
        success=204,
        after=lambda owner, s: _gone(s["login"], "/api/cli-logins/me"),
    ),
    "login-revoke": Door(  # the owner ends a login by its id
        _logins,
        lambda c, o, s: c.post(f"/api/cli-logins/{s['id']}/revoke", headers=o),
        success=204,
        codes=OWNER_ONLY,
        after=lambda owner, s: _gone(s["login"], "/api/cli-logins/me"),
    ),
    "account": Door(  # the label and directory of an account (the standard one: no folder)
        _nothing,
        lambda c, o, s: c.put(ACCOUNT, json={"label": "Standard", "configDir": None}, headers=o),
        codes={"another admin": "owner_only"},
        check=lambda r: r.json()["account"]["label"] == "Standard",
    ),
    "account-check": Door(  # what `crewhub accounts check` found: the word and a fingerprint, stored as sent
        _nothing,
        lambda c, o, s: c.put(
            f"{ACCOUNT}/check", json={"state": "signed_in", "orgKey": "a" * 12}, headers=o
        ),
        callers=("owner", "another admin", "lead admin key"),
    ),
}


def _callers(door, owner, classes, spec, states):  # type: ignore[no-untyped-def]
    got = {}
    for name, state in zip(spec.callers, states[1:], strict=True):
        got[name] = (
            state["login"] if name == "terminal login" else {"owner": owner, **classes}[name]
        )
    return got


def check(door, name):  # type: ignore[no-untyped-def]
    spec = ROUTES[name]
    owner = door.session(OWNER_ID, "admin")
    origin = {"origin": door.origin}
    classes = credential_classes(
        door, owner, terminal_login=False
    )  # the key classes, a member and another admin
    states = spec.make(
        door, owner, origin, 1 + len(spec.callers)
    )  # the first is the state every refusal is sent against; each succeeding caller has its own
    send = lambda client: spec.send(client, origin, states[0])
    denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    refused = {k: v for k, v in {**classes, "owner": owner}.items() if k not in spec.callers}
    if "terminal login" not in spec.callers:
        refused["terminal login"] = door.login(owner)
    for caller, (status, code) in spec.others.items():
        denied(send, {caller: door.login(owner)}, status, code)
    denied(send, refused, 403, spec.codes)
    for caller, client in _callers(door, owner, classes, spec, states).items():
        state = states[1 + spec.callers.index(caller)]
        got = spec.send(client, origin, state)
        assert got.status_code == spec.success, (name, caller, got.status_code, got.text[:160])
        assert spec.check(got), (name, caller)
        assert spec.after(owner, state), (name, caller)


CASES = list(ROUTES)


@pytest.mark.parametrize("name", CASES)
def test_the_door_of_an_owner_or_delegation_route(real_door, name) -> None:  # type: ignore[no-untyped-def]
    check(real_door, name)


@pytest.mark.parametrize("name", CASES)
def test_the_owners_session_without_an_origin_is_refused_where_the_click_needs_one(
    real_door, name
) -> None:  # type: ignore[no-untyped-def]
    """The owner's click is a click from the web app. Here the OWNER's signed-in session sends the route's own prepared request with NO Origin header: `403 origin_required`
    (`owner_session_with_origin` where the route has it, else the global rule of CL-642 step 2: every route of the table), and nothing is changed."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    spec = ROUTES[name]
    (state,) = spec.make(real_door, owner, origin, 1)
    got = spec.send(owner, {}, state)
    assert got.status_code == 403 and error_code(got) == "origin_required", (
        got.status_code,
        got.text[:160],
    )
    assert state.get("id") is None or not _was_acted_on(owner, name, state)


def _was_acted_on(owner, name, state):  # type: ignore[no-untyped-def]
    if name == "approve":
        return state["id"] not in str(owner.get("/api/owner-requests/pending").json())
    return False


def test_the_owner_may_not_call_these_routes_without_an_origin_any_more(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """CL-642 step 2 (this test pinned the step before it): `confirm`, `decline`, `PUT /claude-accounts/{id}` and its `check` have no Origin guard of their own, and the
    owner's session without an Origin is now refused by the global rule (`AuthGuard`): `403 origin_required`, and nothing is used up: the same click WITH the web app's
    Origin then succeeds on the same delegation."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    first, second = _delegations(real_door, owner, origin, 2)
    sends = (
        lambda h: owner.post(f"/api/delegations/{first['id']}/confirm", headers=h),
        lambda h: owner.post(f"/api/delegations/{second['id']}/decline", headers=h),
        lambda h: owner.put(ACCOUNT, json={"label": "Standard", "configDir": None}, headers=h),
        lambda h: owner.put(
            f"{ACCOUNT}/check", json={"state": "signed_in", "orgKey": "a" * 12}, headers=h
        ),
    )
    for send in sends:
        refused = send({})
        assert refused.status_code == 403 and error_code(refused) == "origin_required"
    for send in sends:
        assert send(origin).status_code == 200


def test_a_pending_request_is_not_executable_and_a_second_execute_is_refused(real_door) -> None:  # type: ignore[no-untyped-def]
    """The login's own execute: before the owner's click `409 not_approved`; after it, once (`200`); the second `409 request_used`. Nothing runs twice."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    (state,) = _requests(real_door, owner, origin, 1)
    execute = lambda: state["login"].post(f"/api/owner-requests/{state['id']}/execute")
    first = execute()
    assert first.status_code == 409 and error_code(first) == "not_approved"
    assert (
        owner.post(f"/api/owner-requests/{state['id']}/approve", headers=origin).status_code == 200
    )
    assert execute().status_code == 200
    again = execute()
    assert again.status_code == 409 and error_code(again) == "request_used"


def test_the_account_check_only_records_what_the_client_sends_and_a_folder_is_never_opened(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """`PUT /claude-accounts/{id}` stores a directory NAME; the check route stores the client's word and fingerprint. Neither looks at a folder or a credentials file (the failing fakes
    and the live-paths guard would fail this test): an account whose folder does not exist is saved as given and a check of it says what the client said."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    folder = f"{os.environ['CHL_AGENT_HOME']}/no-such-account-folder"
    assert not os.path.exists(folder)
    renamed = owner.put(ACCOUNT, json={"label": "Standard", "configDir": folder}, headers=origin)
    assert renamed.status_code == 200 and renamed.json()["account"]["configDir"] == folder
    checked = owner.put(f"{ACCOUNT}/check", json={"state": "folder_missing"}, headers=origin)
    assert checked.status_code == 200
    assert not os.path.exists(folder)  # nothing was made either


def test_a_claude_account_file_is_refused_by_name_however_it_is_opened(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The credential tripwire BITES for every way Python opens a file: `open`, `io.open`, `os.open`, `Path.open`, `Path.read_text` and `Path.write_text` (the last four go through `io.open`).
    The files are named in the test's own temp folder; the refused open never reaches them. What the fakes recorded is taken back, so the fixture's own check at the teardown passes."""
    named = tmp_path / ".credentials.json"
    other = tmp_path / ".claude.json"
    for operation in (
        lambda: open(named),
        lambda: io.open(other, "w"),  # noqa: UP020  (the point: `io.open` is its own name, patched on its own)
        lambda: os.open(named, os.O_RDONLY),
        lambda: named.open(),
        lambda: named.read_text(),
        lambda: other.write_text("{}"),
    ):
        with pytest.raises(AssertionError, match="Claude account file"):
            operation()
    assert len(CALLS) == 6
    assert not named.exists() and not other.exists()  # nothing was created by a refused open
    (tmp_path / "settings.json").write_text("free")  # any other name goes through
    assert (tmp_path / "settings.json").read_text() == "free"
    CALLS.clear()


def test_the_terminal_routes_are_the_nine_of_route_access_on_the_expected_doors() -> None:
    """The table names nine routes and docs/route-access.txt lists each one with the guard this module's doors assume."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[3] / "docs" / "route-access.txt").read_text()
    lines = [line.split("\t") for line in text.splitlines() if not line.startswith("#")]
    guards = {(f[0], f[1]): f[3] for f in lines if len(f) > 3 and f[2] == "guard"}
    wanted = {
        ("POST", "/api/owner-requests/{request_id}/approve"): "owner_session_with_origin",
        ("POST", "/api/owner-requests/{request_id}/execute"): "require_pairing",
        ("POST", "/api/owner-requests/{request_id}/pane"): "require_pairing",
        ("POST", "/api/cli-logins/me/revoke"): "require_pairing",
        ("POST", "/api/cli-logins/{login_id}/revoke"): "owner_session_with_origin",
        ("PUT", "/api/claude-accounts/{account_id}"): "require_admin",
        ("PUT", "/api/claude-accounts/{account_id}/check"): "require_admin_or_lead",
        ("POST", "/api/delegations/{ident}/confirm"): "current_principal",
        ("POST", "/api/delegations/{ident}/decline"): "current_principal",
        ("POST", "/api/delegations/{ident}/withdraw"): "current_principal",
    }
    assert len(wanted) == len(ROUTES) == 10
    for key, guard in wanted.items():
        assert guard in guards[key], (key, guards[key])
    assert all("require_pairing" not in guards[k] for k in wanted if "owner_session" in wanted[k])
