"""`auth/still.py`: a change looks again, at saving, whether the right it came with still holds. In memory: with `held` something
else happens before it saves. A change that is refused saves nothing, and its answer says so."""

import re
import sqlite3
from contextlib import suppress
from contextvars import Context, copy_context
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import ended_sessions, still
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.db.connection import still_holds
from crewhub_loops.domain import (
    agent_admin,
    desktop_trust,
    host_tasks,
    plugin_reviews,
    report_export,
    role_changes,
)
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.fault_record import NOTHING_SAVED
from owner_id import OWNER_ID
from test_real_door_desktop import SETTINGS
from test_real_door_roles_roads import ok
from test_real_door_roles_roads import owner as owner  # noqa: PLC0414 - the fixture

HERE = "crewhub-loops"
TICKET = ("POST", "/api/tickets", {"project": HERE, "title": "one"})
PERSON = ("POST", "/api/users", {"id": "web-new", "displayName": "N", "role": "admin"})


def held(client: Any, meanwhile: Any, method: str, url: str, body: Any = None) -> Any:
    """Send it; `meanwhile` happens before it saves."""
    import anyio

    transport = client._transport
    app, done = transport.app, []

    async def slow(scope: Any, receive: Any, send: Any) -> None:
        async def late() -> Any:
            if not done:
                done.append(1)
                await anyio.to_thread.run_sync(Context().run, meanwhile)  # somebody else's
            return await receive()

        await app(scope, late, send)

    transport.app = slow
    try:
        answer = client.request(method, url, json=body)
    finally:
        transport.app = app
    assert done
    return answer


def count(door: Any, table: str) -> int:
    return int(door.db.query_one(f"SELECT count(*) n FROM {table}")["n"])


def fingerprint(door: Any, agent: str) -> str:
    row = door.db.query_one(
        "SELECT fingerprint f FROM agent_keys WHERE agent_id = ? AND revoked_at IS NULL", (agent,)
    )
    return str(row["f"])


def switch(door: Any, owner: Any, agent: str, disabled: bool) -> Any:
    row = door.db.query_one("SELECT revision r FROM agents WHERE principal_id = ?", (agent,))
    return owner.patch(f"/api/agents/{agent}", json={"disabled": disabled, "revision": row["r"]})


def refused(answer: Any) -> None:
    assert (answer.status_code, answer.json()["error"]["message"]) == (401, still.ENDED)


def changed(answer: Any) -> None:
    """Still signed in: no 401, which the page shows as signed out."""
    error = answer.json()["error"]
    assert (answer.status_code, error["code"], error["message"]) == (
        403,
        "access_changed",
        still.CHANGED,
    )


@pytest.fixture
def person(real_door: Any) -> Any:
    client = real_door.session("web-ann")
    client.headers["origin"] = real_door.origin
    return client


@pytest.fixture
def mate(real_door: Any, owner: Any) -> Any:
    client = real_door.key("web-mate")
    ok(owner.put(f"/api/agents/web-mate/projects/{HERE}"))
    return client


def end_session(client: Any) -> None:
    ended_sessions.remember(token_hash(client.cookies[SESSION_COOKIE]))


@pytest.fixture(autouse=True)
def nobody_ended() -> Any:
    yield
    ended_sessions.removed(ended_sessions.waiting())


def test_after_signing_out_nothing_is_saved(real_door: Any, owner: Any) -> None:
    before = count(real_door, "users"), count(real_door, "audit_entries")
    refused(held(owner, lambda: ok(owner.post("/api/auth/logout"), 204), *PERSON))
    assert (count(real_door, "users"), count(real_door, "audit_entries")) == before


def test_a_person_that_was_switched_off_saves_nothing(
    real_door: Any, owner: Any, person: Any
) -> None:
    before = count(real_door, "tickets")
    off = {"disabled": True}
    refused(held(person, lambda: ok(owner.patch("/api/users/web-ann", json=off)), *TICKET))
    assert count(real_door, "tickets") == before


def test_when_only_the_role_changed_it_can_be_sent_again(
    real_door: Any, owner: Any, person: Any
) -> None:
    before = count(real_door, "tickets")
    member = {"role": "member"}
    changed(held(person, lambda: ok(owner.patch("/api/users/web-ann", json=member)), *TICKET))
    assert count(real_door, "tickets") == before
    ok(person.post(TICKET[1], json=TICKET[2]), 201)


