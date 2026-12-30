"""CL-681: a NEW agent, lead or person name that looks like a key (`agent_validation.key_like`, the audit's rule) is refused with a sentence
naming the kind (`validation_error`, reason `name_key_like`, never the name), by `agent_validation.validate_new_name`.

Round 2 (the outside review on #1401, the coordinator's word): the check sits WHERE THE AUDIT REFUSES TODAY, directly before the first audit record that
holds the new name, in the same transaction. So on every creation road the answer of main comes first for any other reason (rights, taken,
stale, another field), and for a key-shaped name the status and the whole database are what main gives; only the sentence and the reason
change. Each test below runs the road twice, with the check and with it patched out (main's behaviour), and compares. Two named
exceptions refuse earlier, so a doomed request never reaches a Confirm card: `lead new` when the request is made, and the desktop plan.
The delegated `agents.create` is refused at its bind today (`payload_hash`), unchanged.

In memory; every name is invented, a vendor prefix spelled split in two."""

import ast
import contextlib
import json
import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import TEST_HOME, record_in_memory_for_module_app
from crewhub_loops.api import refusals
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.auth import setup_token, users_cli
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.service import AuthService
from crewhub_loops.auth.setup import SetupService, decide_setup
from crewhub_loops.contracts.common import PrincipalId
from crewhub_loops.contracts.lanes import Name
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agent_validation, consistency
from crewhub_loops.domain import owner_requests as engine
from crewhub_loops.domain.agent_validation import (
    NAME_KEY_LIKE_RUN,
    NAME_KEY_LIKE_VENDOR,
    key_like,
    text_key_like,
    validate_lane_name,
)
from crewhub_loops.domain.setup_lead import choose_lead
from crewhub_loops.ids import PRINCIPAL_ID_RE
from crewhub_loops.seed.config_loader import seed_all
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_cli_logins import make_login, new_key
from test_consistency import NOW, seeded, switch_comments, ticket
from test_delegated_writes_consume import ASK, standard
from test_delegated_writes_consume import world as delegation_world
from test_setup_lead import owner as seed_owner
from world_db import migrated

CONFIG = Path(__file__).resolve().parents[3] / "config"
SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(id="mia", kind="user", display_name="Mia", via="session", role="member")
OTHER_ADMIN = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
# the audit's refusal on main, word for word (`audit._refuse_secret`): what each road answers today for these names
OLD = (
    "validation_error",
    "A value looks like a key: nothing was changed",
    {"field": "evidence", "reason": "key_like"},
)
# the classes of a principal id that `key_like` refuses (an id is lower case, digits and '-' only), each with a twin of the same class
REFUSED = {
    "sk- + 8": ("s" + "k-abcd1234", "s" + "k-abcd5678", NAME_KEY_LIKE_VENDOR),
    "a chat vendor's prefix": (
        "team-" + "xo" + "xb-bot",
        "crew-" + "xo" + "xb-bot",
        NAME_KEY_LIKE_VENDOR,
    ),
    "32 characters, a digit and a letter": (
        "team-" + ("xy7" * 9),
        "crew-" + ("xy7" * 9),
        NAME_KEY_LIKE_RUN,
    ),
    "32 hexadecimal characters": (
        "0123456789abcdef" * 2,
        "fedcba9876543210" * 2,
        NAME_KEY_LIKE_RUN,
    ),
}
CLASSES = list(REFUSED)
ACCEPTED = [
    "builder-2",
    "s" + "k-abcd123",  # sk- + 7
    ("xy7" * 11)[:31],  # 31 characters, mixed
    "0123456789" * 3 + "01",  # 32 digits: no letter
    "crewhub-world",  # the web's WORLD_BOT constant (ConnectWorld.tsx)
]
HOLD = "0" * 64  # a plan digest that is never the offered one


def _settings(tmp: Path, **more: Any) -> Settings:
    return Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        socket_path=tmp / "run" / "api.sock",
        watchdog_mode="off",
        **more,
    )


