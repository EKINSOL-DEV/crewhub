"""CL-312 step 7 (c): the trigger "a ticket is assigned" (contract section 16). In memory: a person assigns a
ticket and a rule `assigned, to role X` fires once; an assignment made by an automation fires nothing; the
preview shows the assignment and the validator refuses `to`/`by` with another WHEN."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from test_automations import ADMIN, CONFIG, P, as_, codes, rule


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as c:
        yield c


def runs(client: TestClient) -> list[dict]:
    state = client.app.state.chl  # type: ignore[attr-defined]
    return [dict(r) for r in state.db.query("SELECT * FROM automation_runs ORDER BY rowid")]


def assign(client: TestClient, key: str, who: str) -> None:
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    done = client.patch(f"/api/tickets/{key}", json={"version": version, "assigneeId": who})
    assert done.status_code == 200, done.text


def test_a_person_assigns_a_ticket_and_the_rule_for_that_role_fires_once(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    when = {"type": "assigned"}
    made = client.post(
        P,
        json=rule(
            name="Builder got one",
            state="on",
            when=when,
            filters={"to": {"role": "probe"}, "by": {"kind": "user"}},
            actions=[{"type": "add_label", "label": "board"}],
        ),
    )
    assert made.status_code == 201, made.text
    assert made.json()["automation"]["moment"] == "assigned"
    other = client.post(
        P,
        json=rule(
            name="Leads only",
            state="on",
            when=when,
            filters={"to": {"role": "lead"}},
            actions=[{"type": "add_label", "label": "agents"}],
        ),
    ).json()["automation"]
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "T"}).json()[
        "ticket"
    ]["key"]
    assert runs(client) == []  # creating a ticket is not an assignment
    assign(client, key, "build-reader")  # a person assigns it to an agent whose role is probe
    [only] = runs(client)
    assert (
        only["outcome"] == "ok" and only["automation_id"] != other["id"]
    )  # the lead rule did not fire
    labels = [la["name"] for la in client.get(f"/api/tickets/{key}").json()["ticket"]["labels"]]
    assert labels == ["board"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    seq = state.db.query_one(
        "SELECT MAX(seq) AS s FROM events WHERE type = 'ticket.updated' AND payload LIKE '%\"new\":\"build-reader\"%'"
    )["s"]
    ticket_id = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    with write_tx(state.db, state.bus) as tx:  # the SAME assignment event, evaluated a second time
        tx.automation_candidates = [
            {
                "seq": seq,
                "type": "ticket.assigned",
                "ticket_id": ticket_id,
                "project_id": None,
                "payload": {
                    "changed": ["assignee"],
                    "assignee": {"old": None, "new": "build-reader"},
                },
                "actor_id": OWNER_ID,
            }
        ]
    assert len(runs(client)) == 1  # once


def test_an_assignment_an_automation_made_fires_nothing(client: TestClient) -> None:
    as_(client, ADMIN)
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    sender = client.post(
        P,
        json=rule(name="Hand over", state="on", actions=[{"type": "send_to", "agent": "@lead"}]),
    ).json()["automation"]
    watcher = client.post(
        P,
        json=rule(
            name="On assigned",
            state="on",
            when={"type": "assigned"},
            actions=[{"type": "add_label", "label": "board"}],
        ),
    ).json()["automation"]
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "T"}).json()[
        "ticket"
    ]["key"]
    assert (
        client.get(f"/api/tickets/{key}").json()["ticket"]["assignee"]["id"] == "loop-lead"
    )  # the send_to assigned it
    by_automation = {r["automation_id"] for r in runs(client)}
    assert by_automation == {sender["id"]}  # the `assigned` rule did not fire on that assignment
    assert watcher["id"] not in by_automation


def test_the_preview_shows_the_assignment_and_to_and_by_belong_to_assigned_only(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "T"}).json()[
        "ticket"
    ]["key"]
    assign(client, key, "build-reader")
    saved = client.post(
        P,
        json=rule(
            name="Probes",
            when={"type": "assigned"},
            filters={"to": {"role": "probe"}},
            actions=[{"type": "add_label", "label": "board"}],
        ),
    ).json()["automation"]
    shown = client.get(f"{P}/{saved['id']}/preview").json()
    first = shown["entries"][0]
    assert first["ticket"]["key"] == key and first["result"] == "would_act"
    assert first["event"]["type"] == "assigned" and first["event"]["assignee"] == {
        "old": None,
        "new": "build-reader",
    }
    wrong = client.post(P, json=rule(filters={"to": {"role": "probe"}}))  # `to` with another WHEN
    assert wrong.status_code == 400 and ("filters.to", "filter_unknown") in codes(wrong)
    bad = client.post(P, json=rule(when={"type": "assigned"}, filters={"to": {"role": "wizard"}}))
    assert ("filters.to", "filter_value_invalid") in codes(bad)


def test_a_ticket_handed_to_the_lead_when_its_agent_is_removed_fires_the_assigned_rule_once(
    client: TestClient,
) -> None:
    """CL-610 q6: the hand-over of an agent's open tickets is an assignment like any other (the event carries `assignee`)."""
    as_(client, ADMIN)
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "T"}).json()[
        "ticket"
    ]["key"]
    assign(client, key, "build-reader")
    state = client.app.state.chl  # type: ignore[attr-defined]
    with (
        state.db.write() as conn
    ):  # only a member can be removed (an agent with no row keeps its tickets)
        conn.execute(
            "INSERT OR IGNORE INTO agent_projects (agent_id, project_id, added_by, added_at)"
            f" SELECT 'build-reader', id, '{OWNER_ID}', '2026-01-01T00:00:00.000Z' FROM projects WHERE slug = 'crewhub-loops'"
        )
    made = client.post(
        P,
        json=rule(
            name="Lead got one",
            state="on",
            when={"type": "assigned"},
            filters={"to": {"role": "lead"}, "by": {"kind": "user"}},
            actions=[{"type": "add_label", "label": "board"}],
        ),
    )
    assert made.status_code == 201, made.text
    assert runs(client) == []  # the earlier assignment was before the rule
    removed = client.delete("/api/agents/build-reader/projects/crewhub-loops")
    assert removed.status_code == 200, removed.text
    ticket = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert ticket["assignee"]["id"] == "loop-lead"  # handed to the project's lead
    [only] = runs(client)
    assert only["outcome"] == "ok"
    assert [la["name"] for la in ticket["labels"]] == ["board"]
