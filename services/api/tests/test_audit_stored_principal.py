"""CL-683: the audit accepts a string that `key_like` refuses only when it is EXACTLY the id of a stored principal (the coordinator's rule:
one rule for every string `audit._check` judges, at every depth, dict keys included). The target of the four actions that CREATE the
principal they name is never exempted, so a new key-shaped name stays refused by the audit, with or without `validate_new_name`.

So an existing agent or person whose name looks like a key (put into the store directly, as the config loader can) can be edited,
flagged, made a member, re-keyed, given rights, written to, made a project's lead and the assistant, and removed. Everything else that
looks like a key stays refused with the same sentence. In memory; every value is invented, a vendor prefix spelled split in two."""

import ast
import contextlib
import dataclasses
import json
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import key_digest
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agent_validation, audit, delegations
from crewhub_loops.domain import agents as agent_service
from crewhub_loops.domain.agent_validation import key_like
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_delegated_writes_consume import ASK, as_owner, standard
from test_delegated_writes_consume import world as delegation_world

CONFIG = Path(__file__).resolve().parents[3] / "config"
SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
OWNER_OF_WORLD = Principal(
    id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin"
)
OLD = (
    "validation_error",
    "A value looks like a key: nothing was changed",
    {"field": "evidence", "reason": "key_like"},
)
PROJECT = "crewhub-loops"
# the classes of a principal id that `key_like` refuses; each test makes its own names from a stem (lower case, digits, '-')
CLASSES = {
    "sk- + 8": lambda i: "s" + f"k-abcd{i:04d}",
    "a chat vendor's prefix": lambda i: f"team{i}-" + "xo" + "xb-bot",
    "32 characters, a digit and a letter": lambda i: f"t{i:03d}-" + ("xy7" * 9)[:28],
    "32 hexadecimal characters": lambda i: f"{i:04x}" + "0123456789abcdef0123456789ab",
}
_n = iter(range(1, 10_000))


def name_of(cls: str) -> str:
    name = CLASSES[cls](next(_n))
    assert len(name) <= 32 and key_like(name), name
    return name


# real key shapes that are NO principal id (they need `_`, upper case or more than 32 characters)
NOT_PRINCIPALS = {
    "our own prefix": "ch" + "l_abcdefgh12",
    "a vendor family": "gh" + "p_" + "aB3" * 12,
    "a 40-character mixed run": "q7" * 20,
    "a 32-hex string that is no principal": "fedcba9876543210" * 2,
}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("audit")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        socket_path=tmp / "run" / "api.sock",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with (
        record_in_memory_for_module_app(),
        TestClient(
            create_app(settings),
            base_url="http://localhost",
            headers={"origin": settings.public_url},
        ) as c,
    ):
        assert isinstance(c.app, FastAPI)
        assert not list(
            tmp.rglob("write-boundary.db*")
        )  # the record is in memory: no database on disk
        c.app.dependency_overrides[current_principal] = lambda: OWNER
        yield c


def db_of(c: TestClient) -> Database:
    return c.app.state.chl.db  # type: ignore[attr-defined,no-any-return]