@contextlib.contextmanager
def _client(settings: Settings) -> Iterator[TestClient]:
    # CL-683 (the outside review on #1402): a module's app keeps the write-boundary record in memory from its start: no database on disk
    with record_in_memory_for_module_app():
        app = create_app(settings)
        with TestClient(
            app, base_url="http://localhost", headers={"origin": settings.public_url}
        ) as c:
            assert isinstance(c.app, FastAPI)
            assert not list(settings.state_dir.rglob("write-boundary.db*"))
            c.app.dependency_overrides[current_principal] = lambda: OWNER
            yield c


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """The repository's config: the owner, agents, people; the lanes are the files' until a test says otherwise."""
    with _client(_settings(tmp_path_factory.mktemp("names"), config_dir=CONFIG)) as c:
        yield c


@pytest.fixture
def own_client(tmp_path: Path) -> Iterator[TestClient]:
    """CL-701: a database of the test's own, for a test that STORES a name. `client` is shared by the module and a row stored in it stays for every
    test that runs after (in the reversed and the shuffled orders of the nightly, the four tests that use the same name met `409 exists`)."""
    with _client(_settings(tmp_path, config_dir=CONFIG)) as c:
        yield c


@pytest.fixture(scope="module")
def desk(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """A fresh desktop install (the generic config: the lead not named yet, the lanes the database's), its owner signed in."""
    tmp = tmp_path_factory.mktemp("desk")
    more = {
        "command_tool": tmp / "bin" / "crewhub-sidecar",
        "command_status_file": tmp / "bin" / "status.json",
    }
    with _client(_settings(tmp, config_dir=CONFIG / "generic", **more)) as c:
        seed_owner(c.app.state.chl.db)  # type: ignore[attr-defined]
        yield c


@contextlib.contextmanager
def acting(c: TestClient, principal: Principal) -> Iterator[None]:
    c.app.dependency_overrides[current_principal] = lambda: principal  # type: ignore[attr-defined]
    try:
        yield
    finally:
        c.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]


def db_of(c: TestClient) -> Database:
    return c.app.state.chl.db  # type: ignore[attr-defined,no-any-return]


def windows(value: str, size: int = 6) -> list[str]:
    return [value[i : i + size] for i in range(len(value) - size + 1)]


def outcome(answer: Any) -> tuple[int, str, str, Any]:
    """(status, code, message, detail) of an ApiError, of an HTTP answer, or (status, '', '', None) of a success."""
    if isinstance(answer, ApiError):
        return answer.status, answer.code, answer.message, answer.detail
    if hasattr(answer, "status_code"):
        if answer.status_code < 400:
            return answer.status_code, "", "", None
        body = answer.json()["error"]
        return answer.status_code, body["code"], body["message"], body["detail"]
    return 200, "", "", None


def caught(call: Callable[[], Any]) -> Callable[[], Any]:
    """A domain call as a road's answer: its ApiError, or what it returned."""

    def run() -> Any:
        try:
            return call()
        except ApiError as error:
            return error

    return run


def snapshot(db: Database) -> dict[str, list[tuple[Any, ...]]]:
    """Every table, `sqlite_sequence`, the audit and the events included."""
    tables = [
        r["name"]
        for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    ]
    return {t: sorted(map(tuple, db.query(f'SELECT * FROM "{t}"')), key=repr) for t in tables}


@contextlib.contextmanager
def as_on_main() -> Iterator[None]:
    """main's behaviour: no `validate_new_name` anywhere (the lazy imports and `rules.` read the module's attribute)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(agent_validation, "validate_new_name", lambda name, **_: name)
        mp.setattr(agent_admin, "validate_new_name", lambda name, **_: name)
        yield


def only_the_sentence(
    db: Database, call: Callable[[], Any], name: str, field: str, sentence: str
) -> tuple[int, str, str, Any]:
    """The road answered with the check and on main: the same status and the whole database unchanged both times; only the sentence and the
    reason differ, and neither holds a piece of the name. Returns the new answer."""
    before = snapshot(db)
    new = outcome(call())
    assert snapshot(db) == before
    with as_on_main():
        old = outcome(call())
    assert snapshot(db) == before
    assert new == (
        old[0],
        "validation_error",
        sentence,
        {"field": field, "reason": "name_key_like"},
    ), (new, old)
    assert old[1:] == OLD, old
    assert not any(w in json.dumps(new[2:]) for w in windows(name))
    return new


def answer_of_main(db: Database, call: Callable[[], Any]) -> tuple[int, str, str, Any]:
    """Another reason comes first: the answer is main's, word for word, and never the new sentence."""
    before = snapshot(db)
    new = outcome(call())
    after = snapshot(db)
    with as_on_main():
        old = outcome(call())
    assert new == old and new[3] != {"field": "name", "reason": "name_key_like"}, (new, old)
    assert after == before
    return new


