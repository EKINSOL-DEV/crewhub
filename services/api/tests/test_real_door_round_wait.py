"""A round owns one wait, even when a question contains a second, addressed paragraph."""

import pytest

from comment_notices import has_mention
from conftest import RealDoor
from crewhub_loops.domain.tickets import get_ticket
from door_checks import PROJECT_LEAD, new_ticket
from test_park_kept_every_writer import history

QUESTION = "Which day?\n\n@tess Q: Dates?"


@pytest.mark.parametrize("addressee", ["luca", None, "tess"])
def test_withdrawal_clears_the_round_wait_even_with_a_question_marker(
    real_door: RealDoor, addressee: str | None
) -> None:
    db = real_door.db
    creator = real_door.session("mira", "member")
    real_door.session("tess", "member")
    real_door.session("luca", "member")
    ticket = new_ticket(creator, {"origin": real_door.origin})
    lead = real_door.key(PROJECT_LEAD, "lead")
    url = f"/api/tickets/{ticket['key']}/grill"
    target = {} if addressee is None else {"addressee": addressee}
    asked = lead.post(url, json={"questions": ["Where?", QUESTION], **target})
    assert asked.status_code == 201
    second = asked.json()["grill"]["questions"][1]
    assert has_mention(db, second["questionCommentId"], "tess")
    current = get_ticket(db, ticket["id"])
    assert current["assignee_id"] == current["waiting_asker_id"] == PROJECT_LEAD
    expected = addressee or "mira"
    assert current["waiting_on_id"] == expected
    assert history(db, ticket["id"], "waiting_on") == [(PROJECT_LEAD, None, expected)]

    assert lead.post(url + "/rounds/1/withdraw").status_code == 200
    after = get_ticket(db, ticket["id"])
    assert after["waiting_on_id"] is None and after["waiting_asker_id"] is None


@pytest.mark.parametrize("withdrawn", [False, True], ids=["open", "withdrawn"])
def test_an_ordinary_comment_keeps_its_wait_and_excerpt_through_an_unrelated_round(
    real_door: RealDoor, withdrawn: bool
) -> None:
    db = real_door.db
    creator = real_door.session("mira", "member")
    recipient = real_door.session("tess", "member")
    ticket = new_ticket(creator, {"origin": real_door.origin})
    lead = real_door.key(PROJECT_LEAD, "lead")
    url = f"/api/tickets/{ticket['key']}"

    ordinary = "Which city?\n\n@tess Q: Where should we meet?"
    said = lead.post(url + "/comments", json={"bodyMarkdown": ordinary})
    assert said.status_code == 201
    before = get_ticket(db, ticket["id"])
    assert before["waiting_on_id"] == "tess"

    assert lead.post(url + "/grill", json={"questions": [QUESTION]}).status_code == 201
    if withdrawn:
        assert lead.post(url + "/grill/rounds/1/withdraw").status_code == 200
    context = recipient.get("/api/activity/context", params={"ticket": ticket["id"]})
    assert context.status_code == 200
    comment = said.json()["comment"]
    assert context.json()["items"][0]["question"] == {
        "text": "Where should we meet?",
        "by": comment["author"],
        "at": comment["createdAt"],
    }
    after = get_ticket(db, ticket["id"])
    assert after["version"] == before["version"]
    assert after["waiting_on_id"] == "tess" and after["waiting_asker_id"] == PROJECT_LEAD
    assert history(db, ticket["id"], "waiting_on") == [(PROJECT_LEAD, None, "tess")]
