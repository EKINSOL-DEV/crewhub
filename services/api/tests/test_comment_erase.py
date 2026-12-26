"""CL-967: an admin erases the kept text of a comment for good. A made-up word stands in every place that keeps one, through the real routes; afterwards
every column of every table is searched. In memory."""

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import crewhub
import pytest
from fastapi.testclient import TestClient

from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.contracts.richtext import RichBody
from crewhub_loops.domain import comment_erase, erase_traces, grill
from crewhub_loops.domain.tx import Tx
from owner_id import OWNER_ID
from shared_app import shared_app

BOSS = Principal(OWNER_ID, "user", "N", "session", role="admin")
MEMBER = Principal("mem", "user", "M", "session", role="member")
LEAD = Principal("loop-lead", "agent", "L", "key")
WITH_A_KEY = Principal(OWNER_ID, "user", "N", "key", role="admin")
REPORTS = "/api/projects/crewhub-loops/reports"
PAGE_ONLY = "Only an admin of crewhub, signed in on the page, can erase this."
CHANGED = "Nothing was erased: somebody changed this comment in between. Look at it again first."


def body(text: str) -> dict[str, Any]:
    content = [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": content}}


class Page:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.state = client.app.state.chl  # type: ignore[attr-defined]
        self.db = self.state.db
        self.be(BOSS)
        client.get("/api/activity")  # the first request builds the routes

    def be(self, who: Principal) -> None:
        self.client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]

    def made(self, path: str, data: Any, method: str = "POST") -> Any:
        answer = self.client.request(method, path, json=data)
        assert answer.status_code < 300, answer.text
        return next(v for v in answer.json().values() if isinstance(v, dict))

    def ticket(self) -> str:
        return str(self.made("/api/tickets", {"project": "crewhub-loops", "title": "t"})["key"])

    def comment(self, ticket: str, *texts: str) -> str:
        first, *later = texts
        comment = str(self.made(f"/api/tickets/{ticket}/comments", {"body": body(first)})["id"])
        for text in later:
            self.made(f"/api/comments/{comment}", {"body": body(text)}, "PATCH")
        return comment

    def card(self, ticket: str, *questions: Any) -> None:
        grill.post_questions(
            self.db, self.state.bus, ticket, actor_id="loop-lead", questions=list(questions), addressee=OWNER_ID,
        )  # fmt: skip

    def shown(self, ticket: str, comment: str) -> dict[str, Any]:
        rows = self.client.get(f"/api/tickets/{ticket}/comments").json()["comments"]
        return next(c for c in rows if c["id"] == comment)

    def questions(self, ticket: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.client.get(f"/api/tickets/{ticket}/grill").json()[
            "grill"
        ]["questions"]
        return found

    def erase(self, path: str, seen: str | None = None, **more: str) -> tuple[int, str]:
        answer = self.client.post(f"{path}/erase", json={"editedAt": seen, **more})
        return answer.status_code, "" if answer.status_code == 204 else answer.json()["error"][
            "message"
        ]

    def holds(self, word: str) -> set[str]:
        """Every column of every table that has the word."""
        found = set()
        for table in self.db.query("SELECT name FROM sqlite_master WHERE type = 'table'"):
            for row in self.db.query(f'SELECT * FROM "{table["name"]}"'):
                found |= {f"{table['name']}.{c}" for c in row.keys() if word in str(row[c])}  # noqa: SIM118
        return found


@pytest.fixture
def page(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Page]:
    for app in shared_app(real_door, monkeypatch):
        yield Page(TestClient(app, base_url="http://localhost"))


def test_a_deleted_comment_leaves_no_word_and_says_who_erased_it(page: Page) -> None:
    ticket = page.ticket()
    comment = page.comment(ticket, "quincewort", "medlarwort", "sloewort")
    other = page.comment(ticket, "damsonwort", "damsonwort again")
    page.client.delete(f"/api/comments/{comment}")
    seen = page.shown(ticket, comment)
    assert seen["canErase"] == "text" and page.holds("quincewort") == {"ticket_history.old"}
    assert page.erase(f"/api/comments/{comment}", seen["editedAt"], what="text") == (204, "")
    for word in ("quincewort", "medlarwort", "sloewort"):
        assert page.holds(word) == set(), word
    assert page.holds("damsonwort") == {
        "comments.body_json", "comments.body_text", "ticket_history.old", "ticket_history.new",
    }  # fmt: skip
    now = page.shown(ticket, comment)
    assert now["erased"]["by"] == page.shown(ticket, other)["author"]["displayName"]
    assert (now["body"], now["canErase"], now["deletedAt"]) == (None, None, seen["deletedAt"])
    lines = page.client.get(f"/api/tickets/{ticket}/history").json()["history"]
    assert (lines[0]["field"], lines[0]["new"]) == (
        "comment.erased",
        {"commentId": comment, "what": "text"},
    )
    assert [x["field"] for x in lines].count("comment.edited") == 3  # the lines stay
    assert page.erase(f"/api/comments/{comment}", seen["editedAt"], what="text") == (409, CHANGED)


def test_the_older_texts_go_and_what_it_says_now_stays(page: Page) -> None:
    ticket = page.ticket()
    comment, plain = page.comment(ticket, "quincewort", "medlarwort"), page.comment(ticket, "x")
    seen = page.shown(ticket, comment)
    assert (seen["canErase"], page.shown(ticket, plain)["canErase"]) == ("older", None)
    assert page.erase(f"/api/comments/{comment}", seen["editedAt"], what="older") == (204, "")
    assert page.holds("quincewort") == set()
    assert page.holds("medlarwort") == {"comments.body_json", "comments.body_text"}
    after = page.shown(ticket, comment)
    assert (after["bodyMarkdown"], after["canErase"], after["erased"]) == ("medlarwort", None, None)


def test_a_deleted_comment_of_a_report(page: Page) -> None:
    page.made(REPORTS, {"title": "r", "summary": "s"})
    comments = f"{REPORTS}/1/comments"
    comment = page.made(comments, {"body": body("quincewort")})["id"]
    not_yet = "This comment was not deleted. Delete it first, then you can erase its text."
    assert page.erase(f"{comments}/{comment}") == (409, not_yet)
    assert page.client.get(comments).json()["comments"][0]["canErase"] is False
    page.client.delete(f"{comments}/{comment}")
    assert page.client.get(comments).json()["comments"][0]["canErase"] is True
    assert page.erase(f"{comments}/{comment}", "2020-01-01T00:00:00.000Z") == (409, CHANGED)
    assert page.erase(f"{comments}/{comment}") == (204, "")
    [shown] = page.client.get(comments).json()["comments"]
    assert page.holds("quincewort") == set() and shown["erased"]["at"] and not shown["canErase"]
    assert page.erase(f"{comments}/{comment}") == (409, CHANGED)


def test_a_question_goes_with_its_answer_and_the_others_keep_every_word(page: Page) -> None:
    made = page.made("/api/tickets", {"project": "crewhub-loops", "title": "t"})
    ticket = made["key"]
    page.comment(ticket, "present")
    ask = {"question": "quincewort?", "options": ["medlarwort", "sloewort"], "recommended": "medlarwort"}  # fmt: skip
    page.card(ticket, grill.QuestionIn(**ask, multiple=True), "damsonwort?")
    base = f"/api/tickets/{ticket}/grill"
    # an answer that was deleted and given again
    page.made(f"{base}/1/answer", {"text": "bullacewort"})
    earlier = page.questions(ticket)[0]["answerCommentId"]
    page.client.delete(f"/api/comments/{earlier}")
    page.made(f"{base}/1/answer", {"text": "medlarwort", "chosen": ["sloewort"]})
    waits = "This question still waits. Answer it or withdraw it first, then you can erase it."
    assert page.erase(f"{base}/1") == (409, waits)
    assert [q["canErase"] for q in page.questions(ticket)] == [False, False]
    page.made(f"{base}/2/answer", {"text": "greengagewort"})
    assert [q["canErase"] for q in page.questions(ticket)] == [True, True]
    assert page.erase(f"{base}/1") == (204, "")
    assert page.holds("bullacewort") and page.shown(ticket, earlier)["canErase"] == "text"
    assert page.erase(f"/api/comments/{earlier}", what="text") == (204, "")
    for word in ("quincewort", "medlarwort", "sloewort", "bullacewort"):
        assert page.holds(word) == set(), word
    first, second = page.questions(ticket)
    assert (first["question"], first["answer"], first["answerBody"]) == ("", None, None)
    assert first["erased"] and first["sent"] and not first["canErase"]
    assert (second["question"], second["answer"]) == ("damsonwort?", "greengagewort")
    assert page.erase(f"{base}/1") == (409, CHANGED)
    # The comment with both answers went whole. Its second question can be erased all the same
    assert page.holds("greengagewort") == {"comments.body_json", "comments.body_text"}
    rows = page.client.get(f"/api/tickets/{ticket}/comments").json()["comments"]
    [together] = [c for c in rows if c["erased"] and c["erased"]["answers"]]
    assert page.erase(f"{base}/2") == (204, "")
    assert page.shown(ticket, together["id"])["erased"] == together["erased"]  # who was first
    [context] = page.client.get(f"/api/activity/context?ticket={made['id']}").json()["items"]
    assert context["lastComment"]["excerpt"] == "present"  # not one of the emptied ones
    assert page.holds("damsonwort") | page.holds("greengagewort") == set()


def test_the_version_before_this_one_can_read_it_and_this_one_still_says_erased(page: Page) -> None:
    """After a way back the version before this one shows the card and the comments again. It asks a
    document of every comment that stands; without one it showed nothing at all of the ticket."""
    ticket = page.ticket()
    deleted = page.comment(ticket, "quincewort")
    page.client.delete(f"/api/comments/{deleted}")
    page.card(ticket, "medlarwort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "sloewort"})
    page.made(REPORTS, {"title": "r", "summary": "s"})
    of_report = f"{REPORTS}/1/comments"
    note = page.made(of_report, {"body": body("damsonwort")})["id"]
    page.client.delete(f"{of_report}/{note}")
    assert page.erase(f"/api/comments/{deleted}", what="text") == (204, "")
    assert page.erase(f"/api/tickets/{ticket}/grill/1") == (204, "")
    assert page.erase(f"{of_report}/{note}") == (204, "")
    # nothing is left in the rows but an empty document and the mark
    rows = [
        r
        for table in ("comments", "report_comments")
        for r in page.db.query(f"SELECT body_json, body_text FROM {table}")
    ]
    assert (
        len(rows) == 5
    )  # the deleted one, the question, its answer, the answers together, the report's
    for row in rows:
        stored = json.loads(row["body_json"])
        mark = stored.pop("erased")
        assert stored == {"v": 1, "doc": {"type": "doc", "content": [{"type": "paragraph"}]}}
        assert (mark.pop("by"), set(mark) - {"answers"}, row["body_text"]) == (OWNER_ID, {"at"}, "")
        RichBody.model_validate_json(row["body_json"])
    # and nobody takes that for an ordinary comment without words
    shown = page.client.get(f"/api/tickets/{ticket}/comments").json()["comments"]
    shown += page.client.get(of_report).json()["comments"]
    assert len(shown) == 5
    for one in shown:
        assert one["erased"] and (one["body"], one["bodyMarkdown"]) == (None, None)
        assert crewhub.comment_text(one).startswith("The text of this comment was erased by ")
    [question] = page.questions(ticket)
    assert question["erased"] and (question["answer"], question["answerBody"]) == (None, None)


def test_a_deleted_reply_under_a_question_keeps_its_words(page: Page) -> None:
    """Nobody can know for sure whether it was an answer once: it has its own button."""
    ticket = page.ticket()
    page.card(ticket, "quincewort?")
    base = f"/api/tickets/{ticket}"
    question = page.questions(ticket)[0]["questionCommentId"]
    reply = page.made(f"{base}/comments", {"body": body("sloewort"), "parentId": question})["id"]
    page.client.delete(f"/api/comments/{reply}")
    page.made(f"{base}/grill/1/answer", {"text": "medlarwort"})
    assert page.erase(f"{base}/grill/1") == (204, "")
    assert page.holds("quincewort") | page.holds("medlarwort") == set()
    assert page.holds("sloewort") and page.shown(ticket, reply)["canErase"] == "text"
    assert page.erase(f"/api/comments/{reply}", what="text") == (204, "")
    assert page.holds("sloewort") == set()


def test_a_withdrawn_question_and_a_round_before_it(page: Page) -> None:
    """The comment with the answers of another round is not taken for the one of this round."""
    ticket = page.ticket()
    page.card(ticket, "quincewort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "medlarwort"})
    page.card(ticket, "sloewort?")
    page.client.post(f"/api/tickets/{ticket}/grill/rounds/2/withdraw", json={})
    assert page.erase(f"/api/tickets/{ticket}/grill/2") == (204, "")
    assert page.holds("sloewort") == set()
    assert "comments.body_text" in page.holds("medlarwort")
    with page.db.write() as conn:  # of a card from before crewhub kept a list of them
        conn.execute("UPDATE comments SET created_at = '2020-01-01T00:00:00.000Z' WHERE body_text LIKE 'Answers to%'")  # fmt: skip
    code, words = page.erase(f"/api/tickets/{ticket}/grill/1")
    assert code == 409 and words.startswith("Nothing was erased: crewhub cannot find")
    assert "ticket_grill.question" in page.holds("quincewort")


def test_only_an_admin_signed_in_on_the_page(page: Page) -> None:
    ticket = page.ticket()
    page.card(ticket, "quincewort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "yes"})
    with page.db.write() as conn:
        conn.execute("INSERT INTO principals (id, kind, display_name, created_at) VALUES ('mem', 'user', 'M', '2026-12-24T10:00:00.000Z')")  # fmt: skip
    page.be(MEMBER)
    comment = page.comment(ticket, "medlarwort", "sloewort")  # its own author
    page.be(BOSS)
    page.made(REPORTS, {"title": "r", "summary": "s"})
    remark = page.made(f"{REPORTS}/1/comments", {"body": body("damsonwort")})["id"]
    page.client.delete(f"{REPORTS}/1/comments/{remark}")
    seen = page.shown(ticket, comment)["editedAt"]
    for who, words in ((MEMBER, PAGE_ONLY), (WITH_A_KEY, PAGE_ONLY), (LEAD, "Humans only")):
        page.be(who)
        assert page.shown(ticket, comment)["canErase"] is None, who
        assert page.questions(ticket)[0]["canErase"] is False, who
        assert not page.client.get(f"{REPORTS}/1/comments").json()["comments"][0]["canErase"], who
        assert page.erase(f"/api/comments/{comment}", seen, what="older") == (403, words), who
        assert page.erase(f"/api/tickets/{ticket}/grill/1") == (403, words), who
        assert page.erase(f"{REPORTS}/1/comments/{remark}") == (403, words), who
    for word in ("quincewort", "medlarwort", "damsonwort"):
        assert page.holds(word), word


def test_the_answers_of_two_rounds_at_the_same_moment(page: Page) -> None:
    """The comment with the answers must hold the question itself, else nothing is erased."""
    ticket = page.ticket()
    for number, words in ((1, ["quincewort?", "sloewort?"]), (3, ["the 1. of round two?"])):
        page.card(ticket, *words)
        for at, _ in enumerate(words):
            page.made(f"/api/tickets/{ticket}/grill/{number + at}/answer", {"text": "medlarwort"})
    with page.db.write() as conn:
        moment = "2020-01-01T00:00:00.000Z"
        conn.execute("UPDATE comments SET created_at = ? WHERE body_text LIKE 'Answers to%'", (moment,))  # fmt: skip
        conn.execute("UPDATE ticket_grill SET sent_at = ?", (moment,))
    code, said = page.erase(f"/api/tickets/{ticket}/grill/1")
    assert code == 409 and said.startswith("Nothing was erased: crewhub cannot find")
    assert {"ticket_grill.question", "comments.body_text"} <= page.holds("quincewort")
    assert page.erase(f"/api/tickets/{ticket}/grill/3") == (204, "")
    assert page.holds("the 1. of round two") == set()
    with page.db.write() as conn:  # the ordinary case: only the round of the question itself
        conn.execute("UPDATE comments SET created_at = '2020-01-02T00:00:00.000Z' WHERE body_text = ''")  # fmt: skip
    for number in (1, 2):  # the second one finds the comment emptied already
        assert page.erase(f"/api/tickets/{ticket}/grill/{number}") == (204, "")
    assert not page.holds("quincewort") | page.holds("sloewort")


def test_nothing_goes_when_something_is_not_as_it_was_read(page: Page) -> None:
    ticket = page.ticket()
    comment = page.comment(ticket, "quincewort", "medlarwort")
    seen = page.shown(ticket, comment)["editedAt"]
    path = f"/api/comments/{comment}"
    not_yet = "This comment was not deleted. Delete it first, then you can erase its text."
    assert page.erase(path, seen, what="text") == (409, not_yet)
    assert page.erase(path, None, what="older") == (409, CHANGED)
    page.client.delete(path)
    assert page.erase(path, seen, what="older") == (409, CHANGED)  # it was deleted meanwhile
    page.card(ticket, "sloewort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "yes"})
    [question] = page.questions(ticket)
    page.made(f"/api/comments/{question['answerCommentId']}", {"body": body("no")}, "PATCH")
    assert page.erase(f"/api/tickets/{ticket}/grill/1", None) == (409, CHANGED)
    on_a_card = "This comment belongs to a question card. Erase the question and its answer there."
    of_the_card = page.shown(ticket, question["answerCommentId"])
    assert of_the_card["canErase"] is None
    assert page.erase(
        f"/api/comments/{question['answerCommentId']}", of_the_card["editedAt"], what="older"
    ) == (409, on_a_card)
    assert page.holds("quincewort") and page.holds("medlarwort") and page.holds("sloewort")


def test_a_fault_halfway_takes_everything_back(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    ticket = page.ticket()
    page.card(ticket, "quincewort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "medlarwort"})
    before = {w: page.holds(w) for w in ("quincewort", "medlarwort")}

    def broken(tx: Tx, *rest: object) -> None:
        assert tx.query_one("SELECT 1 FROM ticket_grill WHERE question = ''")
        raise RuntimeError("a fault")

    monkeypatch.setattr(comment_erase, "_tell", broken)
    with pytest.raises(RuntimeError):
        page.erase(f"/api/tickets/{ticket}/grill/1")
    assert {w: page.holds(w) for w in before} == before


def test_an_archived_project_keeps_it(page: Page) -> None:
    ticket = page.ticket()
    comment = page.comment(ticket, "quincewort", "medlarwort")
    seen = page.shown(ticket, comment)["editedAt"]
    page.card(ticket, "sloewort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "yes"})
    page.made(REPORTS, {"title": "r", "summary": "s"})
    remark = page.made(f"{REPORTS}/1/comments", {"body": body("damsonwort")})["id"]
    page.client.delete(f"{REPORTS}/1/comments/{remark}")
    with page.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = '2026-12-24T10:00:00.000Z'")
    assert page.shown(ticket, comment)["canErase"] is None
    assert page.questions(ticket)[0]["canErase"] is False
    assert page.client.get(f"{REPORTS}/1/comments").json()["comments"][0]["canErase"] is False
    assert page.erase(f"/api/comments/{comment}", seen, what="older")[0] == 409
    assert page.erase(f"/api/tickets/{ticket}/grill/1")[0] == 409
    assert page.erase(f"{REPORTS}/1/comments/{remark}")[0] == 409
    for word in ("quincewort", "sloewort", "damsonwort"):
        assert page.holds(word), word


def test_an_erased_text_stays_away_and_nobody_is_told(page: Page) -> None:
    ticket = page.ticket()
    page.card(ticket, "quincewort?")
    page.made(f"/api/tickets/{ticket}/grill/1/answer", {"text": "medlarwort"})
    question = page.questions(ticket)[0]["questionCommentId"]
    told = page.db.query("SELECT id, state FROM deliveries ORDER BY id")
    last = page.db.query_one("SELECT max(seq) AS n FROM events")["n"]
    assert page.erase(f"/api/tickets/{ticket}/grill/1") == (204, "")
    assert page.db.query("SELECT id, state FROM deliveries ORDER BY id") == told
    [event] = page.db.query("SELECT type, payload FROM events WHERE seq > ?", (last,))
    assert (event["type"], json.loads(event["payload"])) == (
        "ticket.updated",
        {"changed": ["comments"]},
    )
    assert page.shown(ticket, question)["canDelete"] is False
    page.be(LEAD)  # who wrote the question cannot put a new text in its place
    answer = page.client.patch(f"/api/comments/{question}", json={"body": body("sloewort")})
    assert answer.status_code == 409 and page.holds("sloewort") == set()


def test_after_a_start_the_log_file_is_tried_again(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the first erase on, so that nothing says too early that the words are gone."""
    later = Mock()
    monkeypatch.setattr(erase_traces.of(page.db), "later", later)
    comment_erase.after_a_start(page.db)
    later.assert_not_called()  # nobody ever erased a comment here
    page.made(REPORTS, {"title": "r", "summary": "s"})
    remark = page.made(f"{REPORTS}/1/comments", {"body": body("x")})["id"]
    page.client.delete(f"{REPORTS}/1/comments/{remark}")
    assert page.erase(f"{REPORTS}/1/comments/{remark}") == (204, "")
    [shown] = page.client.get(f"{REPORTS}/1/comments").json()["comments"]
    ticket = page.ticket()
    comment = page.comment(ticket, "x", "y")
    seen = page.shown(ticket, comment)["editedAt"]
    assert page.erase(f"/api/comments/{comment}", seen, what="older") == (204, "")
    later.reset_mock()
    comment_erase.after_a_start(page.db)
    later.assert_called_once_with(shown["erased"]["at"])
    with page.db.write() as conn:
        conn.execute("UPDATE report_comments SET deleted_at = NULL")
    comment_erase.after_a_start(page.db)
    assert later.call_args.args[0] > shown["erased"]["at"]  # the line in the history of the ticket
