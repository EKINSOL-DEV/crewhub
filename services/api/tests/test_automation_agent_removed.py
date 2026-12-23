"""CL-952: removing an agent also switches off its automations, and the answer names them."""

from fastapi.testclient import TestClient

from test_automations import ADMIN, P, app, as_, client, rule  # noqa: F401

SLUG = "crewhub-loops"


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
