"""CL-813: one round of questions can be withdrawn. The card's questions of that round are marked with who withdrew them and
when, an answer to them is refused and they are never sent; the other rounds and the ticket's wait stay, unless no open round is
left. Only the agent that asked (still a member of the project), the project lead, an operator or an admin may do it. In memory,
the real app, one app for the module (each test makes its own tickets)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from comment_notices import has_mention, told_by_an_edit, told_on_catching_up
from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
PERSON = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("grill-withdraw")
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
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


PRESS_LEAD = Principal(
    id="press-lead", kind="agent", display_name="press-lead", via="key", agent_role="lead"
)
CATALOG = Principal(
    id="catalog-lead", kind="agent", display_name="catalog-lead", via="key", agent_role="lead"
)
MEMBER = Principal(id="member-a", kind="user", display_name="A", via="session", role="member")


def _press_ticket(client: TestClient, assignee: str | None = None) -> str:
    """A ticket of acme-press made by the owner (so a round asks the owner by default)."""
    as_(client, PERSON)
    extra = {} if assignee is None else {"assigneeId": assignee}
    made = client.post("/api/tickets", json={"project": "acme-press", "title": "Ask", **extra})
    assert made.status_code == 201, made.text
    return str(made.json()["ticket"]["key"])


def _ask(client: TestClient, key: str, who: Principal, questions: list[object]) -> int:
    as_(client, who)
    posted = client.post(f"/api/tickets/{key}/grill", json={"questions": questions})
    assert posted.status_code == 201, posted.text
    return max(q["round"] for q in posted.json()["grill"]["questions"])


def _waiting_on(client: TestClient, key: str) -> str | None:
    as_(client, PERSON)
    waiting = client.get(f"/api/tickets/{key}").json()["ticket"]["waitingOn"]
    return None if waiting is None else str(waiting["id"])


def _told(client: TestClient, key: str, round_no: int) -> tuple[list[str], str]:
    """Who got a delivery of round `round_no`'s withdraw note (sorted, duplicates kept), and its text."""
    as_(client, PERSON)
    notes = [
        c
        for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]
        if f"Round {round_no} withdrawn" in str(c["body"])
    ]
    assert len(notes) == 1
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        told = sorted(
            str(r[0])
            for r in conn.execute(
                "SELECT recipient_id FROM deliveries WHERE comment_id = ?", (notes[0]["id"],)
            )
        )
    return told, str(notes[0]["body"])


def _patch(client: TestClient, key: str, who: Principal, change: dict[str, object]) -> None:
    as_(client, PERSON)
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    as_(client, who)
    done = client.patch(f"/api/tickets/{key}", json={"version": version, **change})
    assert done.status_code == 200, done.text


def _answer(client: TestClient, key: str, position: int, text: str) -> dict[str, object]:
    as_(client, PERSON)
    saved = client.post(f"/api/tickets/{key}/grill/{position}/answer", json={"text": text})
    assert saved.status_code == 200, saved.text
    return dict(saved.json()["grill"])


def _summaries(client: TestClient, key: str) -> list[str]:
    as_(client, PERSON)
    thread = client.get(f"/api/tickets/{key}/comments").json()["comments"]
    return [str(c["body"]) for c in thread if "Answers to the questions" in str(c["body"])]


def test_a_withdrawn_round_loses_its_buttons_refuses_an_answer_and_is_never_sent(
    client: TestClient,
) -> None:
    """The card after a withdraw: marked with who and when, an answer refused, a saved answer never sent; the thread says so."""
    key = _press_ticket(client)
    one = _ask(
        client, key, PRESS_LEAD, [{"question": "Bleed?", "options": ["3 mm", "5 mm"]}, "Paper?"]
    )
    as_(client, PERSON)
    assert (
        client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": "3 mm"}).status_code == 200
    )
    two = _ask(client, key, PRESS_LEAD, ["Which run?"])

    as_(client, PRESS_LEAD)
    gone = client.post(f"/api/tickets/{key}/grill/rounds/{one}/withdraw")
    assert gone.status_code == 200, gone.text
    grill = gone.json()["grill"]
    marked = [q for q in grill["questions"] if q["round"] == one]
    assert all(q["withdrawnBy"] == "press-lead" and q["withdrawnAt"] for q in marked)
    assert all(q["withdrawnAt"] is None for q in grill["questions"] if q["round"] == two)
    assert (grill["total"], grill["answered"], grill["unsent"], grill["withdrawn"]) == (1, 0, 0, 2)
    again = client.post(f"/api/tickets/{key}/grill/rounds/{one}/withdraw")
    assert again.status_code == 409, again.text  # nothing of it is open any more

    as_(client, PERSON)
    refused = client.post(f"/api/tickets/{key}/grill/2/answer", json={"text": "Matte."})
    assert refused.status_code == 409 and "withdrawn" in refused.text
    done = client.post(f"/api/tickets/{key}/grill/3/answer", json={"text": "The second."})
    assert done.status_code == 200, (
        done.text
    )  # the last live question sends the round: without the withdrawn one
    thread = [str(c["body"]) for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]]
    pairs = [t for t in thread if "Answers to the questions" in t]
    assert len(pairs) == 1 and "The second." in pairs[0] and "3 mm" not in pairs[0]
    assert "1 of 1 questions answered" in pairs[0]
    web = [
        str(c["body"])
        for c in client.get(f"/api/tickets/{key}/comments?hideGrill=true").json()["comments"]
    ]
    for seen in (thread, web):  # the CLI's thread and the board's
        assert sum(f"Round {one} withdrawn" in t and "1 saved answer" in t for t in seen) == 1