def put_principal(db: Database, name: str, kind: str = "agent") -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, 'stored', ?)",
            (name, kind, now_iso()),
        )
        if kind == "agent":
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 'main', 'lead')",
                (name,),
            )
        else:
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
                (name, now_iso()),
            )


def drop_principal(db: Database, name: str) -> None:
    with db.write() as conn:
        conn.execute("DELETE FROM agents WHERE principal_id = ?", (name,))
        conn.execute("DELETE FROM users WHERE principal_id = ?", (name,))
        conn.execute("DELETE FROM principals WHERE id = ?", (name,))


# -- POST /api/agents ---------------------------------------------------------------------------------------------------------------------


def agents_post(c: TestClient, name: str, **more: Any) -> Callable[[], Any]:
    body = {"name": name, "displayName": "d", "herdrSession": "main", **more}
    return lambda: c.post("/api/agents", json=body)


@pytest.mark.parametrize("cls", CLASSES)
def test_post_agents(client: TestClient, cls: str) -> None:
    name, twin, sentence = REFUSED[cls]
    db = db_of(client)
    assert PRINCIPAL_ID_RE.fullmatch(name) and key_like(name)
    assert only_the_sentence(db, agents_post(client, name), name, "name", sentence)[0] == 400
    with acting(client, MEMBER):  # no right: 403, as on main
        assert answer_of_main(db, agents_post(client, name))[0] == 403
    assert answer_of_main(db, agents_post(client, name, displayName=" "))[0] == 400  # another field
    put_principal(db, twin)  # the name is taken: 409, as on main
    try:
        assert answer_of_main(db, agents_post(client, twin))[:2] == (409, "exists")
    finally:
        drop_principal(db, twin)


# -- POST /api/users (and crewhub-users create, the same function) -----------------------------------------------------------------------


def users_post(c: TestClient, name: str, role: str = "member") -> Callable[[], Any]:
    return lambda: c.post("/api/users", json={"id": name, "displayName": "d", "role": role})


@pytest.mark.parametrize("cls", CLASSES)
def test_post_users(client: TestClient, cls: str) -> None:
    name, twin, sentence = REFUSED[cls]
    db = db_of(client)
    assert only_the_sentence(db, users_post(client, name), name, "id", sentence)[0] == 400
    put_principal(db, OTHER_ADMIN.id, kind="user")
    try:
        with acting(
            client, OTHER_ADMIN
        ):  # an admin who is not the owner makes an admin: 403 owner_only, as on main
            assert answer_of_main(db, users_post(client, name, role="admin"))[:2] == (
                403,
                "owner_only",
            )
    finally:
        drop_principal(db, OTHER_ADMIN.id)
    put_principal(db, twin, kind="user")
    try:
        assert answer_of_main(db, users_post(client, twin))[0] == 409
    finally:
        drop_principal(db, twin)


# -- the first account, POST /api/setup/admin (the service the route calls) ---------------------------------------------------------------


def _setup(owner_user_id: str | None) -> tuple[Database, Callable[[str], Callable[[], Any]]]:
    db = Database(":memory:")
    migrated(db)
    decide_setup(db, allow_legacy=False)
    token, _ = setup_token.issue(db)
    service = SetupService(AuthService(db), owner_user_id=owner_user_id)
    return db, lambda name: caught(
        lambda: service.create_admin(token, name, "N", "a long enough password", user_agent=None)
    )


@pytest.mark.parametrize("cls", CLASSES)
def test_setup_admin_with_the_id_chosen_freely(cls: str) -> None:
    name, _, sentence = REFUSED[cls]
    db, call = _setup(None)
    assert only_the_sentence(db, call(name), name, "id", sentence)[0] == 400