def stored_agent(db: Database, name: str, *, disabled: bool = False) -> None:
    """An agent stored before any rule (as the config loader can store one)."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', 'stored', ?)",
            (name, now_iso()),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, disabled) VALUES (?, 'main', 'lead', ?)",
            (name, int(disabled)),
        )


def stored_person(db: Database, name: str, role: str = "member") -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'stored', ?)",
            (name, now_iso()),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, ?, ?)",
            (name, role, now_iso()),
        )


def audited(db: Database, action: str, target: str) -> bool:
    return (
        db.query_one(
            "SELECT 1 FROM audit_entries WHERE action = ? AND target_id = ?", (action, target)
        )
        is not None
    )


def ok(answer: Any) -> Any:
    assert answer.status_code < 300, answer.text
    return answer


def revision(c: TestClient, name: str) -> int:
    row = db_of(c).query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
    assert row is not None
    return int(row["revision"])


def snapshot(db: Database) -> dict[str, list[tuple[Any, ...]]]:
    tables = [
        r["name"]
        for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    ]
    return {t: sorted(map(tuple, db.query(f'SELECT * FROM "{t}"')), key=repr) for t in tables}


def outcome(answer: Any) -> tuple[int, str, str, Any]:
    if isinstance(answer, ApiError):
        return answer.status, answer.code, answer.message, answer.detail
    body = answer.json()["error"]
    return answer.status_code, body["code"], body["message"], body["detail"]


# -- an existing agent and person with such a name: every audited write, through the real routes -------------------------------------


@pytest.mark.parametrize("cls", list(CLASSES))
def test_an_existing_agent_with_such_a_name_can_be_written(client: TestClient, cls: str) -> None:
    db = db_of(client)
    name = name_of(cls)
    stored_agent(db, name)
    ok(
        client.patch(
            f"/api/agents/{name}",
            json={"displayName": "edited", "revision": revision(client, name)},
        )
    )
    assert audited(db, "agents.patch", name)
    for flag in ("coordinator", "operator"):
        ok(
            client.put(
                f"/api/agents/{name}/{flag}",
                json={"value": True, "revision": revision(client, name)},
            )
        )
        ok(
            client.put(
                f"/api/agents/{name}/{flag}",
                json={"value": False, "revision": revision(client, name)},
            )
        )
        assert audited(db, f"agents.{flag}", name)
    ok(client.put(f"/api/agents/{name}/projects/{PROJECT}"))
    ok(client.delete(f"/api/agents/{name}/projects/{PROJECT}"))
    assert audited(db, "membership.add", name) and audited(db, "membership.remove", name)
    ok(
        client.post(
            f"/api/agents/{name}/keys",
            json={
                "digest": key_digest("ch" + "l_" + secrets.token_urlsafe(32)),
                "expectViewer": False,
            },
        )
    )
    assert audited(db, "keys.register", name)
    fingerprint = db.query_one("SELECT fingerprint FROM agent_keys WHERE agent_id = ?", (name,))[
        "fingerprint"
    ]  # type: ignore[index]
    ok(client.post(f"/api/agents/{name}/keys/{fingerprint}/revoke"))
    assert audited(db, "keys.revoke", name)
    project_id = db.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))["id"]  # type: ignore[index]
    ok(
        client.post(
            "/api/agent-rights",
            json={"agentId": name, "projectId": project_id, "right": "project_admin"},
        )
    )
    assert audited(db, "rights.grant", name)
    right = db.query_one("SELECT id FROM agent_rights WHERE agent_id = ?", (name,))["id"]  # type: ignore[index]
    ok(client.post(f"/api/agent-rights/{right}/revoke"))
    assert audited(db, "rights.revoke", name)
    # written to: a DM to it (the evidence `recipientIds` holds the name)
    ok(
        client.post(
            f"/api/dm/threads/{name}/messages",
            json={"bodyMarkdown": "hello", "clientId": f"c{next(_n)}"},
        )
    )
    assert audited(
        db, "dm.send", db.query_one("SELECT id FROM dm_messages ORDER BY rowid DESC LIMIT 1")["id"]
    )  # type: ignore[index]


@pytest.mark.parametrize("cls", list(CLASSES))
def test_such_an_agent_is_made_a_projects_lead_and_the_assistant(
    client: TestClient, cls: str
) -> None:
    db = db_of(client)
    name = name_of(cls)
    stored_agent(db, name)
    ok(client.put(f"/api/agents/{name}/projects/{PROJECT}"))

    def project() -> Any:
        row = db.query_one("SELECT id, revision, lead_id FROM projects WHERE slug = ?", (PROJECT,))
        assert row is not None
        return row

    before = project()
    ok(
        client.patch(
            f"/api/projects/{PROJECT}", json={"revision": before["revision"], "leadId": name}
        )
    )
    # (a person's change of the lead writes no audit row; the crewhub lead's door does: `projects.lead` in DIRECT below)
    ok(
        client.patch(
            f"/api/projects/{PROJECT}",
            json={"revision": project()["revision"], "leadId": before["lead_id"]},
        )
    )
    ok(client.put("/api/assistant", json={"agentId": name}))  # the evidence `after` holds the name
    ok(client.put("/api/assistant", json={"agentId": None}))


@pytest.mark.parametrize("cls", list(CLASSES))
def test_an_existing_person_with_such_a_name_can_be_changed(client: TestClient, cls: str) -> None:
    db = db_of(client)
    name = name_of(cls)
    stored_person(db, name)
    ok(client.patch(f"/api/users/{name}", json={"role": "admin"}))
    ok(client.patch(f"/api/users/{name}", json={"disabled": True}))
    assert audited(db, "users.update", name)


# -- agents.remove (condition 2): the name is still stored at the record; the principal goes right after it ---------------------------


@pytest.mark.parametrize("cls", list(CLASSES))
def test_such_an_agent_is_removed_and_a_disabled_one_too(client: TestClient, cls: str) -> None:
    db = db_of(client)
    for disabled in (False, True):
        name = name_of(cls)
        stored_agent(db, name, disabled=disabled)
        answer = ok(client.delete(f"/api/agents/{name}"))
        assert "principal" in answer.json()["removed"]
        assert audited(db, "agents.remove", name)
        assert db.query_one("SELECT 1 FROM principals WHERE id = ?", (name,)) is None


def test_remove_of_an_ordinary_name_is_as_on_main(client: TestClient) -> None:
    """The reorder changes nothing for an ordinary name: the evidence lists the same parts, and something that points at the agent (its
    history) still answers the 409 history sentence with nothing removed."""
    db = db_of(client)
    stored_agent(db, "plain-agent")
    removed = ok(client.delete("/api/agents/plain-agent")).json()["removed"]
    assert removed == ["agent", "principal"]
    row = db.query_one(
        "SELECT evidence FROM audit_entries WHERE action = 'agents.remove' AND target_id = 'plain-agent'"
    )
    assert row is not None and json.loads(row["evidence"]) == {
        "removed": ["agent", "principal"],
        "revokedKeys": 0,
    }
    stored_agent(db, "kept-agent")  # a ticket assigned to it: history
    made = ok(
        client.post(
            "/api/tickets", json={"project": PROJECT, "title": "t", "assigneeId": "kept-agent"}
        )
    )
    assert made.status_code == 201
    before = snapshot(db)
    answer = client.delete("/api/agents/kept-agent")
    assert (
        answer.status_code == 409
        and answer.json()["error"]["message"] == agent_service._HISTORY_SENTENCE
    )
    assert snapshot(db) == before


def test_when_the_audit_refuses_the_principal_is_not_removed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = db_of(client)
    stored_agent(db, "doomed-agent")
    real = audit.record

    def refusing(tx: Any, **kw: Any) -> int:
        if kw.get("action") == "agents.remove":
            kw["outcome"] = NOT_PRINCIPALS[
                "our own prefix"
            ]  # a key-shaped outcome: the audit refuses
        return real(tx, **kw)

    monkeypatch.setattr(audit, "record", refusing)
    before = snapshot(db)
    answer = client.delete("/api/agents/doomed-agent")
    assert outcome(answer)[1:] == OLD
    assert snapshot(db) == before  # the principal, the agent row, everything stays


# -- condition 3: lists are judged per element ---------------------------------------------------------------------------------------


def test_a_list_with_a_stored_name_and_a_key_that_is_no_principal_is_refused_whole(
    client: TestClient,
) -> None:
    db = db_of(client)
    name = name_of("32 hexadecimal characters")
    stored_agent(db, name)
    before = snapshot(db)
    with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
        audit.record(
            tx, actor_id=OWNER_ID, action="dm.send", target_id="dm_x", outcome="created",
            evidence={"threadId": "th_x", "messageId": "dm_x", "recipientIds": [name, NOT_PRINCIPALS["a 32-hex string that is no principal"]]},
        )  # fmt: skip
    assert outcome(refused.value)[1:] == OLD and snapshot(db) == before
    with write_tx(db, None) as tx:  # the stored name alone: accepted
        audit.record(
            tx, actor_id=OWNER_ID, action="dm.send", target_id="dm_y", outcome="created",
            evidence={"threadId": "th_y", "messageId": "dm_y", "recipientIds": [name]},
        )  # fmt: skip


# -- the roads a test world cannot reach by HTTP (a live host, the Mac app, a skills folder): their own action and evidence shape -------

DIRECT = {  # action: (target, evidence, transition) with N for the stored name; the evidence keys are the action's declared ones
    "terminal.open": ("N", {}, "host h1"),
    "terminal.input_on": ("N", {}, "host h1"),
    "terminal.close": ("N", {"reads": 1}, "host h1"),
    "desktop.trust_terminal": ("N", {"agent": "N", "mode": "open"}, None),
    "agents.image": ("N", {"op": "set", "imageId": "img_1"}, None),
    "lead.first_key_by_host": (
        "N",
        {"request": "lsr_1", "host": "h1", "fingerprint": "ab12"},
        "first key via host h1",
    ),
    "scheduled_tasks.create": (
        "st_1",
        {"taskId": "st_1", "name": "n", "state": "on", "agent": "N", "schedule": "daily"},
        None,
    ),
    "automations.open": ("au_1", {"automationId": "au_1", "name": "n", "proposedBy": "N"}, None),
    "scheduled_tasks.open": ("st_2", {"taskId": "st_2", "name": "n", "proposedBy": "N"}, None),
    "projects.lead": (
        "pr_1",
        {"projectSlug": "s", "before": "worker", "after": "N", "revision": 2},
        None,
    ),
}


def _fill(value: Any, name: str) -> Any:
    if value == "N":
        return name
    if isinstance(value, dict):
        return {k: _fill(v, name) for k, v in value.items()}
    return value


@pytest.mark.parametrize("action", list(DIRECT))
def test_the_other_roads_accept_a_stored_name_and_refuse_a_key(
    client: TestClient, action: str
) -> None:
    db = db_of(client)
    name = name_of("a chat vendor's prefix")
    stored_agent(db, name)
    target, evidence, transition = DIRECT[action]
    if action not in audit.EVIDENCE_KEYS:
        pytest.fail(f"{action} is not a declared audit action")
    with write_tx(db, None) as tx:
        audit.record(tx, actor_id=OWNER_ID, action=action, target_id=_fill(target, name), outcome="ok",
                     evidence=_fill(evidence, name), transition=transition)  # fmt: skip
    key = NOT_PRINCIPALS["a 40-character mixed run"]
    before = snapshot(db)
    with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
        audit.record(tx, actor_id=OWNER_ID, action=action, target_id=_fill(target, key)[:64], outcome="ok",
                     evidence=_fill(evidence, key), transition=transition)  # fmt: skip
    assert outcome(refused.value)[1:] == OLD and snapshot(db) == before


def test_revoking_all_of_a_persons_logins_and_a_delegation_whose_author_has_such_an_id() -> None:
    """`cli_login.revoked` targets the person; a delegation's confirm, decline and consume carry its AUTHOR (the owner) in the evidence.
    An owner whose id looks like a key: the lead's request is confirmed and consumed (the agent made), and another is declined."""
    owner = name_of("sk- + 8")
    db = delegation_world()
    with db.write() as conn:  # the owner of this world gets a key-shaped id
        conn.execute("PRAGMA defer_foreign_keys = ON")
        for table, column in (
            ("users", "principal_id"),
            ("dm_messages", "author_id"),
            ("principals", "id"),
        ):
            conn.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = '{OWNER_ID}'", (owner,))  # noqa: S608
    person = Principal(id=owner, kind="user", display_name="o", via="session", role="admin")
    with write_tx(db, None) as tx:
        audit.record(
            tx,
            actor_id=owner,
            action="cli_login.revoked",
            target_id=owner,
            outcome="revoked",
            evidence={"count": 1},
        )

    def ask(name: str) -> Any:
        args = standard(
            agent_admin.create_agent,
            db,
            ASK,
            "ops-lead",
            name=name,
            display_name="d",
            herdr_session="s",
            owner_user_id=owner,
        )
        try:
            return agent_admin.create_agent(**args)
        except ApiError as error:
            return error

    assert outcome(ask("fresh-one"))[:2] == (409, "confirmation_required")
    card = db.query_one("SELECT * FROM delegations")
    assert card is not None
    with write_tx(
        db, None
    ) as tx:  # the owner's click, as `api/routers/agents._answer_delegation` writes it
        row = delegations.confirm(tx, card["id"], person, owner)
        audit.record(tx, actor_id=owner, action="delegation.confirm", target_id=row["target_id"], outcome="confirmed",
                     evidence={"messageId": row["message_id"], "author": row["user_id"], "payloadHash": row["payload_hash"],
                               "revision": row["expected_revision"]})  # fmt: skip
    made = ask("fresh-one")  # consumed: `delegation.consume` with the author
    assert not isinstance(made, ApiError), made
    assert (
        db.query_one("SELECT 1 FROM audit_entries WHERE action = 'delegation.consume'") is not None
    )
    with db.write() as conn:  # a second request of the owner, which the owner declines
        conn.execute(
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
            " VALUES ('dm_2', 'th1', ?, '{}', 'and this', 'c2', ?)",
            (owner, now_iso()),
        )
    second = dataclasses.replace(ASK, request_message="dm_2")
    args = standard(agent_admin.create_agent, db, second, "ops-lead", name="fresh-two", display_name="d",
                    herdr_session="s", owner_user_id=owner)  # fmt: skip
    with pytest.raises(ApiError) as waiting:
        agent_admin.create_agent(**args)
    assert waiting.value.code == "confirmation_required"
    card = db.query_one("SELECT * FROM delegations WHERE message_id = 'dm_2'")
    assert card is not None
    with write_tx(db, None) as tx:  # the owner's Decline, as `_answer_delegation` writes it
        row = delegations.confirm(tx, card["id"], person, owner, decline=True)
        audit.record(tx, actor_id=owner, action="delegation.decline", target_id=row["target_id"], outcome="declined",
                     evidence={"messageId": row["message_id"], "author": row["user_id"], "payloadHash": row["payload_hash"],
                               "revision": row["expected_revision"]})  # fmt: skip
    assert (
        db.query_one("SELECT 1 FROM audit_entries WHERE action = 'delegation.decline'") is not None
    )