def test_another_round_and_the_wait_stay_until_no_open_round_is_left(client: TestClient) -> None:
    key = _press_ticket(client)
    one = _ask(client, key, PRESS_LEAD, ["First?"])
    two = _ask(client, key, PRESS_LEAD, ["Second?"])
    as_(
        client, PERSON
    )  # an admin (here also the person asked): withdrawing round 1 is no reply to round 2
    assert client.post(f"/api/tickets/{key}/grill/rounds/{one}/withdraw").status_code == 200
    assert _waiting_on(client, key) == OWNER_ID  # round 2 is still open
    as_(client, PERSON)
    still = client.get(f"/api/tickets/{key}/grill").json()["grill"]["questions"]
    assert [q["withdrawnAt"] is None for q in still] == [False, True]
    as_(client, PRESS_LEAD)
    assert client.post(f"/api/tickets/{key}/grill/rounds/{two}/withdraw").status_code == 200
    assert _waiting_on(client, key) is None  # no open round left: the ticket waits on nobody
    as_(client, PRESS_LEAD)
    assert client.post(f"/api/tickets/{key}/grill/rounds/9/withdraw").status_code == 404

    # a wait somebody else put after the round is not the round's: it stays, even when that
    # somebody (the assignee) asked an earlier round of this ticket itself
    other = _press_ticket(client, assignee="catalog-lead")
    _ask(client, other, CATALOG, ["Earlier?"])
    _answer(client, other, 1, "Done.")  # sent: the wait went to catalog-lead
    mine = _ask(client, other, PRESS_LEAD, ["Lead's?"])
    _patch(client, other, PERSON, {"waitingOnId": None})
    _patch(client, other, CATALOG, {"waitingOnId": "member-b"})
    as_(client, PRESS_LEAD)
    assert client.post(f"/api/tickets/{other}/grill/rounds/{mine}/withdraw").status_code == 200
    assert _waiting_on(client, other) == "member-b"


def test_only_the_asker_the_lead_an_operator_or_an_admin_withdraws(client: TestClient) -> None:
    """The assignee did not ask this round and the member person was not asked to decide: both refused."""
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        # one database for the file: another test may have made it a member of the project
        conn.execute("DELETE FROM agent_projects WHERE agent_id = 'catalog-lead'")
    key = _press_ticket(client, assignee="catalog-lead")
    one = _ask(client, key, PRESS_LEAD, ["Lead's?"])
    for who in (CATALOG, MEMBER):
        as_(client, who)
        refused = client.post(f"/api/tickets/{key}/grill/rounds/{one}/withdraw")
        assert refused.status_code == 403, (who.id, refused.text)
    two = _ask(
        client, key, CATALOG, ["Assignee's own?"]
    )  # the assignee asks: it may take ITS round back
    as_(client, CATALOG)
    assert client.post(f"/api/tickets/{key}/grill/rounds/{two}/withdraw").status_code == 200
    three = _ask(client, key, CATALOG, ["Assignee's later?"])
    as_(client, PERSON)  # an admin person
    assert client.post(f"/api/tickets/{key}/grill/rounds/{one}/withdraw").status_code == 200
    told, text = _told(client, key, one)
    # the asker by a delivery of its own (its exact id, no @mention), the assignee by routing: once each
    assert told == ["catalog-lead", "press-lead"] and "(asked by press-lead)" in text
    assert "@" not in text
    # the assignee is taken off: as a former asker with no standing it is told nothing any more
    _patch(client, key, PERSON, {"assigneeId": None})
    as_(client, PERSON)
    assert client.post(f"/api/tickets/{key}/grill/rounds/{three}/withdraw").status_code == 200
    assert _told(client, key, three)[0] == ["press-lead"]  # the lead, by routing only

    closed = _press_ticket(client)
    three = _ask(client, closed, PRESS_LEAD, ["Late?"])
    as_(client, PERSON)
    version = client.get(f"/api/tickets/{closed}").json()["ticket"]["version"]
    moved = client.post(
        f"/api/tickets/{closed}/move", json={"status": "done", "afterId": None, "version": version}
    )
    assert moved.status_code == 200, moved.text
    as_(client, CATALOG)  # no right: 403 before the closed ticket's 409, like the other grill roads
    assert client.post(f"/api/tickets/{closed}/grill/rounds/{three}/withdraw").status_code == 403


@pytest.mark.parametrize("answered,withdrawn", [(1, 2), (2, 1)], ids=["first-kept", "second-kept"])
def test_a_withdraw_that_leaves_only_answered_questions_sends_them(
    client: TestClient, answered: int, withdrawn: int
) -> None:
    """Nothing is stranded: the saved answer of the round that stays is sent at once, as the last answer would."""
    key = _press_ticket(client)
    _ask(client, key, PRESS_LEAD, ["First?"])
    _ask(client, key, PRESS_LEAD, ["Second?"])
    as_(client, PERSON)
    saved = client.post(f"/api/tickets/{key}/grill/{answered}/answer", json={"text": "Kept."})
    assert saved.status_code == 200 and saved.json()["grill"]["unsent"] == 1  # held: one is open
    as_(client, PRESS_LEAD)
    gone = client.post(f"/api/tickets/{key}/grill/rounds/{withdrawn}/withdraw")
    assert gone.status_code == 200, gone.text
    grill = gone.json()["grill"]
    assert (grill["total"], grill["answered"], grill["unsent"]) == (1, 1, 0)
    as_(client, PERSON)
    thread = [str(c["body"]) for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]]
    pairs = [t for t in thread if "Answers to the questions" in t]
    assert len(pairs) == 1 and "Kept." in pairs[0] and "1 of 1 questions answered" in pairs[0]
    assert (
        _waiting_on(client, key) == "press-lead"
    )  # the asker has the ball, as after a last answer


