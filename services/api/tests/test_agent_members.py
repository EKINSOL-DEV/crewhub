"""CL-336: the owner sets an agent's project memberships and its operator flag (the routes the agent page calls), each answered with the agent as the page
reads it; an agent key without the right is refused. In memory, the real app."""

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
AGENT = Principal(
    id="press-lead", kind="agent", display_name="press-lead", via="key", agent_role="lead"
)

CHANGED = '{"changed": ["leadId"], "old": {"leadId": null}, "new": {"leadId": "press-lead"}}'


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("members")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with (
        record_in_memory_for_module_app(),
        TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c,
    ):
        assert not list(tmp.rglob("write-boundary.db*"))
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def operator(client: TestClient) -> bool:
    return next(a for a in client.get("/api/agents").json()["agents"] if a["id"] == "press-lead")[
        "isOperator"
    ]


def test_the_owner_adds_and_removes_a_membership_and_sets_the_operator_flag(
    client: TestClient,
) -> None:
    as_(client, OWNER)
    path = "/api/agents/press-lead/projects/acme-reach"
    added = client.put(path, json={}).json()["agent"]
    assert "acme-reach" in [p["slug"] for p in added["projects"]["member"]]
    assert client.put(path, json={}).status_code == 200  # twice changes nothing
    gone = client.delete(path).json()["agent"]
    assert "acme-reach" not in [p["slug"] for p in gone["projects"]["member"]]
    agent = next(a for a in client.get("/api/agents").json()["agents"] if a["id"] == "press-lead")
    on = client.put(
        "/api/agents/press-lead/operator", json={"value": True, "revision": agent["revision"]}
    )
    assert on.status_code == 200 and operator(client) is True
    stale = client.put(
        "/api/agents/press-lead/operator", json={"value": False, "revision": agent["revision"]}
    )
    assert stale.status_code == 409  # the page sends the revision it read
    off = client.put(
        "/api/agents/press-lead/operator",
        json={"value": False, "revision": on.json()["agent"]["revision"]},
    )
    assert off.status_code == 200 and operator(client) is False
    as_(client, AGENT)  # an agent key without the right
    assert client.put(path, json={}).status_code == 403
    assert (
        client.put(
            "/api/agents/press-lead/operator", json={"value": True, "revision": 1}
        ).status_code
        == 403
    )


def test_the_owner_reads_the_last_changes_of_an_agent_and_an_agent_key_is_refused(
    client: TestClient,
) -> None:
    """CL-337: who, when and what of the memberships and flags of ONE agent, newest first, capped; nothing else leaves."""
    as_(client, OWNER)
    path = "/api/agents/press-lead/projects/acme-reach"
    client.put(path, json={})
    client.delete(path)
    read = client.get("/api/agents/press-lead/changes")
    assert read.status_code == 200
    changes = read.json()["changes"]
    assert [c["action"] for c in changes[:2]] == ["membership.remove", "membership.add"]
    assert changes[0]["id"] > changes[1]["id"]  # newest first
    first = changes[0]
    assert set(first) == {
        *("id", "at", "action", "outcome", "project"),
        *("actorId", "actorName", "actorKind", "actorNow"),
    }
    assert (first["actorKind"], first["actorNow"]) == ("user", None)
    assert first["actorId"] == OWNER_ID and first["project"] == "acme-reach"
    assert first["outcome"] == "removed" and first["at"]
    assert len(client.get("/api/agents/press-lead/changes?limit=1").json()["changes"]) == 1
    assert (
        client.get("/api/agents/press-lead/changes?limit=51").status_code == 400
    )  # the cap (the app answers a bad query as 400)
    assert client.get("/api/agents/nobody-here/changes").status_code == 404
    as_(client, AGENT)  # an agent key without the right
    assert client.get("/api/agents/press-lead/changes").status_code == 403


def test_the_three_histories_show_a_shown_name_only_in_the_lines_from_after_it_was_given(
    client: TestClient,
) -> None:
    """CL-949: the project, the ticket and the agent, through the real change of a shown name."""
    assert isinstance(client.app, FastAPI)
    db = client.app.state.chl.db

    def lines() -> list[str]:
        """One new line in each history; who did it in all of them, newest first."""
        as_(client, OWNER)
        with db.write() as conn:
            project = conn.execute("SELECT id FROM projects WHERE slug = 'acme-reach'").fetchone()
            conn.execute(
                "INSERT INTO events (ts, type, project_id, actor_id, payload) VALUES"
                " (?, 'project.updated', ?, ?, ?)",
                (now_iso(), project["id"], AGENT.id, CHANGED),
            )
            conn.execute(
                "INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts)"
                " VALUES (?, ?, 'title', '\"a\"', '\"b\"', ?)",
                (ticket, AGENT.id, now_iso()),
            )
            conn.execute(
                "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, outcome)"
                " VALUES (?, ?, 'membership.add', 'ops-lead', '{}', 'added')",
                (now_iso(), AGENT.id),
            )
        project_lines = client.get("/api/projects/acme-reach/history").json()["items"]
        assert all(
            i["leads"]["press-lead"]["displayName"] == i["actor"]["displayName"]
            for i in project_lines
            if i["actor"]["id"] == AGENT.id
        )
        seen = [
            [i["actor"]["displayName"] for i in project_lines if i["actor"]["id"] == AGENT.id],
            [
                i["actor"]["displayName"]
                for i in client.get(f"/api/tickets/{ticket}/history").json()["history"]
                if i["actor"]["id"] == AGENT.id
            ],
            [
                i["actorName"]
                for i in client.get("/api/agents/ops-lead/changes").json()["changes"]
                if i["actorId"] == AGENT.id
            ],
        ]
        assert seen[0] == seen[1] == seen[2]
        return seen[0]

    as_(client, OWNER)
    made = client.post("/api/tickets", json={"project": "acme-reach", "title": "A title"})
    ticket = made.json()["ticket"]["id"]
    assert lines() == ["press-lead"]
    for name in ("The (press)\nlead", "Another name"):
        agent = next(
            a for a in client.get("/api/agents").json()["agents"] if a["id"] == "press-lead"
        )
        done = client.patch(
            "/api/agents/press-lead", json={"displayName": name, "revision": agent["revision"]}
        )
        assert done.status_code == 200, done.text
        time.sleep(0.002)  # the next line is from a later millisecond
        if name != "Another name":
            assert lines() == ["The [press]?lead", "press-lead"]
    assert lines() == ["Another name", "press-lead", "press-lead"]