# -- condition 4: a NEW key-shaped name stays refused by the audit, also without validate_new_name -----------------------------------


@contextlib.contextmanager
def without_validate_new_name() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(agent_validation, "validate_new_name", lambda name, **_: name)
        mp.setattr(agent_admin, "validate_new_name", lambda name, **_: name)
        yield


@pytest.mark.parametrize("cls", list(CLASSES))
def test_a_new_such_name_is_refused_with_and_without_validate_new_name(
    client: TestClient, cls: str
) -> None:
    db = db_of(client)
    name = name_of(cls)
    for road in (
        lambda: client.post(
            "/api/agents", json={"name": name, "displayName": "d", "herdrSession": "main"}
        ),
        lambda: client.post("/api/users", json={"id": name, "displayName": "d", "role": "member"}),
    ):
        before = snapshot(db)
        assert (
            outcome(road())[3]["reason"] == "name_key_like"
        )  # #1401's sentence, at the audit's place
        with without_validate_new_name():
            assert outcome(road())[1:] == OLD  # the audit, the second net
        assert snapshot(db) == before


# -- condition 6: real key shapes that are no principal id stay refused, in every field, directly and through a real road -------------


@pytest.mark.parametrize("shape", list(NOT_PRINCIPALS))
@pytest.mark.parametrize("field", ["target", "outcome", "transition", "evidence"])
def test_a_key_that_is_no_principal_is_refused_in_every_field(
    client: TestClient, shape: str, field: str
) -> None:
    db = db_of(client)
    key = NOT_PRINCIPALS[shape]
    fields: dict[str, Any] = {
        "target_id": "t1",
        "outcome": "ok",
        "transition": None,
        "evidence": {"reads": 1},
    }
    fields[
        {
            "target": "target_id",
            "outcome": "outcome",
            "transition": "transition",
            "evidence": "evidence",
        }[field]
    ] = {"reads": key} if field == "evidence" else key
    before = snapshot(db)
    with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
        audit.record(tx, actor_id=OWNER_ID, action="terminal.close", **fields)
    assert outcome(refused.value)[1:] == OLD and snapshot(db) == before