def test_a_withdraw_never_sends_a_deleted_answer_and_its_send_is_no_reply(
    client: TestClient,
) -> None:
    """A saved answer whose comment was deleted is no answer: never sent. And the send a withdraw makes is no reply of the
    person: a Review ticket stays in Review, and a wait the person put stays."""
    key = _press_ticket(client)
    _ask(client, key, PRESS_LEAD, ["First?"])
    _ask(client, key, PRESS_LEAD, ["Second?"])
    gone = _answer(client, key, 1, "Gone.")["questions"]
    assert isinstance(gone, list)
    as_(client, PERSON)
    deleted = client.delete(f"/api/comments/{gone[0]['answerCommentId']}")
    assert deleted.status_code == 204, deleted.text
    as_(client, PRESS_LEAD)
    left = client.post(f"/api/tickets/{key}/grill/rounds/2/withdraw")
    assert left.status_code == 200, left.text
    grill = left.json()["grill"]
    assert (grill["total"], grill["answered"], grill["unsent"]) == (1, 0, 0)
    assert _summaries(client, key) == []  # the deleted answer is not republished
    again = _answer(client, key, 1, "Again.")  # answered anew: a new comment, sent as the last one
    assert again["unsent"] == 0
    assert len(_summaries(client, key)) == 1 and "Gone." not in _summaries(client, key)[0]

    review = _press_ticket(client)
    _ask(client, review, PRESS_LEAD, ["First?"])
    _ask(client, review, PRESS_LEAD, ["Second?"])
    _answer(client, review, 1, "Kept.")
    as_(client, PERSON)
    version = client.get(f"/api/tickets/{review}").json()["ticket"]["version"]
    moved = client.post(
        f"/api/tickets/{review}/move",
        json={"status": "review", "afterId": None, "version": version},
    )
    assert moved.status_code == 200, moved.text
    _patch(client, review, PERSON, {"waitingOnId": None})
    _patch(client, review, PERSON, {"waitingOnId": OWNER_ID})  # the person's own wait, no round's
    as_(client, PRESS_LEAD)
    sent = client.post(f"/api/tickets/{review}/grill/rounds/2/withdraw")
    assert sent.status_code == 200 and sent.json()["grill"]["unsent"] == 0, sent.text
    as_(client, PERSON)
    ticket = client.get(f"/api/tickets/{review}").json()["ticket"]
    assert ticket["status"] == "review" and ticket["waitingOn"]["id"] == OWNER_ID


def test_a_withdraw_send_moves_a_wait_only_for_one_who_may_take_it_back(client: TestClient) -> None:
    """A member agent that lost the assignment withdraws its round: the answers left are sent, but the wait another asker put
    on the person stays, because `may_withdraw` refuses that member for it."""
    news = Principal(
        id="news-lead", kind="agent", display_name="news-lead", via="key", agent_role="lead"
    )
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            "INSERT OR IGNORE INTO agent_projects (agent_id, project_id, added_by, added_at)"
            " SELECT 'news-lead', id, ?, '2026-01-01T00:00:00.000Z' FROM projects"
            " WHERE slug = 'acme-press'",
            (OWNER_ID,),
        )
    key = _press_ticket(client, assignee="news-lead")
    _ask(client, key, PRESS_LEAD, ["The lead's?"])  # the ticket now waits on the owner
    mine = _ask(client, key, news, ["The member's?"])
    _patch(client, key, PERSON, {"assigneeId": None})  # still a member, no longer the assignee
    as_(client, MEMBER)
    answered = client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": "Member's view."})
    assert answered.status_code == 200 and answered.json()["grill"]["unsent"] == 1
    as_(client, news)
    sent = client.post(f"/api/tickets/{key}/grill/rounds/{mine}/withdraw")
    assert sent.status_code == 200 and sent.json()["grill"]["unsent"] == 0, sent.text
    assert len(_summaries(client, key)) == 1
    assert _waiting_on(client, key) == OWNER_ID


# who may ask: the assignee, the project lead (`press-lead`) or an operator (`loop-lead`)
NEWS = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)


def _summary_told(
    client: TestClient, key: str, nth: int = 0, of: int = 1
) -> tuple[list[tuple[str, str]], str]:
    """(recipient, reason) of every delivery of the ticket's `nth` summary (of `of` of them), sorted,
    duplicates kept, and its text."""
    as_(client, PERSON)
    found = [
        c
        for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]
        if "Answers to the questions" in str(c["body"])
    ]
    assert len(found) == of
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        told = sorted(
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT recipient_id, reason FROM deliveries WHERE comment_id = ?",
                (found[nth]["id"],),
            )
        )
    return told, str(found[nth]["body"])