def test_an_agent_that_is_no_operator_any_more_can_send_it_again(
    real_door: Any, owner: Any, mate: Any
) -> None:
    def operator(value: int) -> None:
        with real_door.db.write() as conn:
            conn.execute(
                "UPDATE agents SET is_operator = ? WHERE principal_id = 'web-mate'", (value,)
            )

    operator(1)
    changed(held(mate, lambda: operator(0), *TICKET))
    ok(mate.post(TICKET[1], json=TICKET[2]), 201)


def test_a_person_that_became_restricted_is_still_signed_in(owner: Any, person: Any) -> None:
    ok(owner.patch("/api/users/web-ann", json={"role": "member"}))

    def restrict() -> None:
        seen = ok(owner.post("/api/users/web-ann/restriction/preview"))
        ok(owner.post("/api/users/web-ann/restriction", json={"hash": seen["hash"]}))

    changed(held(person, restrict, *TICKET))
    assert person.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("how", ["key", "off"])
def test_an_agent_without_its_key_or_switched_off_saves_nothing(
    real_door: Any, owner: Any, mate: Any, how: str
) -> None:
    before = count(real_door, "tickets")
    url = f"/api/agents/web-mate/keys/{fingerprint(real_door, 'web-mate')}/revoke"

    def take() -> None:
        if how == "key":
            ok(owner.post(url), 204)
        else:
            ok(switch(real_door, owner, "web-mate", True))

    refused(held(mate, take, *TICKET))
    assert count(real_door, "tickets") == before


def test_each_request_starts_at_zero(owner: Any, mate: Any, real_door: Any) -> None:
    ok(mate.post(TICKET[1], json=TICKET[2]), 201)  # the same connection saved something before
    ok(held(mate, lambda: None, *TICKET), 201)
    refused(held(mate, lambda: ok(switch(real_door, owner, "web-mate", True)), *TICKET))