def test_the_configured_owner_id_is_not_judged_at_setup() -> None:
    """When CHL_OWNER_USER_ID is set, the first account must have that id, as today, and `validate_new_name` does not judge it (the
    operator configured it). Such an id is refused today by the audit with its vague sentence: unchanged here (CL-683)."""
    name = REFUSED["sk- + 8"][0]
    db, call = _setup(name)
    assert answer_of_main(db, call(name))[1:] == OLD


# -- POST /api/setup/lead -----------------------------------------------------------------------------------------------------------------


def lead_post(c: TestClient, name: str, session: str = "main") -> Callable[[], Any]:
    return lambda: c.post("/api/setup/lead", json={"name": name, "session": session})


@pytest.mark.parametrize("cls", CLASSES)
def test_post_setup_lead(desk: TestClient, cls: str) -> None:
    name, _, sentence = REFUSED[cls]
    db = db_of(desk)
    assert only_the_sentence(db, lead_post(desk, name), name, "name", sentence)[0] == 400
    with acting(desk, MEMBER):  # not the owner: 403, as on main
        assert answer_of_main(db, lead_post(desk, name))[0] == 403
    assert (
        answer_of_main(db, lead_post(desk, name, session="bad session!"))[0] == 400
    )  # another field
    done = Database(":memory:")  # the assistant is already named: 409, as on main
    migrated(done)
    seed_all(done, CONFIG / "generic", lead_name="boing", lead_session="main")
    seed_owner(done)
    call = caught(
        lambda: choose_lead(
            done,
            None,
            actor_id=OWNER_ID,
            owner_user_id=OWNER_ID,
            name=name,
            session="main",
            config_dir=CONFIG / "generic",
        )
    )
    assert answer_of_main(done, call)[:2] == (409, "conflict")


# -- the desktop lead: POST /api/desktop/lead (create) and /plan (the third named exception) ----------------------------------------------


def desktop_fields(name: str, i: int) -> dict[str, Any]:
    return {
        "projectName": f"Chimes {i}",
        "projectKey": f"CK{chr(65 + i)}",
        "projectSlug": f"chimes-{i}",
        "leadName": name,
        "kind": "claude",
        "model": "opus",
        "effort": "medium",
        "folder": f"{TEST_HOME}/chimes-{i}",
        "session": "work",
        "where": "split",
    }


@pytest.mark.parametrize("cls", CLASSES)
def test_post_desktop_lead(desk: TestClient, cls: str) -> None:
    name, _, sentence = REFUSED[cls]
    db = db_of(desk)
    fields = desktop_fields(name, CLASSES.index(cls))
    with as_on_main():  # main's plan answers 200 for this name; the create then dies at the audit
        plan = desk.post("/api/desktop/lead/plan", json=fields)
    assert plan.status_code == 200 and plan.json()["problems"] == [], plan.text
    create = lambda body: lambda: desk.post("/api/desktop/lead", json=body)  # noqa: E731
    assert (
        only_the_sentence(
            db, create({**fields, "planDigest": plan.json()["digest"]}), name, "name", sentence
        )[0]
        == 400
    )
    assert answer_of_main(db, create({**fields, "planDigest": HOLD}))[:2] == (
        409,
        "stale",
    )  # a stale plan: 409, as on main
    # the plan: refused as its LAST check, where main said 200 (the coordinator's word); nothing written either way
    before = snapshot(db)
    refused = outcome(desk.post("/api/desktop/lead/plan", json=fields))
    assert refused == (
        400,
        "validation_error",
        sentence,
        {"field": "leadName", "reason": "name_key_like"},
    )
    assert snapshot(db) == before
    assert (
        outcome(desk.post("/api/desktop/lead/plan", json={**fields, "model": "-bad"}))[3]
        != refused[3]
    )  # its own refusals first


# -- lead new: the request MADE (the first named exception) and an older approved request EXECUTED ----------------------------------------


@contextlib.contextmanager
def db_lanes(db: Database, value: str = "db") -> Iterator[None]:
    with db.write() as conn:
        old = conn.execute("SELECT value FROM meta WHERE key = 'lanes_authority'").fetchone()
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (value, now_iso()),
        )
    try:
        yield
    finally:
        with db.write() as conn:
            if old is None:
                conn.execute("DELETE FROM meta WHERE key = 'lanes_authority'")
            else:
                conn.execute("UPDATE meta SET value = ? WHERE key = 'lanes_authority'", (old[0],))