def test_a_summary_with_several_askers_tells_each_of_them_once_and_the_wait_goes_to_the_oldest(
    client: TestClient,
) -> None:
    """CL-886: routing wakes the assignee only (reason `comment`, as always); every other asker
    whose round is in the summary is told once by its own id, also with reason `comment`. The wait
    after the send is the oldest round's asker (documented)."""
    # one of the askers is the assignee, and the press lead asks two rounds (woken once)
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["One?"])
    _ask(client, key, CATALOG, ["Two?"])
    _ask(client, key, PRESS_LEAD, ["Three?"])
    for position in (1, 2, 3):
        _answer(client, key, position, "Yes.")
    told, text = _summary_told(client, key)
    assert told == [("catalog-lead", "comment"), ("press-lead", "comment")] and "@" not in text
    assert _waiting_on(client, key) == "press-lead"
    # two askers who are not the assignee
    other = _press_ticket(client, assignee="catalog-lead")
    _ask(client, other, NEWS, ["News?"])
    _ask(client, other, PRESS_LEAD, ["Press?"])
    _answer(client, other, 1, "A.")
    _answer(client, other, 2, "B.")
    told, _ = _summary_told(client, other)
    assert told == [
        ("catalog-lead", "comment"),
        ("loop-lead", "comment"),
        ("press-lead", "comment"),
    ]
    assert _waiting_on(client, other) == "loop-lead"


def _standing(client: TestClient, key: str, handle: str) -> tuple[bool, str]:
    """What the write boundary's JUDGE says about an agent with no other standing on the ticket,
    for a comment (the judge reads the stored text of the ticket's comments, not deliveries)."""
    from crewhub_loops.auth import write_boundary
    from crewhub_loops.domain.tickets import get_ticket

    db = client.app.state.chl.db  # type: ignore[attr-defined]
    ticket = get_ticket(db, key)
    who = Principal(id=handle, kind="agent", display_name=handle, via="key", agent_role="lead")
    got = write_boundary.judge(db, who, str(ticket["project_id"]), ticket, comment_only=True)
    return got.allowed, got.leg


# a handle INSIDE code (inert in the original), one OUTSIDE it (a mention of THIS comment)
RICH = "`@outsider-a` thanks, @outsider-b may look"


def _rich_answer(client: TestClient, key: str, position: int, markdown: str = RICH) -> None:
    as_(client, PERSON)
    saved = client.post(
        f"/api/tickets/{key}/grill/{position}/answer", json={"bodyMarkdown": markdown}
    )
    assert saved.status_code == 200, saved.text


def _summary_id(client: TestClient, key: str) -> str:
    as_(client, PERSON)
    (found,) = [
        c
        for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]
        if "Answers to the questions" in str(c["body"])
    ]
    return str(found["id"])


def test_a_summary_does_not_notify_a_person_named_inside_code(client: TestClient) -> None:
    key = _press_ticket(client)
    _ask(client, key, PRESS_LEAD, ["Which example?"])
    _rich_answer(client, key, 1, "Use `@member-a` as the example.")
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    assert not has_mention(db, _summary_id(client, key), MEMBER.id)


