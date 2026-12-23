"""CL-952: removing an agent also switches off its automations, and the answer names them."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.domain import automations, removed_agents, scheduled_tasks
from crewhub_loops.timeutil import utcnow
from test_automations import ADMIN, P, app, as_, client, rule  # noqa: F401

SLUG = "crewhub-loops"
ASK = {"agent": "temp", "instruction": "Look at this"}
WHY = "temp was removed. Choose who takes this over and switch the task on"


def test_removing_an_agent_also_switches_off_its_automations(
    client: TestClient,  # noqa: F811
) -> None:
    as_(client, ADMIN)

    def make() -> None:
        agent = {"name": "temp", "displayName": "t", "role": "lead", "herdrSession": "s"}
        assert client.post("/api/agents", json=agent).status_code == 201
        assert client.put(f"/api/agents/temp/projects/{SLUG}").status_code == 200

    make()
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    send = [{"type": "send_to", "agent": "temp"}]
    for more in (
        {"name": "Send", "state": "on", "actions": send},
        {"name": "Made by", "state": "on", "filters": {"madeBy": {"id": "temp"}}},
        {"name": "Not on", "state": "off", "actions": send},
        {"name": "Another", "state": "on"},
    ):
        assert client.post(P, json=rule(**more)).status_code == 201

    assert client.delete(f"/api/agents/temp/projects/{SLUG}").status_code == 200
    done = client.delete("/api/agents/temp").json()

    make()
    made = client.post("/api/tickets", json={"project": SLUG, "title": "T"}).json()["ticket"]
    ticket = client.get(f"/api/tickets/{made['key']}").json()["ticket"]
    assert ticket["assignee"] is None
    assert [label["name"] for label in ticket["labels"]] == ["board"]  # `Another` still runs
    states = {a["name"]: a["state"] for a in client.get(P).json()["automations"]}
    assert states == {"Send": "off", "Made by": "off", "Not on": "off", "Another": "on"}
    assert done["pausedAutomations"] == [f"Made by ({SLUG})", f"Send ({SLUG})"]
    assert done["offAutomations"] == [f"Not on ({SLUG})"]


@pytest.mark.parametrize("made_again", ["after the update", "before the update"])
def test_a_new_agent_never_gets_what_was_still_on_for_a_removed_one(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    made_again: str,
) -> None:
    """CL-943: the agent was removed before a removal switched anything off."""
    as_(client, ADMIN)
    tasks = f"/api/projects/{SLUG}/scheduled-tasks"

    def make() -> None:
        agent = {"name": "temp", "displayName": "t", "role": "lead", "herdrSession": "s"}
        assert client.post("/api/agents", json=agent).status_code == 201
        assert client.put(f"/api/agents/temp/projects/{SLUG}").status_code == 200

    def shown() -> list[tuple[str, object]]:
        found = client.get(P).json()["automations"] + client.get(tasks).json()["tasks"]
        return [(one["state"], one["agentRemoved"]) for one in found]

    make()
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    send = rule(name="Send", state="on", actions=[{"type": "send_to", "agent": "temp"}])
    assert client.post(P, json=send).status_code == 201
    task = {
        "name": "Round",
        "state": "on",
        "agent": "temp",
        "instruction": "Look",
        "schedule": {"kind": "every_hours", "n": 1},
    }
    assert client.post(tasks, json=task).status_code == 201
    assert shown() == [("on", None)] * 2

    assert client.delete(f"/api/agents/temp/projects/{SLUG}").status_code == 200
    with monkeypatch.context() as before:
        for rules in (automations, scheduled_tasks):
            before.setattr(rules, "pause_for_removed_agent", lambda *_a, **_k: ([], []))
        assert client.delete("/api/agents/temp").status_code == 200
    assert shown() == [("on", {"name": "temp", "again": False})] * 2  # said while it is still on

    with monkeypatch.context() as before:
        if made_again == "before the update":
            before.setattr(removed_agents, "new_name", lambda *_a, **_k: None)
        make()
    chosen = rule(name="Chosen", state="on", actions=[{"type": "ask", **ASK}])
    assert client.post(P, json=chosen).status_code == 201  # by a person, for the new one
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    client.put(tasks + "-settings", json={"enabled": True, "version": 0})
    scheduled_tasks.tick(db, None, now=utcnow() + timedelta(hours=2))
    key = client.post("/api/tickets", json={"project": SLUG, "title": "T"}).json()["ticket"]["key"]
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["assignee"] is None
    said = ("off", {"name": "temp", "again": True})
    assert sorted(shown(), key=str) == [said, said, ("on", None)]
    runs = db.query("SELECT state, reason, note FROM scheduled_task_runs")
    assert [tuple(run) for run in runs] == [("skipped", "agent_unknown", WHY)]
    sent = db.query("SELECT reason FROM deliveries WHERE recipient_id = 'temp'")
    assert [row["reason"] for row in sent] == ["comment"]  # only what a person chose