_LOGINS: dict[int, Any] = {}


def the_login(db: Database) -> Any:
    """One terminal login per world: a person's open codes are limited."""
    if id(db) not in _LOGINS:
        _LOGINS[id(db)] = make_login(db)[2]
    return _LOGINS[id(db)]


def lead_new(name: str, **more: Any) -> dict[str, Any]:
    return {
        "name": name, "session": "main", "kind": "claude", "model": "opus", "effort": "medium",
        "cwd": f"{TEST_HOME}/work", "where": "tab", "accountId": 1, "keyDigest": new_key(), **more,
    }  # fmt: skip


@pytest.mark.parametrize("cls", CLASSES)
def test_lead_new_is_refused_when_the_request_is_made_and_last(
    client: TestClient, cls: str
) -> None:
    name, twin, sentence = REFUSED[cls]
    db = db_of(client)
    who = the_login(db)

    def submit(payload: dict[str, Any]) -> Callable[[], Any]:
        return caught(lambda: engine.submit(db, None, who, "lead.new", payload, OWNER_ID))

    with db_lanes(db):
        before = snapshot(db)
        assert outcome(submit(lead_new(name))()) == (
            400, "validation_error", sentence, {"field": "name", "reason": "name_key_like"},
        )  # fmt: skip
        assert snapshot(db) == before  # no request, no card
        assert (
            answer_of_main(db, submit(lead_new(name, model="-bad")))[0] == 400
        )  # another field first
        put_principal(db, twin)  # a taken name: 409, as on main
        try:
            assert answer_of_main(db, submit(lead_new(twin)))[:2] == (409, "exists")
        finally:
            drop_principal(db, twin)
    with db_lanes(db, "files"):  # the lanes are the files': 409, as on main
        assert answer_of_main(db, submit(lead_new(name)))[:2] == (409, "authority_files")


def _older_request(db: Database, who: Any, name: str) -> str:
    """A request made before this check (on main), approved by the owner."""
    with as_on_main():
        row = engine.submit(db, None, who, "lead.new", lead_new(name), OWNER_ID)
    engine.decide(db, None, OWNER, row["id"], approve=True, owner_user_id=OWNER_ID)
    return str(row["id"])


@pytest.mark.parametrize("cls", CLASSES)
def test_an_older_approved_lead_new_request_is_executed_through_the_real_road(
    client: TestClient, cls: str
) -> None:
    """The execute road charges the attempt in its own transaction BEFORE the run, also for the audit's refusal on main: unchanged. What the
    owner sees: the request stays approved, the execution gets the sentence (up to five times, then 429) and the request expires."""
    name, twin, sentence = REFUSED[cls]
    db = db_of(client)
    who = the_login(db)
    answers = []
    with db_lanes(db):
        for request_name, main in ((name, False), (twin, True)):
            rid = _older_request(db, who, request_name)
            before = snapshot(db)
            with as_on_main() if main else contextlib.nullcontext():
                answers.append(
                    outcome(caught(lambda rid=rid: engine.execute(db, None, who, rid, OWNER_ID))())
                )
            after = snapshot(db)
            changed = {t for t in before if before[t] != after[t]}
            assert changed == {"owner_requests"}, changed  # only the attempt counter
            row = db.query_one(
                "SELECT state, execute_attempts FROM owner_requests WHERE id = ?", (rid,)
            )
            assert row is not None and (row["state"], row["execute_attempts"]) == ("approved", 1)
    new, old = answers
    assert (
        new == (old[0], "validation_error", sentence, {"field": "name", "reason": "name_key_like"})
        and old[1:] == OLD
    )


# -- the delegated POST /api/agents by the crewhub lead: refused at the bind today, unchanged (the coordinator's word) ----------------------