def test_a_quote_keeps_its_text_but_only_the_reply_addresses_people(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.auth import write_boundary

    key = _press_ticket(client, assignee="catalog-lead")
    markdown = (
        "> Earlier @press-lead @member-a @outsider-a\n\n"
        "Please check @loop-lead @member-b @outsider-b and `prefix`@outsider-c`-code`"
    )
    said = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": markdown})
    assert said.status_code == 201
    comment = said.json()["comment"]
    assert comment["bodyMarkdown"] == markdown
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    routes = db.query(
        "SELECT recipient_id, reason FROM deliveries WHERE comment_id = ? ORDER BY recipient_id",
        (comment["id"],),
    )
    assert [tuple(row) for row in routes] == [("catalog-lead", "comment"), ("loop-lead", "mention")]
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    assert _standing(client, key, "outsider-b") == (True, "mention")
    assert _standing(client, key, "outsider-c") == (True, "mention")
    assert not has_mention(db, comment["id"], MEMBER.id)
    assert has_mention(db, comment["id"], "member-b")
    # When the doc is too big, the judge must not revive the quote from plain text.
    monkeypatch.setattr(write_boundary, "MENTION_JSON_MAX", 1)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    # The search text joins the handle to both code spans. The document separates them.
    assert _standing(client, key, "outsider-c") == (True, "mention")
    # The plain search text joins the code to the handle. An older quote
    # must not take the only slot away from this newly authored mention.
    _comment(client, key, bodyMarkdown="> @reader")
    newest = _comment(client, key, bodyMarkdown="`deploy`@reader")
    size = db.query_one("SELECT length(body_json) FROM comments WHERE id=?", (newest["id"],))[0]
    monkeypatch.setattr(write_boundary, "MENTION_LARGE_JSON_TOTAL", size)
    assert _standing(client, key, "reader") == (True, "mention")
    # Keep the existing parser's word boundary before trailing punctuation.
    last = _comment(client, key, bodyMarkdown="@reader-")
    size = db.query_one("SELECT length(body_json) FROM comments WHERE id=?", (last["id"],))[0]
    monkeypatch.setattr(write_boundary, "MENTION_LARGE_JSON_TOTAL", size)
    assert _standing(client, key, "reader") == (True, "mention")
    monkeypatch.setattr(write_boundary, "MENTION_LARGE_JSON_TOTAL", 0)
    assert _standing(client, key, "outsider-c") == (False, "no_standing")


def _comment(client: TestClient, key: str, **body: object) -> dict[str, Any]:
    said = client.post(f"/api/tickets/{key}/comments", json=body)
    assert said.status_code == 201, said.text
    return dict(said.json()["comment"])


def _mention_routes(client: TestClient, comment_id: str) -> list[str]:
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    rows = db.query(
        "SELECT recipient_id FROM deliveries WHERE comment_id = ? AND reason = 'mention'",
        (comment_id,),
    )
    return [str(row[0]) for row in rows]


@pytest.mark.parametrize("quote", ["> earlier words", "> > earlier words\n> words"])
def test_a_line_right_after_a_quote_reaches_its_reader(client: TestClient, quote: str) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:  # only somebody of the project lets an agent in by naming it
        conn.execute(
            "INSERT OR IGNORE INTO agent_projects SELECT 'catalog-lead', project_id, ?, created_at"
            " FROM tickets WHERE key = ?",
            (PERSON.id, key),
        )
    as_(client, CATALOG)
    ask = "@loop-lead @member-a @outsider-a QUESTION: can you check this today?"
    comment = _comment(client, key, bodyMarkdown=f"{quote}\n{ask}")
    assert "loop-lead" in _mention_routes(client, comment["id"])
    assert has_mention(db, comment["id"], MEMBER.id)
    assert _standing(client, key, "outsider-a") == (True, "mention")
    assert _waiting_on(client, key) == MEMBER.id


@pytest.mark.parametrize(
    "markdown",
    [
        "> earlier words\n> {ask}",
        "> > earlier words\n> {ask}",
        "> earlier words\n```\n{ask}\n```",
    ],
    ids=["own marker", "nested quote", "code block after a quote"],
)
def test_a_quoted_line_and_code_after_a_quote_stay_inert(client: TestClient, markdown: str) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    as_(client, CATALOG)
    ask = "@loop-lead @member-a @outsider-a QUESTION: can you check this today?"
    comment = _comment(client, key, bodyMarkdown=markdown.format(ask=ask))
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    assert _mention_routes(client, comment["id"]) == []
    assert not has_mention(db, comment["id"], MEMBER.id)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    assert _waiting_on(client, key) is None


def test_saving_or_sending_back_a_printed_quote_tells_nobody(client: TestClient) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    as_(client, CATALOG)
    ask = "@loop-lead @member-a @outsider-a QUESTION: today?"
    markdown = f"> words\\\n> {ask}\n>\n> - item\n>   {ask}\n>\n> ```\n> {ask}\n> ```\n\nSeen."
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    comment = _comment(client, key, bodyMarkdown=markdown)
    for sent in ({"bodyMarkdown": comment["bodyMarkdown"]}, {"body": comment["body"]}):
        saved = client.patch(f"/api/comments/{comment['id']}", json=sent)
        assert saved.status_code == 200, saved.text
        assert saved.json()["comment"]["editedAt"] is None
    # an editor's text may hold a line end of its own; its printed form is sent back as well
    lines = {"type": "text", "text": f"words\n{ask}", "marks": [{"type": "code"}]}
    typed = {"type": "text", "text": f"words\r{ask}"}
    quote = {
        "type": "blockquote",
        "content": [{"type": "paragraph", "content": [part]} for part in (lines, typed)],
    }
    doc = {"type": "doc", "content": [quote]}
    odd = _comment(client, key, body={"v": 1, "profile": "ticket", "doc": doc})
    again = _comment(client, key, bodyMarkdown=odd["bodyMarkdown"])
    for one in (comment, odd, again):
        assert _mention_routes(client, one["id"]) == []
        assert not has_mention(db, one["id"], MEMBER.id)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    assert _waiting_on(client, key) is None


def test_a_mention_in_a_large_comment_gives_standing_and_a_quoted_one_does_not(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.auth import write_boundary

    key = _press_ticket(client)
    href = "https://example.com/" + "a" * 2000
    links = [
        {"type": "text", "text": f"l{i} ", "marks": [{"type": "link", "attrs": {"href": href}}]}
        for i in range(32)
    ]

    def said(handle: str) -> dict[str, object]:
        return {
            "type": "paragraph",
            "content": [{"type": "text", "text": f"ask @{handle} "}, *links],
        }

    doc = {
        "type": "doc",
        "content": [
            {"type": "blockquote", "content": [said("outsider-a")]},
            said("outsider-b and @helper"),
        ],
    }
    comment = _comment(client, key, body={"v": 1, "profile": "ticket", "doc": doc})
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    size = db.query_one("SELECT length(body_json) FROM comments WHERE id = ?", (comment["id"],))[0]
    assert size > write_boundary.MENTION_JSON_MAX
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    assert _standing(client, key, "outsider-b") == (True, "mention")
    monkeypatch.setattr(write_boundary, "MENTION_LARGE_JSON_TOTAL", size - 1)
    assert _standing(client, key, "outsider-b") == (False, "no_standing")

    # Leave exactly enough room for the original document. Count even short
    # replies as large so a charge for any longer name would crowd it out.
    monkeypatch.setattr(write_boundary, "MENTION_JSON_MAX", 1)
    monkeypatch.setattr(write_boundary, "MENTION_LARGE_JSON_TOTAL", size)
    for suffix in ("-team", "-ops", "2"):
        _comment(client, key, bodyMarkdown=f"ask @helper{suffix} and @peer{suffix}")
    assert _standing(client, key, "peer") == (False, "no_standing")
    assert _standing(client, key, "helper") == (True, "mention")

    # The preview finds only the longer name. The complete document also
    # mentions the reader and is newer than the exact name in the quote.
    _comment(client, key, bodyMarkdown="> @reader")
    newest = _comment(client, key, bodyMarkdown="@reader-team please ask @reader")
    length = db.query_one("SELECT length(body_json) FROM comments WHERE id=?", (newest["id"],))[0]
    monkeypatch.setattr(write_boundary, "MENTION_TEXT_MAX", len("@reader-team"))
    monkeypatch.setattr(write_boundary, "MENTION_LARGE_JSON_TOTAL", length)
    assert _standing(client, key, "reader") == (True, "mention")


def test_an_ordinary_author_cannot_suppress_mentions_with_copy_metadata(client: TestClient) -> None:
    from crewhub_loops.richtext.markdown_in import markdown_to_doc

    key = _press_ticket(client, assignee="catalog-lead")
    body = {
        "v": 1,
        "profile": "ticket",
        "doc": markdown_to_doc("Please review @member-a and @outsider-a"),
        "copiedHandles": ["member-a", "outsider-a"],
    }
    said = client.post(f"/api/tickets/{key}/comments", json={"body": body})
    assert said.status_code == 201
    comment = said.json()["comment"]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    assert has_mention(db, comment["id"], MEMBER.id)
    assert _standing(client, key, "outsider-a") == (True, "mention")


@pytest.mark.parametrize("multiple", [False, True])
def test_choosing_an_existing_label_does_not_repeat_its_mention(
    client: TestClient, multiple: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.auth import write_boundary

    key = _press_ticket(client)
    label = "Example `@member-a` and @outsider-a"
    question = {"question": "Which?", "options": [label, "Other"], "multiple": multiple}
    _ask(client, key, PRESS_LEAD, [question, "Later?"])
    as_(client, PERSON)
    answer = {"chosen": [label], "bodyMarkdown": "Ask @member-b"} if multiple else {"text": label}
    saved = client.post(f"/api/tickets/{key}/grill/1/answer", json=answer)
    assert saved.status_code == 200, saved.text
    reply = saved.json()["grill"]["questions"][0]["answerCommentId"]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    question_row = saved.json()["grill"]["questions"][0]
    assert question_row["answer"] == (label + "\nAsk @member-b" if multiple else label)
    assert set(question_row["answerBody"]) == {"v", "profile", "doc"}
    assert db.query("SELECT id FROM deliveries WHERE comment_id = ?", (reply,)) == []
    if multiple:
        assert has_mention(db, reply, "member-b")
    assert not has_mention(db, reply, MEMBER.id)
    # Only the original question grants standing. Narrow the window to the held reply.
    assert _standing(client, key, "outsider-a") == (True, "mention")
    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_WINDOW", 1)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")


def test_an_unchanged_edit_keeps_a_copied_label_inert_but_a_typed_answer_can_replace_it(
    client: TestClient,
) -> None:
    key = _press_ticket(client)
    label = "Include @member-a"
    _ask(client, key, PRESS_LEAD, [{"question": "Who?", "options": [label, "Other"]}, "Later?"])
    as_(client, PERSON)
    saved = client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": label})
    assert saved.status_code == 200
    question = saved.json()["grill"]["questions"][0]
    reply = question["answerCommentId"]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    assert not has_mention(db, reply, MEMBER.id)

    unchanged = client.patch(f"/api/comments/{reply}", json={"body": question["answerBody"]})
    assert unchanged.status_code == 200
    assert unchanged.json()["comment"]["editedAt"] is None
    assert not has_mention(db, reply, MEMBER.id)

    _rich_answer(client, key, 1, label)
    assert has_mention(db, reply, MEMBER.id)


def test_editing_a_copied_label_preserves_it_and_only_addresses_new_mentions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.auth import write_boundary

    key = _press_ticket(client)
    label = "Include @member-a and @outsider-a"
    _ask(client, key, PRESS_LEAD, [{"question": "Who?", "options": [label, "Other"]}, "Later?"])
    as_(client, PERSON)
    saved = client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": label})
    assert saved.status_code == 200
    reply = saved.json()["grill"]["questions"][0]["answerCommentId"]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    # Judge the held reply alone, without the original question.
    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_WINDOW", 1)

    def edit(markdown: str) -> None:
        updated = client.patch(f"/api/comments/{reply}", json={"bodyMarkdown": markdown})
        assert updated.status_code == 200
        assert set(updated.json()["comment"]["body"]) == {"v", "profile", "doc"}

    formatted = "**Include** @member-a and @outsider-a"
    edit(formatted)
    assert not has_mention(db, reply, MEMBER.id)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")

    extended = (
        formatted + "\n\nAsk @member-b and @outsider-b. Example: `@member-a`\n\n> @outsider-a"
    )
    edit(extended)
    assert not has_mention(db, reply, MEMBER.id)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    assert has_mention(db, reply, "member-b")
    assert _standing(client, key, "outsider-b") == (True, "mention")

    edit(extended + "\n\nPlease check @member-a and @outsider-a")
    assert has_mention(db, reply, MEMBER.id)
    assert _standing(client, key, "outsider-a") == (True, "mention")

    # Removing that sentence leaves just the copied label, code and quote.
    edit(extended)
    assert not has_mention(db, reply, MEMBER.id)
    assert _standing(client, key, "outsider-a") == (False, "no_standing")


def test_a_person_named_when_a_held_answer_is_changed_is_told_once(client: TestClient) -> None:
    key = _press_ticket(client)
    _ask(client, key, PRESS_LEAD, ["Which colour?", "Later?"])
    for text in ("Yes", "Yes, @member-a decides", "Yes, @member-a decides today"):
        _answer(client, key, 1, text)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    ticket = db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    assert told_by_an_edit(db, ticket, MEMBER.id) == [True, False]
    assert told_by_an_edit(db, ticket, "member-b") == [False, False]
    assert told_on_catching_up(db, ticket, MEMBER.id) == ["comment.updated"]
    _answer(client, key, 1, "Yes")
    assert told_on_catching_up(db, ticket, MEMBER.id) == []  # the name is gone again
    for text in ("Yes, @member-a", "Yes", "Yes, @member-a"):  # named anew: the last edit tells
        _answer(client, key, 1, text)
    assert told_by_an_edit(db, ticket, MEMBER.id) == [False] * 5 + [True]
    assert told_on_catching_up(db, ticket, MEMBER.id) == ["comment.updated"]
    _answer(client, key, 2, "No")
    assert not has_mention(db, _summary_id(client, key), MEMBER.id)

    # An edit that names somebody else tells only them.
    key = _press_ticket(client)
    _ask(client, key, PRESS_LEAD, ["Who goes?", "Later?"])
    for text in ("@member-a goes", "@member-a and @member-b go"):
        _answer(client, key, 1, text)
    ticket = db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    assert told_on_catching_up(db, ticket, MEMBER.id) == ["comment.created"]
    assert told_on_catching_up(db, ticket, "member-b") == ["comment.updated"]


def test_an_ordinary_edit_or_a_copied_label_tells_nobody(client: TestClient) -> None:
    key = _press_ticket(client)
    _ask(
        client,
        key,
        PRESS_LEAD,
        [{"question": "Who?", "options": ["Ask @member-a", "Other"]}, "Later?"],
    )
    for text in ("Nobody", "Ask @member-a"):
        _answer(client, key, 1, text)
    made = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "Hello"})
    comment = made.json()["comment"]["id"]
    edited = client.patch(f"/api/comments/{comment}", json={"bodyMarkdown": "Hello @member-a"})
    assert edited.status_code == 200
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    ticket = db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    assert told_by_an_edit(db, ticket, MEMBER.id) == [False, False]
    sql = "SELECT payload FROM events WHERE type = 'comment.updated' AND ticket_id = ?"
    stored = db.query(sql, (ticket,))
    assert len(stored) == 2 and not [r for r in stored if "newMentions" in r["payload"]]