def test_what_was_begun_is_finished(
    real_door: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new key is saved in two steps: the key, then its line in the history."""
    real_door.make_agent("web-mate")
    saved = still.Still.saved

    def then_ended(self: Any, conn: Any) -> None:
        saved(self, conn)
        if self.goes_on:
            end_session(owner)

    monkeypatch.setattr(still.Still, "saved", then_ended)
    before = count(real_door, "audit_entries")
    ok(
        owner.post("/api/agents/web-mate/keys", json={"digest": "c" * 64, "expectViewer": False}),
        201,
    )
    assert count(real_door, "audit_entries") == before + 1
    assert owner.get("/api/auth/me").status_code == 401


def test_ending_your_own_always_succeeds(real_door: Any, owner: Any, person: Any) -> None:
    login = real_door.login(owner)
    ok(login.post("/api/cli-logins/me/revoke"), 204)
    new = {"current": person.password, "new": "another-long-password-1"}
    ok(person.post("/api/auth/password", json=new), 204)
    ok(person.post("/api/auth/logout"), 204)


def broken(*_: Any) -> Any:
    raise sqlite3.OperationalError("disk I/O error")


@pytest.fixture
def unreadable(owner: Any, person: Any, mate: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(still.Still, "_lost", broken)


def test_a_right_that_cannot_be_read_saves_only_what_takes_away(
    real_door: Any, owner: Any, person: Any, mate: Any, unreadable: Any
) -> None:
    for client in (owner, mate):
        answer = client.post(TICKET[1], json=TICKET[2])
        assert (answer.status_code, answer.json()["error"]["message"]) == (500, NOTHING_SAVED[1])
    url = f"/api/agents/web-mate/keys/{fingerprint(real_door, 'web-mate')}/revoke"
    ok(owner.post(url), 204)
    ok(switch(real_door, owner, "web-mate", True))
    assert switch(real_door, owner, "web-mate", False).status_code == 500
    ok(owner.patch("/api/users/web-ann", json={"disabled": True}))
    assert owner.patch("/api/users/web-ann", json={"disabled": False}).status_code == 500
    new = {"current": owner.password, "new": "another-long-password-1"}
    ok(owner.post("/api/auth/password", json=new), 204)
    ok(owner.post("/api/auth/logout"), 204)


def test_tidying_is_not_the_requests_own_save(real_door: Any, owner: Any) -> None:
    db = real_door.db
    who = still.Still(_principal(), token_hash(owner.cookies[SESSION_COOKIE]), db, lambda: None)
    with db.write() as conn:
        conn.execute("INSERT INTO meta (key, value, updated_at) VALUES ('zz', '1', '')")
    token = still_holds.set(who)
    try:
        with still.tidying(), db.write() as conn:
            conn.execute("UPDATE meta SET value = '2' WHERE key = 'zz'")
        host_tasks.expire(db, None)
        with db.write():
            pass  # and one that changed nothing is no save either
        assert not who.goes_on
        end_session(owner)
        host_tasks.expire(db, None)  # the server's own work goes on
        with pytest.raises(ApiError, match="Nothing was saved"), db.write():
            raise AssertionError("not reached")
        who.goes_on = True  # answered: the rest is the server's own work
        with db.write() as conn:
            conn.execute("DELETE FROM meta WHERE key = 'zz'")
    finally:
        still_holds.reset(token)


def _principal() -> Any:
    from crewhub_loops.auth.deps import Principal

    return Principal(id=OWNER_ID, kind="user", display_name="O", via="session", role="admin")


def test_after_the_answer_it_is_the_servers_own_work(
    owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Any] = []
    init = still.Still.__init__
    monkeypatch.setattr(
        still.Still, "__init__", lambda self, *a: (init(self, *a), made.append(self))[0]
    )
    assert owner.post(TICKET[1], json={}).status_code == 400  # it saved nothing
    assert [m.goes_on for m in made] == [True]


def test_without_an_answer_it_is_still_asked(real_door: Any, owner: Any) -> None:
    """Only an answer makes the rest the server's own work."""
    transport, left = owner._transport, []
    app = transport.app

    class Cut(BaseException):
        """As a cancel: no answer is made of it."""

    async def cut(scope: Any, _receive: Any, send: Any) -> None:
        async def gone() -> Any:
            left.append(copy_context())
            raise Cut

        with suppress(Cut):
            await app(scope, gone, send)
        await send({"type": "http.response.start", "status": 499, "headers": []})
        await send({"type": "http.response.body"})

    transport.app = cut
    try:
        assert owner.post(TICKET[1], json=TICKET[2]).status_code == 499
    finally:
        transport.app = app
    end_session(owner)

    def late() -> None:
        with real_door.db.write() as conn:
            conn.execute("UPDATE users SET theme = theme")

    with pytest.raises(ApiError, match="Nothing was saved"):
        left[0].run(late)


def test_an_export_looks_again_when_the_file_is_ready(
    real_door: Any, owner: Any, person: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    build, made = report_export.build_to_file, []

    def slow(*args: Any) -> Any:
        made.append(build(*args))
        assert made[-1][0].exists()
        end_session(person)
        return made[-1]

    url = f"/api/projects/{HERE}/reports/export"
    with monkeypatch.context() as here:
        here.setattr(report_export, "build_to_file", slow)
        refused(person.post(url))
    assert not made[0][0].exists()
    assert owner.post(url).status_code == 200  # and the place is free at once


def test_nothing_outside_the_database_happens_first(
    real_door: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program is started only after the right was looked at."""
    opened: list[Any] = []
    card = {"digest": "d", "folder": "/x", "program": "claude"}
    monkeypatch.setattr(desktop_trust, "PLATFORM", "darwin")
    monkeypatch.setattr(desktop_trust, "card", lambda *_: card)
    monkeypatch.setattr(desktop_trust, "_clicks", [])
    monkeypatch.setattr(desktop_trust, "_RUN", lambda *a, **_: opened.append(a))
    monkeypatch.setattr(desktop_trust, "_write_command", lambda *_: opened.append("file"))
    who = still.Still(
        _principal(), token_hash(owner.cookies[SESSION_COOKIE]), real_door.db, lambda: None
    )
    end_session(owner)
    token = still_holds.set(who)
    try:
        with pytest.raises(ApiError, match="Nothing was saved"):
            desktop_trust.open_terminal(
                real_door.state.settings, real_door.db, None, OWNER_ID, "a", "d"
            )
    finally:
        still_holds.reset(token)
    assert opened == []


@pytest.fixture
def ends(owner: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The owner's next request comes in with a good right, which has ended when it saves."""
    init = still.Still.__init__

    def ending(self: Any, *args: Any) -> None:
        init(self, *args)
        end_session(owner)

    monkeypatch.setattr(still.Still, "__init__", ending)
    return owner


def revision(door: Any, agent: str) -> int:
    row = door.db.query_one("SELECT revision r FROM agents WHERE principal_id = ?", (agent,))
    return int(row["r"])


USER = "/api/users/web-ann"
AGENT = "/api/agents/web-mate"


TAKES = [
    ("POST", AGENT + "/keys/{key}/revoke", None),
    ("PATCH", AGENT, {"disabled": True}),
    ("PUT", AGENT + "/operator", {"value": False}),
    ("PUT", AGENT + "/coordinator", {"value": False}),
    ("DELETE", AGENT + f"/projects/{HERE}", None),
    ("PATCH", USER, {"disabled": True}),
    ("PATCH", USER, {"role": "member"}),
    ("PATCH", USER, {"disabled": True, "role": "member"}),
]


@pytest.mark.parametrize(("method", "url", "body"), TAKES)
def test_what_takes_access_away_is_refused_when_the_right_ended(
    real_door: Any, person: Any, mate: Any, ends: Any, method: str, url: str, body: Any
) -> None:
    key, before = fingerprint(real_door, "web-mate"), count(real_door, "audit_entries")
    refused(ends.request(method, url.format(key=key), json=_whole(real_door, url, body)))
    assert count(real_door, "audit_entries") == before


@pytest.mark.parametrize(("method", "url", "body"), TAKES)
def test_what_takes_access_away_succeeds_when_the_right_cannot_be_read(
    real_door: Any,
    owner: Any,
    person: Any,
    mate: Any,
    unreadable: Any,
    caplog: Any,
    method: str,
    url: str,
    body: Any,
) -> None:
    """And the log says that nobody looked: the route as it is written in the code, no name and no value."""
    key, before = fingerprint(real_door, "web-mate"), count(real_door, "audit_entries")
    answer = owner.request(method, url.format(key=key), json=_whole(real_door, url, body))
    assert answer.status_code < 300, answer.text
    assert count(real_door, "audit_entries") > before
    said = [r.getMessage() for r in caplog.records if r.name == still.__name__]
    lines = [m for m in said if "without a look at the right" in m]
    assert len(lines) == 1 and f"{method} /api/" in lines[0]
    assert not any(word in m for m in said for word in ("web-mate", "web-ann", key, HERE, OWNER_ID))


@pytest.mark.parametrize(("method", "path"), sorted(still.TAKES_AWAY))
def test_the_whole_list_is_refused_when_the_right_ended(
    real_door: Any, ends: Any, method: str, path: str
) -> None:
    """Every route of the list, taken from the list: a new one is in here by itself."""
    if (method, path) in still.OWN:
        return  # `test_ending_your_own_always_succeeds`
    bodies = {
        "/api/auth/password": {"current": ends.password, "new": "another-long-password-1"},
        "/api/users/{user_id}/restriction": {"hash": "a" * 64},
    }
    real_door.host_key()  # this computer, for the one route that knows no other
    host = real_door.db.query_one("SELECT host_id, fingerprint f FROM host_keys")
    url = path.replace("{host_id}", host["host_id"]).replace("{fingerprint}", host["f"])
    refused(ends.request(method, re.sub(r"{\w+}", "one", url), json=bodies.get(path)))


def test_only_the_own_terminal_is_on_the_list_of_your_own() -> None:
    assert sorted(still.OWN) == [("POST", "/api/cli-logins/me/revoke")]


def test_the_log_says_nothing_when_the_right_was_looked_at(
    real_door: Any, owner: Any, mate: Any, caplog: Any
) -> None:
    ok(owner.post(f"{AGENT}/keys/{fingerprint(real_door, 'web-mate')}/revoke"), 204)
    assert [r for r in caplog.records if r.name == still.__name__] == []


def test_your_own_terminal_is_closed_also_when_its_right_ended(real_door: Any, owner: Any) -> None:
    login = real_door.login(owner)
    init = still.Still.__init__
    with pytest.MonkeyPatch.context() as here:
        here.setattr(
            still.Still, "__init__", lambda self, *a: (init(self, *a), end_session(owner))[0]
        )
        ok(login.post("/api/cli-logins/me/revoke"), 204)


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("POST", AGENT + "/keys", {"digest": "c" * 64, "expectViewer": False}),
        ("PATCH", AGENT, {"disabled": True, "displayName": "Other"}),
        ("PUT", AGENT + "/operator", {"value": True}),
        ("PUT", AGENT + "/protected", {"value": False}),
        ("PUT", AGENT + f"/projects/{HERE}", None),
        ("PATCH", USER, {"disabled": False}),
        ("PATCH", USER, {"role": "admin"}),
        ("PATCH", USER, {"disabled": True, "role": "admin"}),
        ("PATCH", USER, {"disabled": True, "password": "another-long-password-1"}),
        ("PATCH", USER, {"disabled": True, "displayName": "Other"}),
    ],
)
def test_what_gives_or_changes_anything_else_is_asked(
    real_door: Any,
    person: Any,
    mate: Any,
    ends: Any,
    monkeypatch: Any,
    method: str,
    url: str,
    body: Any,
) -> None:
    before = count(real_door, "audit_entries")
    refused(ends.request(method, url, json=_whole(real_door, url, body)))
    ended_sessions.removed(ended_sessions.waiting())
    monkeypatch.setattr(still.Still, "_lost", broken)
    answer = ends.request(method, url, json=_whole(real_door, url, body))
    assert (answer.status_code, answer.json()["error"]["code"]) == (500, NOTHING_SAVED[0])
    assert count(real_door, "audit_entries") == before


def _whole(door: Any, url: str, body: Any) -> Any:
    if body and url.startswith(AGENT) and "digest" not in body:
        return {**body, "revision": revision(door, "web-mate")}
    return body


@pytest.mark.parametrize("real_door", [SETTINGS["desktop"]], indirect=True)
def test_sharing_is_switched_off_when_the_right_cannot_be_read(
    real_door: Any, ends: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "/api/desktop/sharing"
    refused(ends.put(url, json={"host": "a.b.ts.net"}))
    ended_sessions.removed(ended_sessions.waiting())
    refused(ends.put(url, json={"host": None}))
    ended_sessions.removed(ended_sessions.waiting())
    monkeypatch.setattr(still.Still, "_lost", broken)
    assert ends.put(url, json={"host": "a.b.ts.net"}).status_code == 500
    ended_sessions.removed(ended_sessions.waiting())
    assert ok(ends.put(url, json={"host": None}))["listening"] is False


@pytest.mark.parametrize(
    ("per_hour", "wakes", "fine"),
    [
        (5, [], True),
        (10, ["web-mate"], True),
        (11, [], False),
        (5, ["web-mate", "loop-lead"], False),
    ],
)
def test_the_limits_of_an_outside_bot_only_go_down(
    real_door: Any, owner: Any, unreadable: Any, per_hour: int, wakes: list[str], fine: bool
) -> None:
    from crewhub_loops.domain import external_limits

    agent_admin.create_agent(
        real_door.db, None, actor_id=OWNER_ID, owner_user_id=OWNER_ID, authorization=_principal(),
        name="web-bot", display_name="B", herdr_session="", role="lead", external=True,
    )  # fmt: skip
    with write_tx(real_door.db) as tx:
        had = external_limits.limits_of(tx, "web-bot")
        external_limits.store(tx, "web-bot", had, 10, ["web-mate"], [])
    body = {"perHour": per_hour, "wakes": wakes, "revision": revision(real_door, "web-bot")}
    answer = owner.put("/api/agents/web-bot/external-limits", json=body)
    assert answer.status_code == (200 if fine else 500), answer.text


def test_a_role_is_taken_but_not_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """Taking a role, and taking back what a plugin may do, are said to the rule by their own code."""
    said: list[str] = []
    monkeypatch.setattr(still, "only_takes_away", lambda: said.append("takes"))

    class StopError(Exception):
        pass

    def stop(*_: Any) -> Any:
        raise StopError

    monkeypatch.setattr(role_changes, "write_tx", stop)
    monkeypatch.setattr(plugin_reviews, "write_tx", stop)
    who = {"actor": _principal(), "session": "", "owner_user_id": OWNER_ID}
    for change, want in (("give", []), ("take", ["takes"])):
        said.clear()
        with pytest.raises(StopError):
            role_changes.apply(
                None, None, HERE, "a", **who, change=change, role="builder", expected_hash=""
            )
        assert said == want
    for decision, want in (
        ("approve", []),
        ("opt_in", []),
        ("revoke", ["takes"]),
        ("withdraw", ["takes"]),
    ):
        said.clear()
        with pytest.raises(StopError):
            plugin_reviews.decide(
                SimpleNamespace(db=None, bus=None), _principal(), HERE, "p", "stable",
                SimpleNamespace(decision=decision),
            )  # fmt: skip
        assert said == want