def test_a_delegated_create_with_such_a_name_is_refused_at_the_bind_as_today() -> None:
    """main's behaviour, pinned: `delegations.bind` refuses a payload holding key-like data (`payload_hash`: 400 "Request contains key-like
    data") before any row, so no card is made for such a name; an ordinary name gets its card (409 `confirmation_required`), as today."""
    for cls in CLASSES:
        name = REFUSED[cls][0]
        db = delegation_world()

        def ask(as_name: str, db: Database = db) -> Any:
            args = standard(
                agent_admin.create_agent,
                db,
                ASK,
                "ops-lead",
                name=as_name,
                display_name="d",
                herdr_session="s",
            )
            return caught(lambda: agent_admin.create_agent(**args))()

        before = snapshot(db)
        assert outcome(ask(name)) == (
            400,
            "validation_error",
            "Request contains key-like data",
            None,
        ), cls
        assert snapshot(db) == before  # no delegations row: nothing waits for the owner
        assert outcome(ask("fresh-agent"))[:2] == (409, "confirmation_required")
        assert db.query_one("SELECT count(*) AS n FROM delegations")["n"] == 1  # type: ignore[index]


@pytest.mark.parametrize("name", ACCEPTED)
def test_an_ordinary_name_and_one_close_to_the_edge_are_accepted(
    own_client: TestClient, name: str
) -> None:
    assert not key_like(name) and not text_key_like(name)
    made = agents_post(own_client, name)()
    assert made.status_code == 201, made.text


def test_an_existing_row_with_such_a_name_keeps_working(own_client: TestClient) -> None:
    """Only a NEW name meets `validate_new_name`: a stored agent with such a name is listed, assigned, passes the stored-name checks
    the export and the inventory import use, and is named by an automatic comment. (Editing it is refused today by the audit, which
    this PR does not touch: the audit ticket.)"""
    name = REFUSED["a chat vendor's prefix"][0]
    db = own_client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:  # an agent stored before the rule
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', 'old', ?)",
            (name, now_iso()),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 'main', 'lead')",
            (name,),
        )
    assert name in [a["id"] for a in own_client.get("/api/agents").json()["agents"]]
    made = own_client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "t", "assigneeId": name}
    )
    assert made.status_code == 201, made.text
    assert validate_lane_name(name) == name  # what export.py and inventory.py run on stored names

    world = seeded()  # the hourly ticket check names a switched-off agent holding a ticket
    with world.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
            (name, name, now_iso()),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, disabled) VALUES (?, 'acme', 'lead', 1)",
            (name,),
        )
    consistency.run_if_due(world, None, NOW, owner_user_id=OWNER_ID)
    switch_comments(world, "on")
    ticket(world, 9, "in_progress", name)
    consistency.run_if_due(world, None, NOW + timedelta(hours=2), owner_user_id=OWNER_ID)
    said = world.query_one("SELECT body_text FROM comments WHERE ticket_id = 't9'")
    assert said is not None and name in str(said["body_text"])


