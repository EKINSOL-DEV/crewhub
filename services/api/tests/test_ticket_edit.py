"""CL-319: who may change a ticket's description or title (the creator, the assignee, the project's lead, an operator; a person as
before; a stranger agent is refused on those two fields only), the history that says who and keeps the previous text, and the command
`crewhub ticket edit` (it sends the version it read; a conflict changes nothing). In memory, through the real app."""

import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from project_place import member

CONFIG = Path(__file__).resolve().parents[3] / "config"
PERSON = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def agent(name: str, **kw: Any) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead", **kw)


LOOP_LEAD = agent("loop-lead")  # the lead of crewhub-loops
CREATOR = agent("ops-lead")
ASSIGNEE = agent("press-lead")
STRANGER = agent("reach-lead")
OPERATOR = agent("triage-lead", operator=True)


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("edit")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with (
        record_in_memory_for_module_app(),
        TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c,
    ):
        assert not list(tmp.rglob("write-boundary.db*"))
        as_(c, PERSON)
        for name in ("ops-lead", "reach-lead"):  # they lead another project and are members here
            member(c, name)
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def make(client: TestClient, who: Principal, text: str = "first text") -> str:
    as_(client, who)
    made = client.post(
        "/api/tickets",
        json={"project": "crewhub-loops", "title": "Edit me", "bodyMarkdown": text},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["ticket"]["key"])


def edit(client: TestClient, key: str, who: Principal, **fields: Any) -> Any:
    as_(client, who)
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    return client.patch(f"/api/tickets/{key}", json={"version": version, **fields})


def test_the_four_who_may_and_a_person_as_before(client: TestClient) -> None:
    key = make(client, CREATOR)
    as_(client, LOOP_LEAD)
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    assert (
        client.patch(
            f"/api/tickets/{key}", json={"version": version, "assigneeId": "press-lead"}
        ).status_code
        == 200
    )
    assert edit(client, key, CREATOR, bodyMarkdown="by the creator").status_code == 200
    assert edit(client, key, ASSIGNEE, bodyMarkdown="by the assignee").status_code == 200
    assert edit(client, key, LOOP_LEAD, title="by the project lead").status_code == 200
    assert edit(client, key, OPERATOR, title="by an operator").status_code == 200
    member = Principal(
        id="member-a", kind="user", display_name="Member A", via="session", role="member"
    )  # CL-752: the tests' seed member, by role
    assert (
        edit(client, key, member, bodyMarkdown="a person who is no admin, as before").status_code
        == 200
    )
    assert edit(client, key, PERSON, bodyMarkdown="the owner").status_code == 200


def test_a_stranger_agent_is_refused_on_body_and_title_and_keeps_what_it_may_do(
    client: TestClient,
) -> None:
    key = make(client, LOOP_LEAD)
    for fields in ({"bodyMarkdown": "mine now"}, {"title": "Renamed"}):
        refused = edit(client, key, STRANGER, **fields)
        assert (
            refused.status_code == 403 and "creator" in refused.text and "operator" in refused.text
        )
    shown = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert shown["title"] == "Edit me" and "first text" in shown["bodyMarkdown"]
    assert (
        edit(client, key, STRANGER, priority="high").status_code == 200
    )  # the other fields: today's rules
    assert (
        edit(client, key, STRANGER, bodyMarkdown="first text").status_code == 200
    )  # the same text: nothing to change


def test_the_history_says_who_and_the_previous_text_is_kept(client: TestClient) -> None:
    key = make(client, LOOP_LEAD, "the original description")
    assert edit(client, key, LOOP_LEAD, bodyMarkdown="the new description").status_code == 200
    as_(client, PERSON)
    history = client.get(f"/api/tickets/{key}/history").json()
    bodies = [h for h in history["history"] if h["field"] == "body"]
    assert bodies and bodies[-1]["actor"]["id"] == "loop-lead"
    listed = client.get(f"/api/tickets/{key}/body-revisions").json()["revisions"]
    assert (
        len(listed) == 1
        and listed[0]["changedBy"]["id"] == "loop-lead"
        and listed[0]["version"] >= 1
    )
    one = client.get(f"/api/tickets/{key}/body-revisions/{listed[0]['id']}").json()["revision"]
    assert "the original description" in one["bodyMarkdown"] and one["body"]["doc"]
    assert client.get(f"/api/tickets/{key}/body-revisions/999999").status_code == 404
    again = edit(
        client, key, LOOP_LEAD, bodyMarkdown="the new description"
    )  # unchanged: no new revision
    assert again.status_code == 200
    assert len(client.get(f"/api/tickets/{key}/body-revisions").json()["revisions"]) == 1


