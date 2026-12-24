"""CL-952: an automation that went off with its agent keeps saying why, until somebody chooses."""

from fastapi.testclient import TestClient

from test_automations import ADMIN, P, app, as_, client, rule  # noqa: F401

SLUG = "crewhub-loops"


def test_an_automation_says_that_its_agent_was_removed_until_somebody_chooses(
    client: TestClient,  # noqa: F811
) -> None:
    as_(client, ADMIN)

    def make() -> None:
        agent = {"name": "temp", "displayName": "t", "role": "lead", "herdrSession": "s"}
        assert client.post("/api/agents", json=agent).status_code == 201
        assert client.put(f"/api/agents/temp/projects/{SLUG}").status_code == 200

    def remove() -> None:
        assert client.delete(f"/api/agents/temp/projects/{SLUG}").status_code == 200
        assert client.delete("/api/agents/temp").status_code == 200

    def said() -> dict[str, object]:
        return {a["name"]: a["agentRemoved"] for a in client.get(P).json()["automations"]}

    def save(which: str, **more: object) -> None:
        now = next(a for a in client.get(P).json()["automations"] if a["name"] == which)
        body = {k: now[k] for k in ("name", "when", "filters", "actions", "stopAfter", "state")}
        done = client.put(f"{P}/{now['id']}", json={**body, "version": now["version"], **more})
        assert done.status_code == 200, done.text

    make()
    send = {"actions": [{"type": "send_to", "agent": "temp"}]}
    for more in (
        {"name": "Send", "state": "on", **send},
        {"name": "By", "state": "off", "filters": {"madeBy": {"id": "temp"}}},
        {"name": "Another", "state": "off"},
    ):
        assert client.post(P, json=rule(**more)).status_code == 201
    assert set(said().values()) == {None}

    remove()
    gone = {"name": "temp", "again": False}
    assert said() == {"Send": gone, "By": gone, "Another": None}

    make()
    again = {"name": "temp", "again": True}
    save("Send", name="Send it")  # another name is no choice of an agent
    assert said() == {"Send it": again, "By": again, "Another": None}
    save("Send it", state="on")
    save("Send it", state="off")
    save("By", filters={})
    assert set(said().values()) == {None}