def test_a_key_that_is_no_principal_is_refused_through_a_real_road(client: TestClient) -> None:
    """A ticket template's name lands in the audit as its target: a 40-character mixed name is refused by the audit, as on main."""
    db = db_of(client)
    from test_ticket_template_store import body as template_body

    body = template_body("A")
    before = snapshot(db)
    answer = client.post(
        "/api/ticket-templates",
        json={"name": NOT_PRINCIPALS["a 40-character mixed run"], "label": "L", "body": body},
    )
    assert outcome(answer)[1:] == OLD and snapshot(db) == before


# -- a malformed (nested) target: the same answer as on main (the outside review's P1) ------------------------------------------------------------------


@pytest.mark.parametrize("inner", ["s" + "k-abcdefgh", "plain"])
def test_a_nested_target_is_refused_for_its_depth_as_on_main(
    client: TestClient, inner: str
) -> None:
    """On main the target stood in one list with the outcome and the transition (depth 1): `[[[x]]]` was `nested too deep`, whatever x."""
    db = db_of(client)
    before = snapshot(db)
    with pytest.raises(ValueError, match="nested too deep"), write_tx(db, None) as tx:
        audit.record(tx, actor_id=OWNER_ID, action="terminal.close", target_id=[[[inner]]], outcome="ok",  # type: ignore[arg-type]
                     evidence={"reads": 1})  # fmt: skip
    assert snapshot(db) == before