def test_a_mixed_answer_can_address_the_same_person_as_its_label(client: TestClient) -> None:
    key = _press_ticket(client)
    label = "Include @member-a and notify @member-a"
    _ask(
        client,
        key,
        PRESS_LEAD,
        [{"question": "Who?", "options": [label, "Other"], "multiple": True}],
    )
    as_(client, PERSON)
    response = client.post(
        f"/api/tickets/{key}/grill/1/answer",
        json={"chosen": [label], "bodyMarkdown": "Please check @member-a"},
    )
    assert response.status_code == 200
    reply = response.json()["grill"]["questions"][0]["answerCommentId"]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    assert has_mention(db, reply, MEMBER.id)
    assert not has_mention(db, _summary_id(client, key), MEMBER.id)

    # Both occurrences in the label were copied even when the answer named them too.
    edited = client.patch(f"/api/comments/{reply}", json={"bodyMarkdown": label})
    assert edited.status_code == 200
    assert not has_mention(db, reply, MEMBER.id)


def test_a_summary_never_gives_standing_to_a_handle_in_a_copied_answer(client: TestClient) -> None:
    """The summary copies the person's words as plain text, so a handle the person set in CODE is
    live in the stored summary. The write boundary's JUDGE reads stored text, so the summary itself
    is never evidence (`grill_summaries`), on the reply path and on the path a withdraw sends. The
    handle OUTSIDE code is a mention in the person's own original comment: its agent has standing
    from THAT comment, as before. The assignee's delivery is the same recipient and reason."""
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["Who?"])
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    _rich_answer(client, key, 1)
    told, text = _summary_told(client, key)
    assert "@outsider-a" in text  # the copied words are in the summary
    assert told == [("catalog-lead", "comment"), ("press-lead", "comment")]  # no mention delivery
    assert _standing(client, key, "outsider-a") == (False, "no_standing")
    assert _standing(client, key, "outsider-b") == (True, "mention")  # its own original comment
    other = _press_ticket(client, assignee="catalog-lead")
    _ask(client, other, PRESS_LEAD, ["Who?"])
    gone = _ask(client, other, NEWS, ["Later?"])
    _rich_answer(client, other, 1)
    as_(client, PERSON)
    assert client.post(f"/api/tickets/{other}/grill/rounds/{gone}/withdraw").status_code == 200
    told, _ = _summary_told(client, other)
    assert told == [("catalog-lead", "comment"), ("press-lead", "comment")]
    assert _standing(client, other, "outsider-a") == (False, "no_standing")
    assert _standing(client, other, "outsider-b") == (True, "mention")


