"""CL-906: a rate-limited question can start a wait or leave the existing one in place."""

import pytest

from conftest import RealDoor
from crewhub_loops.domain import progress
from crewhub_loops.domain.tickets import get_ticket
from door_checks import PROJECT_LEAD, new_ticket
from test_park_kept_every_writer import history


@pytest.mark.parametrize("recipient", ["tess", "mira"])
def test_a_rate_limited_question_does_not_claim_a_kept_wait_as_a_new_ask(
    real_door: RealDoor, recipient: str
) -> None:
    db = real_door.db
    creator = real_door.session("mira", "member")
    real_door.session("tess", "member")
    ticket = new_ticket(creator, {"origin": real_door.origin})
    lead = real_door.key(PROJECT_LEAD, "lead")
    url = f"/api/tickets/{ticket['key']}/progress"
    first = lead.post(url, json={"kind": "question", "text": "Which colour?", "addressee": "mira"})
    assert first.status_code == 201 and first.json()["waitChanged"]
    assert first.json()["waitingOn"]["id"] == "mira"
    before = get_ticket(db, ticket["id"])
    assert before["waiting_asker_id"] == PROJECT_LEAD

    limited = lead.post(
        url, json={"kind": "question", "text": "Which size?", "addressee": recipient}
    )
    assert limited.status_code == 429
    error = limited.json()["error"]
    assert error["code"] == "progress_rate"
    retry = int(limited.headers["Retry-After"])
    assert 0 < retry <= progress.RATE_SECONDS + 1
    assert error["detail"] == {"retryAfter": retry, "asked": False, "waitingOn": "mira"}
    assert "still waits on mira" in error["message"]
    assert "the question was asked" not in error["message"]
    assert get_ticket(db, ticket["id"]) == before
    assert history(db, ticket["id"], "waiting_on") == [(PROJECT_LEAD, None, "mira")]
    assert lead.get(url).json()["progress"] == [first.json()["progress"]]


def test_a_rate_limited_question_that_starts_a_wait_still_confirms_it(real_door: RealDoor) -> None:
    creator = real_door.session("mira", "member")
    ticket = new_ticket(creator, {"origin": real_door.origin})
    lead = real_door.key(PROJECT_LEAD, "lead")
    url = f"/api/tickets/{ticket['key']}/progress"
    started = lead.post(url, json={"kind": "start", "text": "Starting"})
    assert started.status_code == 201

    limited = lead.post(url, json={"kind": "question", "text": "Which colour?"})
    assert limited.status_code == 429
    error = limited.json()["error"]
    retry = int(limited.headers["Retry-After"])
    assert 0 < retry <= progress.FLOOR_SECONDS + 1
    assert error["detail"] == {"retryAfter": retry, "asked": True, "waitingOn": "mira"}
    assert "the question was asked" in error["message"]
    current = get_ticket(real_door.db, ticket["id"])
    assert current["waiting_on_id"] == "mira" and current["waiting_asker_id"] == PROJECT_LEAD
    assert current["version"] == ticket["version"] + 1
    assert lead.get(url).json()["progress"] == [started.json()["progress"]]

    repeated = lead.post(url, json={"kind": "question", "text": "Which colour?"})
    assert repeated.status_code == 429
    assert repeated.json()["error"]["detail"]["asked"] is False
    assert get_ticket(real_door.db, ticket["id"]) == current
    assert history(real_door.db, ticket["id"], "waiting_on") == [(PROJECT_LEAD, None, "mira")]

    inferred = lead.post(url, json={"text": "Which size?"})
    assert inferred.status_code == 429
    assert inferred.json()["error"]["detail"] == {
        "retryAfter": int(inferred.headers["Retry-After"])
    }
    assert get_ticket(real_door.db, ticket["id"]) == current