# -- remove: an agent only archived projects point at keeps its principal, as on main ------------------------------------------------


def test_remove_of_an_agent_only_archived_projects_point_at() -> None:
    from crewhub_loops.domain import projects

    db = delegation_world()
    for name in ("arch-lead", name_of("sk- + 8")):
        stored_agent(db, name)
        slug = f"arch-{next(_n)}"
        as_owner(db, projects.create_project, slug=slug, key=f"A{next(_n) % 1000}"[:8].upper(), name="Arch",
                 lead_id=name, herdr_session="s")  # fmt: skip
        rev = db.query_one("SELECT revision FROM projects WHERE slug = ?", (slug,))["revision"]  # type: ignore[index]
        as_owner(db, projects.archive_project, slug=slug, revision=rev)
        done = agent_service.remove_agent(db, None, actor=OWNER_OF_WORLD, name=name)
        assert done["removed"] == ["agent"], (
            done
        )  # the principal stays: its name is history on the archived project
        assert db.query_one("SELECT 1 FROM principals WHERE id = ?", (name,)) is not None
        row = db.query_one(
            "SELECT evidence FROM audit_entries WHERE action = 'agents.remove' AND target_id = ?",
            (name,),
        )
        assert row is not None and json.loads(row["evidence"]) == {
            "removed": ["agent"],
            "revokedKeys": 0,
        }


