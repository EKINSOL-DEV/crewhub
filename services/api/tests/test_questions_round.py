"""CL-272, in memory: a ROUND of questions on an ORDINARY ticket (the Grill machinery opened to every kind): choices and a recommended answer are kept, each answer is saved as it is given and
can be changed until the last one, the agent is told once (one comment with the pairs, the wait flips back), the board card counts the questions that wait, a held answer clears no wait, somebody who may not ask is refused, and a second round is the next round."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from project_place import member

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
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as c:
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def test_a_round_of_questions_on_an_ordinary_ticket(client: TestClient) -> None:
    as_(client, PERSON)
    key = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "Plan", "kind": "task"}
    ).json()["ticket"]["key"]
    as_(client, LEAD)
    asked = [
        {"question": "Ship it?", "options": ["yes", "no"], "recommended": "yes"},
        "Which colour?",
    ]
    posted = client.post(f"/api/tickets/{key}/grill", json={"questions": asked})
    assert posted.status_code == 201, posted.text
    first = posted.json()["grill"]["questions"][0]
    assert (first["options"], first["recommended"], first["round"]) == (["yes", "no"], "yes", 1)
    ticket = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert ticket["waitingOn"]["id"] == OWNER_ID and ticket["openQuestions"] == 2
    stranger = Principal(
        id="letters-lead", kind="agent", display_name="letters-lead", via="key", agent_role="lead"
    )
    as_(client, PERSON)
    member(client, "letters-lead")
    as_(
        client, stranger
    )  # a member who may not ask: refused alike on an ordinary and a grill ticket
    refused = client.post(f"/api/tickets/{key}/grill", json={"questions": ["Hm?"]})
    as_(client, PERSON)
    grill_key = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "G", "kind": "grill"}
    ).json()["ticket"]["key"]
    as_(client, stranger)
    on_grill = client.post(f"/api/tickets/{grill_key}/grill", json={"questions": ["Hm?"]})
    assert refused.status_code == on_grill.status_code == 403
    assert refused.json() == on_grill.json()

    as_(client, PERSON)
    assert client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": "no"}).status_code == 200
    assert (
        client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": "yes"}).status_code == 200
    )  # changed: nobody was told yet
    assert (
        client.get(f"/api/tickets/{key}").json()["ticket"]["waitingOn"]["id"] == OWNER_ID
    )  # a held answer clears no wait
    held = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert (
        held["waitingOn"]["id"] == OWNER_ID and held["openQuestions"] == 1
    )  # a held answer clears no wait
    assert (
        client.post(f"/api/tickets/{key}/grill/2/answer", json={"text": "Green."}).json()["grill"][
            "unsent"
        ]
        == 0
    )
    after = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert after["waitingOn"]["id"] == "loop-lead" and after["openQuestions"] == 0
    told = [
        c
        for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]
        if "Answers to the questions" in str(c["body"])
    ]
    assert len(told) == 1 and "yes" in str(told[0]["body"]) and "Green." in str(told[0]["body"])

    as_(client, LEAD)
    again = client.post(f"/api/tickets/{key}/grill", json={"questions": ["And the font?"]}).json()[
        "grill"
    ]["questions"]
    assert [(q["position"], q["round"]) for q in again] == [(1, 1), (2, 1), (3, 2)]