def test_a_summary_too_long_for_the_judges_json_reading_gives_no_standing_either(
    client: TestClient,
) -> None:
    """A summary remains inert even if the judge cannot read its full document."""
    key = _press_ticket(client, assignee="catalog-lead")
    as_(client, PRESS_LEAD)
    posted = client.post(
        f"/api/tickets/{key}/grill", json={"questions": [f"Q{n} " + "q" * 1990 for n in range(9)]}
    )
    assert posted.status_code == 201, posted.text
    for n in range(1, 10):
        _rich_answer(client, key, n, ("`@outsider-a` " if n == 1 else "") + "a" * 4980)
    told, text = _summary_told(client, key)
    assert len(text) > 60_000
    assert _standing(client, key, "outsider-a") == (False, "no_standing")


def test_a_summary_edited_as_plain_markdown_still_gives_no_standing(client: TestClient) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["Who?"])
    _answer(client, key, 1, "Fine.")
    summary = _summary_id(client, key)
    as_(client, PERSON)  # the summary is the person's own comment: they may edit it
    edited = client.patch(
        f"/api/comments/{summary}",
        json={"bodyMarkdown": "Answers to the questions: @outsider-e please look"},
    )
    assert edited.status_code == 200, edited.text
    assert _standing(client, key, "outsider-e") == (False, "no_standing")