# -- near misses: exactly means exactly -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "near",
    [
        lambda n: n + " ",
        lambda n: " " + n,
        lambda n: n.upper(),
        lambda n: n + "x",
        lambda n: f"for {n} today",
    ],
    ids=[
        "a trailing space",
        "a leading space",
        "upper case",
        "a prefix of a longer string",
        "inside a sentence",
    ],
)
def test_a_near_miss_of_a_stored_name_is_refused(
    client: TestClient, near: Callable[[str], str]
) -> None:
    db = db_of(client)
    name = name_of("32 characters, a digit and a letter")
    stored_agent(db, name)
    value = near(name)
    assert key_like(value)
    with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
        audit.record(
            tx,
            actor_id=OWNER_ID,
            action="terminal.close",
            target_id="t1",
            outcome="ok",
            evidence={"reads": value},
        )
    assert outcome(refused.value)[1:] == OLD


# -- the delegated write by the lead on such an agent: refused at the bind, as today ------------------------------------------------


def test_a_delegated_write_on_such_an_agent_is_refused_at_the_bind_as_today() -> None:
    db = delegation_world()
    name = name_of("sk- + 8")
    stored_agent(db, name)
    args = standard(
        agent_admin.patch_agent,
        db,
        ASK,
        "ops-lead",
        name=name,
        revision=1,
        changes={"display_name": "x"},
    )
    before = snapshot(db)
    with pytest.raises(ApiError) as refused:
        agent_admin.patch_agent(**args)
    assert outcome(refused.value)[1:] == (
        "validation_error",
        "Request contains key-like data",
        None,
    )
    assert snapshot(db) == before