def test_a_revision_is_append_only_and_an_admin_key_cannot_move_onto_an_external_agent(
    client: TestClient,
) -> None:
    key = make(client, LOOP_LEAD, "text")
    edit(client, key, LOOP_LEAD, bodyMarkdown="changed text")
    state = client.app.state.chl  # type: ignore[attr-defined]
    for sql in (
        "UPDATE ticket_body_revisions SET body_text = 'x'",
        "DELETE FROM ticket_body_revisions",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            with state.db.write() as conn:
                conn.execute(sql)
    with (
        state.db.write() as conn
    ):  # an external agent, and a key row that tries to become admin on it
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('botx', 'agent', 'botx', 'now')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, external) VALUES ('botx', 'external:none', 'lead', 1)"
        )
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope)"
            " VALUES ('fpx', 'loop-lead', ?, 'now', 'admin')",
            ("e" * 64,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        with state.db.write() as conn:
            conn.execute("UPDATE agent_keys SET agent_id = 'botx' WHERE fingerprint = 'fpx'")


ROOT = Path(__file__).resolve().parents[3]


def load_cli() -> Any:
    sys.path.insert(0, str(ROOT / "clients"))
    try:
        import crewhub
    except SystemExit:
        pytest.skip("the CLI refuses to load from this checkout", allow_module_level=False)
    return crewhub


class FakeApi:
    def __init__(self, version: int, conflict: bool = False) -> None:
        self.version = version
        self.conflict = conflict
        self.calls: list[tuple[str, str, Any]] = []

    def request(self, method: str, path: str, body: Any = None) -> Any:
        crewhub = load_cli()
        self.calls.append((method, path, body))
        if method == "GET":
            return {"ticket": {"key": "CL-9", "version": self.version, "bodyMarkdown": "old"}}
        if self.conflict:
            raise crewhub.CliError("version_conflict: Ticket version changed", 1, None, 409)
        return {"ticket": {"key": "CL-9", "version": self.version + 1}}


def run_edit(api: FakeApi, **given: Any) -> tuple[int, str]:
    import argparse
    import contextlib
    import io

    crewhub = load_cli()
    fields: dict[str, Any] = {"body_file": None, "body": None, "title": None, "json": False}
    args = argparse.Namespace(ref="CL-9", **{**fields, **given})
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = crewhub.cmd_ticket_edit(api, args)
    return code, out.getvalue()


def test_the_command_sends_the_version_it_read() -> None:
    api = FakeApi(version=7)
    code, said = run_edit(api, body="new text", title="New title")
    assert code == 0 and "description and title saved" in said
    assert api.calls[0] == ("GET", "/api/tickets/CL-9", None)
    assert api.calls[1] == (
        "PATCH",
        "/api/tickets/CL-9",
        {"version": 7, "bodyMarkdown": "new text", "title": "New title"},
    )


def test_a_version_conflict_changes_nothing_and_says_so_in_one_sentence() -> None:
    crewhub = load_cli()
    api = FakeApi(version=7, conflict=True)
    with pytest.raises(crewhub.CliError) as raised:
        run_edit(api, body="new text")
    message = str(raised.value)
    assert "nothing was changed" in message and "ticket show CL-9 --body" in message
    assert json.dumps(api.calls[-1][2]).count("version") == 1


def test_a_corrupt_stored_envelope_reads_back_as_text_never_a_500(client: TestClient) -> None:
    key = make(client, LOOP_LEAD, "text")
    edit(client, key, LOOP_LEAD, bodyMarkdown="changed text")
    state = client.app.state.chl  # type: ignore[attr-defined]
    ticket = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))
    with (
        state.db.write() as conn
    ):  # a stored envelope the renderer cannot walk, and one that is not JSON
        conn.execute(
            "INSERT INTO ticket_body_revisions (ticket_id, version, actor_id, ts, body_json, body_text)"
            " VALUES (?, 1, 'loop-lead', 'now', '{\"doc\": {\"type\": 5}}', 'plain one')",
            (ticket["id"],),
        )
        conn.execute(
            "INSERT INTO ticket_body_revisions (ticket_id, version, actor_id, ts, body_json, body_text)"
            " VALUES (?, 1, 'loop-lead', 'now', 'not json', 'plain two')",
            (ticket["id"],),
        )
    as_(client, PERSON)
    listed = client.get(f"/api/tickets/{key}/body-revisions").json()["revisions"]
    for item, expected in zip(listed[:2], ("plain two", "plain one"), strict=True):
        one = client.get(f"/api/tickets/{key}/body-revisions/{item['id']}")
        assert one.status_code == 200, one.text
        revision = one.json()["revision"]
        assert revision["bodyMarkdown"] == expected and revision["rendered"] is False


