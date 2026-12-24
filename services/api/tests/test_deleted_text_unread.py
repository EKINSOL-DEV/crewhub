"""CL-966: the page says that nobody can read the text of a deleted comment any more; of a ticket's comment the history shows the first 500
characters. Asked as an admin, a member and an agent, on every address that gave the text before (a walk over all of them found these)."""

import io
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import grill
from owner_id import OWNER_ID
from shared_app import shared_app

OWNER = Principal(OWNER_ID, "user", "N", "session", role="admin")
MEMBER = Principal("mem", "user", "M", "session", role="member")
AGENT = Principal("web-lead", "agent", "L", "key")
FIRST, LATER = "quincewort", "medlarwort"
TEXT = f"@web-lead {FIRST} " + "a " * 300 + LATER
CONTENT = [{"type": "paragraph", "content": [{"type": "text", "text": TEXT}]}]
BODY = {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": CONTENT}}
REPORTS = "/api/projects/crewhub-loops/reports"


@pytest.fixture
def client(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for app in shared_app(real_door, monkeypatch):
        client = TestClient(app, base_url="http://localhost")
        app.dependency_overrides[current_principal] = lambda: OWNER
        client.get("/api/activity")  # the first request builds the routes
        yield client


def answers(client: TestClient, who: Principal, *pages: str) -> dict[str, str]:
    client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]
    out = {}
    for path in (*pages, "/api/activity"):
        answer = client.get(path)
        assert answer.status_code == 200, (who.id, path)
        out[path.rpartition("/")[2]] = answer.text
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    out["stream"] = str(fetch_events(db, after=0, limit=500, flt=EventFilter(viewer_id=who.id)))
    return out


def exported(client: TestClient) -> str:
    answer = client.post(f"{REPORTS}/export", json={})
    with zipfile.ZipFile(io.BytesIO(answer.content)) as z:
        return "".join(z.read(n).decode() for n in z.namelist())


def made(client: TestClient, path: str, body: Any) -> Any:
    answer = client.post(path, json=body)
    assert answer.status_code in (200, 201), answer.text
    return next(v for v in answer.json().values() if isinstance(v, dict))


def holding(word: str, found: dict[str, str]) -> set[str]:
    return {name for name, text in found.items() if word in text}


def test_a_tickets_comment_is_only_in_the_history_and_only_its_beginning(
    client: TestClient,
) -> None:
    key = made(client, "/api/tickets", {"project": "crewhub-loops", "title": "t"})["key"]
    ticket = f"/api/tickets/{key}"
    comment = made(client, f"{ticket}/comments", {"body": BODY})["id"]
    pages = (ticket, f"{ticket}/comments", f"{ticket}/history")
    before = answers(client, OWNER, *pages)
    assert holding(LATER, before) == {"comments"} and holding(FIRST, before) == {
        "comments",
        "activity",
    }
    assert client.delete(f"/api/comments/{comment}").status_code == 204
    for who in (OWNER, MEMBER, AGENT):
        after = answers(client, who, *pages)
        assert holding(LATER, after) == set() and holding(FIRST, after) == {"history"}, who.id


def test_a_reports_comment_is_nowhere(client: TestClient) -> None:
    made(client, REPORTS, {"title": "r", "summary": "s"})
    comments = f"{REPORTS}/1/comments"
    comment = made(client, comments, {"body": BODY})["id"]
    assert holding(FIRST, answers(client, OWNER, comments)) == {"comments", "activity"}
    assert LATER in exported(client)
    assert client.delete(f"{comments}/{comment}").status_code == 204
    assert FIRST not in exported(client)
    for who in (OWNER, MEMBER, AGENT):
        assert holding(FIRST, answers(client, who, comments, f"{REPORTS}/1")) == set(), who.id


def test_the_comments_of_a_question_card_have_no_button(client: TestClient) -> None:
    """The question, the answer, and the comment crewhub makes of both repeat each other."""
    state = client.app.state.chl  # type: ignore[attr-defined]
    ticket = made(client, "/api/tickets", {"project": "crewhub-loops", "title": "t"})
    grill.post_questions(
        state.db, state.bus, ticket["key"],
        actor_id="loop-lead", questions=["Which one?"], addressee=OWNER_ID,
    )  # fmt: skip
    comments = f"/api/tickets/{ticket['key']}/comments"
    made(client, comments, {"body": BODY})
    made(client, f"/api/tickets/{ticket['key']}/grill/1/answer", {"text": "This one"})
    shown = client.get(comments).json()["comments"]
    assert [(LATER in c["bodyMarkdown"], c["canDelete"]) for c in shown] == [
        (False, False), (True, True), (False, False), (False, False),
    ]  # fmt: skip