def test_the_refusal_and_the_log_hold_no_piece_of_the_name(
    client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        refusals, "LINES_PER_SECOND", 10_000
    )  # the earlier refusals of this module used up the second's lines
    name = REFUSED["32 characters, a digit and a letter"][0]
    with caplog.at_level(logging.DEBUG):
        answer = agents_post(client, name)()
    assert outcome(answer)[1:] == (
        "validation_error",
        NAME_KEY_LIKE_RUN,
        {"field": "name", "reason": "name_key_like"},
    )
    for window in windows(name):
        assert window not in answer.text and window not in caplog.text, window
    lines = [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.api.refused"]
    assert any("POST /api/agents" in line and "validation_error" in line for line in lines), lines


def test_crewhub_users_create_prints_the_sentence_and_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = Database(":memory:")
    migrated(db)
    before = snapshot(db)
    monkeypatch.setattr(
        db, "close", lambda: None
    )  # the tool closes its database; this one is read after
    monkeypatch.setattr(users_cli, "open_db", lambda: db)
    name, _, sentence = REFUSED["sk- + 8"]
    assert users_cli.main(["create", name, "--role", "member"]) != 0
    assert capsys.readouterr().err.strip() == f"error: validation_error: {sentence}"
    assert snapshot(db) == before


# The guard (threat model: an honest mistake, a check that slips to an earlier place or into a stored-name road, not hostile code). The
# invariant: `validate_new_name` is called at exactly the named places (the innermost function around each call), it is never passed as a
# value, and the name format everywhere else is unchanged.
CALL_SITES = {
    (
        "domain/agent_admin.py",
        "create_agent_rows",
    ),  # before agents.create: POST /api/agents, the lead new execution, the desktop create
    (
        "domain/owner_requests.py",
        "_lead_new_prepare",
    ),  # lead new when the request is made, its LAST check (an exception)
    ("domain/desktop_lead.py", "plan"),  # the desktop plan, its LAST check (an exception)
    ("domain/setup_lead.py", "choose_lead"),  # before lead.choose
    ("auth/service.py", "audit_row"),  # before users.create (create_user's audit hook)
    (
        "auth/store.py",
        "complete_setup",
    ),  # before users.create of the first account, when its id is chosen freely
}


def _innermost(tree: ast.AST, line: int) -> str:
    best: ast.FunctionDef | None = None
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.lineno <= line <= (fn.end_lineno or fn.lineno):
            if best is None or fn.lineno > best.lineno:
                best = fn
    return "<module>" if best is None else best.name


def test_the_guard() -> None:
    callers: set[tuple[str, str]] = set()
    as_value: list[str] = []
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        if "validate_new_name" not in text:
            continue
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(text)
        called = set()
        for call in ast.walk(tree):
            if isinstance(call, ast.Call):
                f = call.func
                if (
                    f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                ) == "validate_new_name":
                    called.add(id(f))
                    callers.add((rel, _innermost(tree, call.lineno)))
        for node in ast.walk(tree):
            named = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
            if (
                named == "validate_new_name"
                and isinstance(node, ast.Name | ast.Attribute)
                and id(node) not in called
            ):
                as_value.append(f"{rel}:{node.lineno}")
    assert callers == CALL_SITES, callers ^ CALL_SITES
    assert as_value == [], as_value
    assert PRINCIPAL_ID_RE.pattern == r"^[a-z0-9][a-z0-9-]{1,31}$"  # the format, unchanged
    principal = PrincipalId.__metadata__[0]  # type: ignore[attr-defined]
    assert principal.metadata[0].pattern == PRINCIPAL_ID_RE.pattern
    assert not {"key_like", "text_key_like", "validate_new_name"} & {
        n.id
        for n in ast.walk(_function(SRC / "domain/agent_validation.py", "validate_lane_name"))
        if isinstance(n, ast.Name)
    }
    assert Name.__metadata__  # type: ignore[attr-defined]
    for rel in (
        "domain/lanes.py",
        "domain/runtime.py",
        "domain/lane_lines.py",
        "domain/automations.py",
        "contracts/lanes.py",
        "seed/config_loader.py",  # the config loader: the format only (the coordinator's ruling)
        "domain/export.py",
        "domain/inventory.py",
        "domain/delegations.py",  # the delegated create keeps the bind's own refusal (the coordinator's word)
    ):
        assert (
            "validate_new_name" not in (SRC / rel).read_text()
            and "text_key_like" not in (SRC / rel).read_text()
        ), rel


def _function(path: Path, name: str) -> ast.FunctionDef:
    return next(
        n
        for n in ast.walk(ast.parse(path.read_text()))
        if isinstance(n, ast.FunctionDef) and n.name == name
    )


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("Press" * 6 + "ab7", "put a space in it"),
        ("s" + "k-abcd1234 desk", "key of another service"),
    ],
)
def test_a_name_that_people_read_says_what_to_change(
    client: TestClient, name: str, says: str
) -> None:
    db = db_of(client)
    made = agents_post(client, "press-desk", displayName=name)()
    assert made.status_code == 400
    error = made.json()["error"]
    assert error["detail"] == {"field": "displayName", "reason": "name_key_like"}
    assert says in error["message"] and name not in error["message"]
    row = db.query_one("SELECT principal_id, revision FROM agents LIMIT 1")
    if row is not None:
        body = {"displayName": name, "revision": row["revision"]}
        changed = client.patch(f"/api/agents/{row['principal_id']}", json=body)
        assert changed.json()["error"]["message"] == error["message"]
