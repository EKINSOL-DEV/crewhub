"""CL-952: the removal of an agent clears it as the assistant and from the pinned chats."""

import pytest
from crewhub import paused_said
from fastapi.testclient import TestClient

from test_automations import ADMIN, app, as_, client  # noqa: F401


def make(client: TestClient) -> None:  # noqa: F811
    agent = {"name": "temp", "displayName": "t", "role": "lead", "herdrSession": "s"}
    assert client.post("/api/agents", json=agent).status_code == 201


def test_removing_the_assistant_clears_the_choice(client: TestClient) -> None:  # noqa: F811
    as_(client, ADMIN)
    default = client.get("/api/assistant").json()
    make(client)
    assert client.put("/api/assistant", json={"agentId": "temp"}).json()["stored"] is True

    done = client.delete("/api/agents/temp").json()
    make(client)

    assert client.get("/api/assistant").json() == default
    now = default["assistant"]["displayName"]
    assert done["assistantNow"] == now
    assert f"it was the assistant: now that is {now}, the lead of the Inbox" in paused_said(done)
    again = client.delete("/api/agents/temp").json()  # this one was not the assistant
    assert "assistantNow" not in again
    assert "there is none now" in paused_said({"assistantNow": None})


def test_removing_an_agent_unpins_it(client: TestClient) -> None:  # noqa: F811
    as_(client, ADMIN)
    make(client)
    pins = {"pinnedAgentIds": ["temp", "triage-lead"]}
    assert client.put("/api/me/bubbles", json=pins).json() == pins

    client.delete("/api/agents/temp")
    make(client)

    assert client.get("/api/me/bubbles").json()["pinnedAgentIds"] == ["triage-lead"]


@pytest.mark.parametrize("stored", ['["temp"', '"temp"'])
def test_a_stored_value_that_is_no_list_does_not_stop_the_removal(
    client: TestClient,  # noqa: F811
    stored: str,
) -> None:
    as_(client, ADMIN)
    make(client)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:
        assert conn.execute("UPDATE users SET pinned_bubbles = ?", (stored,)).rowcount

    assert client.delete("/api/agents/temp").status_code == 200

    assert {row["pinned_bubbles"] for row in db.query("SELECT pinned_bubbles FROM users")} == {
        stored
    }