def test_revision_id_and_limit_are_validated_not_a_500(client: TestClient) -> None:
    key = make(client, LOOP_LEAD, "text")
    as_(client, PERSON)
    for path in (
        f"/api/tickets/{key}/body-revisions/{2**63}",
        f"/api/tickets/{key}/body-revisions/0",
        f"/api/tickets/{key}/body-revisions/abc",
        f"/api/tickets/{key}/body-revisions?limit=0",
        f"/api/tickets/{key}/body-revisions?limit=999999999999999999999",
    ):
        assert client.get(path).status_code in (400, 404, 422), path
    assert client.get(f"/api/tickets/{key}/body-revisions/{2**63 - 1}").status_code == 404


def test_the_release_carrier_overwrite_keeps_the_text_it_replaces(client: TestClient) -> None:
    from crewhub_loops.domain import release_actions, releases
    from crewhub_loops.domain.tickets import create_ticket, get_ticket

    db = client.app.state.chl.db  # type: ignore[attr-defined]
    slug = "crewhub-loops"
    original, other = [
        create_ticket(db, None, project=slug, actor_id=PERSON.id, title=title, status="done")
        for title in ("Original", "Replacement")
    ]
    made = releases.create_release(
        db,
        None,
        slug,
        actor_id=PERSON.id,
        snapshot=[(original["id"], original["version"])],
        public_url="https://example.invalid",
    )
    key = get_ticket(db, made["ticket_id"])["key"]
    assert (
        edit(client, key, PERSON, bodyMarkdown="a description a person edited").status_code == 200
    )
    changed = release_actions.patch_release(
        db,
        None,
        made["id"],
        actor_id=PERSON.id,
        is_admin=True,
        revision=made["revision"],
        ticket_ids=[other["id"]],
    )
    repeated = release_actions.patch_release(
        db,
        None,
        made["id"],
        actor_id=PERSON.id,
        is_admin=True,
        revision=changed["revision"],
        ticket_ids=[other["id"]],
    )
    assert repeated["revision"] == changed["revision"]
    assert "Replacement" in get_ticket(db, key)["body_text"]
    as_(client, PERSON)
    listed = client.get(f"/api/tickets/{key}/body-revisions").json()["revisions"]
    assert len(listed) == 2 and listed[0]["changedBy"]["id"] == PERSON.id
    one = client.get(f"/api/tickets/{key}/body-revisions/{listed[0]['id']}").json()["revision"]
    assert "a description a person edited" in one["bodyMarkdown"]
    bodies = [
        h
        for h in client.get(f"/api/tickets/{key}/history").json()["history"]
        if h["field"] == "body"
    ]
    assert bodies and bodies[-1]["actor"]["id"] == PERSON.id  # the line says who, as for any change


# The source-text guard on writes of a ticket's description or title lives in test_ticket_text_guard.py (CL-320: it counts statements).