def test_a_handle_in_a_question_is_a_mention_of_the_questions_own_comment_only(
    client: TestClient,
) -> None:
    """The question comment is the agent's own normal comment: a mention there is real and stays.
    The summary that copies the question adds nothing to it and takes nothing from it."""
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["Should @outsider-q join?"])
    assert _standing(client, key, "outsider-q") == (True, "mention")
    _answer(client, key, 1, "Yes.")
    _summary_id(client, key)
    assert _standing(client, key, "outsider-q") == (True, "mention")  # from the question comment


def test_a_normal_comment_with_a_mention_on_the_same_ticket_still_gives_standing(
    client: TestClient,
) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["Who?"])
    _answer(client, key, 1, "Fine.")  # the ticket has a summary now
    as_(client, PERSON)
    said = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "@outsider-n look"})
    assert said.status_code == 201, said.text
    assert _standing(client, key, "outsider-n") == (True, "mention")
    assert _standing(client, key, "outsider-z") == (False, "no_standing")


def test_a_withdrawn_round_and_an_earlier_sent_round_are_not_told_by_a_later_summary(
    client: TestClient,
) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["Early?"])
    _answer(client, key, 1, "Done.")  # summary 1: press-lead's round is sent
    gone = _ask(client, key, NEWS, ["Gone?"])  # a non-assignee round, withdrawn below
    _ask(client, key, CATALOG, ["Mine?"])
    as_(client, PERSON)
    assert client.post(f"/api/tickets/{key}/grill/rounds/{gone}/withdraw").status_code == 200
    _answer(client, key, 3, "Fine.")  # summary 2: only the assignee's round is in it
    assert _summary_told(client, key, nth=1, of=2)[0] == [("catalog-lead", "comment")]
    assert _summary_told(client, key, nth=0, of=2)[0] == [
        ("catalog-lead", "comment"),
        ("press-lead", "comment"),
    ]


def test_the_summary_a_withdraw_sends_tells_its_askers_too(client: TestClient) -> None:
    key = _press_ticket(client, assignee="catalog-lead")
    _ask(client, key, PRESS_LEAD, ["One?"])
    _ask(client, key, NEWS, ["Two?"])
    gone = _ask(client, key, CATALOG, ["Three?"])  # the assignee's own round is withdrawn
    _answer(client, key, 1, "A.")
    _answer(client, key, 2, "B.")
    as_(client, PERSON)
    assert client.post(f"/api/tickets/{key}/grill/rounds/{gone}/withdraw").status_code == 200
    told, _ = _summary_told(client, key)
    assert told == [
        ("catalog-lead", "comment"),
        ("loop-lead", "comment"),
        ("press-lead", "comment"),
    ]  # catalog by routing, once


def _say(client: TestClient, key: str, markdown: str) -> None:
    as_(client, PERSON)
    said = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": markdown})
    assert said.status_code == 201, said.text


def test_a_summary_still_counts_in_the_judges_window_so_an_older_mention_does_not_slide_in(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window (the newest comments) runs over ALL comments, a summary included, exactly as on
    develop: only its evidence drops. A real mention just outside the window stays outside; a
    filter that ran BEFORE the window's limit would slide it in and grant standing."""
    from crewhub_loops.auth import write_boundary

    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_WINDOW", 3)
    key = _press_ticket(client, assignee="catalog-lead")
    _say(client, key, "@outsider-w a real mention, the oldest comment")
    _ask(client, key, PRESS_LEAD, ["Who?"])  # the question comment, the answer, the summary:
    _answer(client, key, 1, "Fine.")  # the newest three are all NOT the mention
    assert _standing(client, key, "outsider-w") == (False, "no_standing")
    _say(client, key, "a plain one")  # (one more comment: it stays outside as well)
    assert _standing(client, key, "outsider-w") == (False, "no_standing")


def test_a_summary_still_counts_toward_the_judges_match_cap_so_an_older_match_is_not_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap of matches also runs over ALL comments: the summary and the answer (both hold the
    handle as text) are the first two matches, so the older real mention is over the cap and is
    not read, as on develop."""
    from crewhub_loops.auth import write_boundary

    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_MAX", 2)
    key = _press_ticket(client, assignee="catalog-lead")
    _say(client, key, "@outsider-x a real mention, the oldest comment")
    _ask(client, key, PRESS_LEAD, ["Who?"])
    _rich_answer(client, key, 1, "`@outsider-x` in code")  # the summary copies it as live text
    assert _standing(client, key, "outsider-x") == (False, "no_standing")
