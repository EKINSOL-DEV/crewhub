"""CL-772 point 4, in memory: the chat's summary of an agent names the ticket of a question card
that agent put to the person reading, while it is open, and nothing once it is answered. The chip
under a queued message leads with it."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

PERSON = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
CONFIG = Path(__file__).resolve().parents[3] / "config"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c:
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def open_question(client: TestClient) -> object:
    as_(client, PERSON)
    got = client.get("/api/agents/loop-lead/summary")
    assert got.status_code == 200, got.text
    return got.json()["openQuestion"]


def test_the_summary_names_the_open_question_card_until_it_is_answered(client: TestClient) -> None:
    as_(client, LEAD)
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Plan"})
    assert made.status_code == 201, made.text
    key = made.json()["ticket"]["key"]
    assert open_question(client) is None, "no card yet"

    as_(client, LEAD)  # a card for ANOTHER person is not the reader's
    other = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Theirs"})
    theirs = client.post(
        f"/api/tickets/{other.json()['ticket']['key']}/grill",
        json={"questions": ["Who?"], "addressee": "member-a"},
    )
    assert theirs.status_code == 201, theirs.text
    assert open_question(client) is None, "the card waits on another person"

    as_(client, LEAD)
    asked = client.post(
        f"/api/tickets/{key}/grill", json={"questions": ["Which?"], "addressee": OWNER_ID}
    )
    assert asked.status_code == 201, asked.text
    got = open_question(client)
    assert isinstance(got, dict) and got["ticketKey"] == key and got["url"].endswith(f"/t/{key}")
    assert "Which?" not in str(got), "the key and the link only, never the question's words"

    answered = client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": "This one."})
    assert answered.status_code == 200, answered.text
    assert open_question(client) is None, "an answered card is not open"

    # the ticket waits on the person again, through a question in a plain comment: no card is open
    as_(client, LEAD)
    again = client.post(
        f"/api/tickets/{key}/comments", json={"bodyMarkdown": f"@{OWNER_ID} QUESTION ok?"}
    )
    assert again.status_code == 201, again.text
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["waitingOn"]["id"] == OWNER_ID
    assert open_question(client) is None, "a wait without an open card names no card"