# -- the cost and the guard -----------------------------------------------------------------------------------------------------------


def test_an_ordinary_write_asks_no_lookup(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_lookup(tx: Any) -> Callable[[str], bool]:
        def stored(value: str) -> bool:
            raise AssertionError(f"the lookup ran for a value key_like accepts: {value!r}")

        return stored

    monkeypatch.setattr(audit, "_stored_principal", no_lookup)
    db = db_of(client)
    stored_agent(db, "plain-two")
    ok(
        client.patch(
            "/api/agents/plain-two",
            json={"displayName": "edited", "revision": revision(client, "plain-two")},
        )
    )


def test_the_guard() -> None:
    """Threat model: an honest mistake, not hostile code. (1) `record` judges every value it writes (target, outcome, transition, the
    evidence) through `_check`, and the lookup is the only exemption. (2) Every function that inserts a principal and writes an audit
    record does so with one of the four CREATING words, so its new name is never exempted: a fifth creation road fails this test."""
    tree = ast.parse((SRC / "domain/audit.py").read_text())
    record = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "record"
    )
    judged = [
        ast.unparse(c.args[0])
        for c in ast.walk(record)
        if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "_check"
    ]
    assert sorted(judged) == ["[outcome, transition]", "checked", "target_id"], judged
    check = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_check")
    assert "if key_like(value) and (not stored(value)):" in ast.unparse(check)
    assert audit.CREATING == {"agents.create", "users.create", "lead.choose", "desktop.lead_create"}

    found: dict[str, set[str]] = {}
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        if "record(" not in text or not any(c in text for c in CREATORS):
            continue
        lines = text.splitlines()
        for fn in ast.walk(ast.parse(text)):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            body = "\n".join(lines[fn.lineno - 1 : fn.end_lineno])
            if "record(" not in body or not any(c in body for c in CREATORS):
                continue
            actions = {
                kw.value.value
                for call in ast.walk(fn)
                if isinstance(call, ast.Call)
                and "record" in (getattr(call.func, "attr", ""), getattr(call.func, "id", ""))
                for kw in call.keywords
                if kw.arg == "action" and isinstance(kw.value, ast.Constant)
            }
            if (
                actions
            ):  # a function that only calls a creator holding the record itself is covered there
                found[f"{path.relative_to(SRC).as_posix()}:{fn.name}"] = actions
    assert set(found) >= KNOWN_CREATION_ROADS, set(found)  # the scan still sees the roads it must
    for where, actions in found.items():
        assert actions & audit.CREATING, (where, actions)


# what inserts a principal: the statement, and the functions that do it for a caller
CREATORS = (
    "INSERT INTO principals",
    "insert_agent(",
    "create_agent_rows(",
    "create_user(",
    "complete_setup(",
)
KNOWN_CREATION_ROADS = {
    "domain/agent_admin.py:create_agent_rows",  # agents.create
    "domain/desktop_lead.py:create",  # desktop.lead_create
    "domain/setup_lead.py:choose_lead",  # lead.choose
    "auth/service.py:create_user",  # users.create (its audit hook)
    "auth/store.py:complete_setup",  # users.create (the first account)
}
