"""CL-245 Grill, in memory: an agent posts 3 questions on a grill ticket, the person answers 2 and
sends them (one comment with the pairs, the wait flips to the agent), then the third answer completes
the grill (one more comment)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.auth.deps import Principal, current_principal
from owner_id import OWNER_ID
from shared_app import served, shared_app

PERSON = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """One app for the module (tests/shared_app.py): before every test its database is put back."""
    yield from shared_app(real_door, monkeypatch)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with served(app, headers={"origin": app.state.chl.settings.public_url}) as c:
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def test_a_grill_is_answered_one_by_one_and_sent(client: TestClient) -> None:
    as_(client, PERSON)
    made = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "Plan", "kind": "grill"}
    )
    assert made.status_code == 201, made.text
    assert made.json()["ticket"]["kind"] == "grill"  # stored as a question, shown as a grill
    key = made.json()["ticket"]["key"]
    assert [t["key"] for t in client.get("/api/tickets?kind=grill").json()["tickets"]] == [key]
    assert key not in [t["key"] for t in client.get("/api/tickets?kind=question").json()["tickets"]]

    as_(client, LEAD)
    posted = client.post(f"/api/tickets/{key}/grill", json={"questions": ["Why?", "Who?", "When?"]})
    assert posted.status_code == 201, posted.text
    assert [q["question"] for q in posted.json()["grill"]["questions"]] == ["Why?", "Who?", "When?"]
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["waitingOn"]["id"] == OWNER_ID

    as_(client, PERSON)
    for n, text in ((1, "Because."), (2, "Me.")):
        done = client.post(f"/api/tickets/{key}/grill/{n}/answer", json={"text": text})
        assert done.status_code == 200, done.text
    grill = client.get(f"/api/tickets/{key}/grill").json()["grill"]
    assert (grill["answered"], grill["unsent"], grill["total"]) == (2, 2, 3)

    sent = client.post(f"/api/tickets/{key}/grill/send")
    assert sent.status_code == 200, sent.text
    assert sent.json()["grill"]["unsent"] == 0
    texts = [
        c["body"]["doc"] for c in client.get(f"/api/tickets/{key}/comments").json()["comments"]
    ]
    summaries = [t for t in texts if "Answers to the grill" in str(t)]
    assert len(summaries) == 1 and "Because." in str(summaries[0]) and "Me." in str(summaries[0])
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["waitingOn"]["id"] == "loop-lead"

    last = client.post(f"/api/tickets/{key}/grill/3/answer", json={"text": "Friday."})
    assert last.json()["grill"]["answered"] == 3 and last.json()["grill"]["unsent"] == 0
    comments = client.get(f"/api/tickets/{key}/comments").json()["comments"]
    assert sum("Answers to the grill" in str(c["body"]) for c in comments) == 2

    # CL-260: the web reads the thread with hideGrill: the card is the one place of the questions and their answers
    web = client.get(f"/api/tickets/{key}/comments?hideGrill=true").json()["comments"]
    assert (
        not any("Question " in str(c["body"]) for c in web)
        and sum("Answers to the grill" in str(c["body"]) for c in web) == 2
    )
    assert (
        sum("Question " in str(c["body"]) for c in comments) == 3
    )  # the CLI (no parameter) reads them all, with the 3 answers
    assert len(comments) - len(web) == 6
    posted = client.post(
        f"/api/tickets/{key}/comments", json={"bodyMarkdown": "An ordinary comment."}
    )
    assert posted.status_code == 201, posted.text
    web = client.get(f"/api/tickets/{key}/comments?hideGrill=true").json()["comments"]
    assert any(
        "An ordinary comment." in str(c["body"]) for c in web
    )  # every ordinary comment stays
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["commentCount"] == len(
        web
    )  # the count leaves the hidden ones out


def test_an_agent_asks_a_person_on_its_own_ticket_only_with_on(client: TestClient) -> None:
    """CL-343: on a ticket an agent made, `crewhub ticket ask` must be able to name the person."""
    as_(client, LEAD)
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Mine"})
    assert made.status_code == 201, made.text
    key = made.json()["ticket"]["key"]
    body = {"questions": ["Why?"]}

    bare = client.post(f"/api/tickets/{key}/grill", json=body)
    assert bare.status_code == 400, bare.text
    assert "--on <person>" in bare.text  # the option the CLI now has

    asked = client.post(f"/api/tickets/{key}/grill", json={**body, "addressee": OWNER_ID})
    assert asked.status_code == 201, asked.text
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["waitingOn"]["id"] == OWNER_ID


def test_a_rich_answer_is_stored_rich_and_the_agent_still_gets_plain_text(
    client: TestClient,
) -> None:
    """CL-253 piece 1: the answer request takes the editor's `body` envelope; the stored answer comment is rich, the pairs comment the agent receives is plain text; exactly one of text/body/bodyMarkdown; an attachment is refused."""
    as_(client, PERSON)
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Rich"}).json()[
        "ticket"
    ]["key"]
    as_(client, LEAD)
    assert (
        client.post(f"/api/tickets/{key}/grill", json={"questions": ["Which steps?"]}).status_code
        == 201
    )
    as_(client, PERSON)
    url = f"/api/tickets/{key}/grill/1/answer"
    rich = {
        "v": 1,
        "profile": "ticket",
        "doc": {
            "type": "doc",
            "content": [
                {
                    "type": "bulletList",
                    "content": [
                        {
                            "type": "listItem",
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": "first step"}],
                                }
                            ],
                        },
                        {
                            "type": "listItem",
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": "second",
                                            "marks": [{"type": "bold"}],
                                        }
                                    ],
                                }
                            ],
                        },
                    ],
                },
            ],
        },
    }
    for bad in (
        {},
        {"text": "a", "body": rich},
        {"body": rich, "bodyMarkdown": "x"},
    ):  # one of the three, not none, not two
        assert client.post(url, json=bad).status_code == 400, bad
    picture = {"type": "doc", "content": [{"type": "image", "attrs": {"attachmentId": "at_nope"}}]}
    assert client.post(
        url, json={"body": {"v": 1, "profile": "ticket", "doc": picture}}
    ).status_code in (400, 422)
    done = client.post(url, json={"body": rich})
    assert done.status_code == 200, done.text
    question = done.json()["grill"]["questions"][0]
    assert (
        question["answer"] == "first step second" or "first step" in question["answer"]
    )  # the plain text of the answer
    assert (
        question["answerBody"]["doc"]["content"][0]["type"] == "bulletList"
    )  # the card gets the rich body back
    comments = client.get(f"/api/tickets/{key}/comments").json()["comments"]
    stored = next(c for c in comments if c["id"] == question["answerCommentId"])
    assert stored["body"]["doc"]["content"][0]["type"] == "bulletList"  # stored rich

    def starts(c: dict) -> bool:
        doc = (c.get("body") or {}).get("doc") or {}
        first = (doc.get("content") or [{}])[0]
        return "".join(n.get("text", "") for n in first.get("content", [])).startswith(
            "Answers to the"
        )

    pairs = next(c for c in comments if starts(c))
    assert all(node["type"] == "paragraph" for node in pairs["body"]["doc"]["content"]), (
        pairs
    )  # the agent's pairs: plain paragraphs, no list


def test_a_question_may_let_the_person_choose_several_options(client: TestClient) -> None:
    """CL-253 piece 2b: `multiple` (needs options) is stored and read back, the CLI's `--multiple` builds it, the answer is the chosen labels joined (plain text for the agent), and one-choice questions are as before."""
    import argparse
    import importlib.util
    import sys

    as_(client, PERSON)
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Several"}).json()[
        "ticket"
    ]["key"]
    as_(client, LEAD)
    no_options = client.post(
        f"/api/tickets/{key}/grill", json={"questions": [{"question": "Which?", "multiple": True}]}
    )
    assert no_options.status_code == 400  # several choices need options
    spec = importlib.util.spec_from_file_location(
        "crewhub_cli", Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    )
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    sys.modules["crewhub_cli"] = cli
    spec.loader.exec_module(cli)
    ns = argparse.Namespace(
        ask_items=[
            ("question", "Which colours?"),
            ("option", "red"),
            ("option", "green; dark"),  # a label may itself contain "; "
            ("option", "blue"),
            ("multiple", "[]"),
            ("question", "One only?"),
            ("option", "a"),
            ("option", "b"),
        ],
        file=None,
    )
    asked = cli.asked_questions(ns)
    assert (
        asked[0]["multiple"] is True and "multiple" not in asked[1]
    )  # the flag belongs to the question before it
    posted = client.post(f"/api/tickets/{key}/grill", json={"questions": asked})
    assert posted.status_code == 201, posted.text
    questions = posted.json()["grill"]["questions"]
    assert [q["multiple"] for q in questions] == [True, False]
    as_(client, PERSON)
    url = f"/api/tickets/{key}/grill/1/answer"
    for bad in (
        {"chosen": ["pink"]},
        {"chosen": ["red", "red"]},
        {"chosen": []},
        {"chosen": ["red", "pink"]},
    ):
        assert client.post(url, json=bad).status_code in (400, 422), (
            bad
        )  # each label must be an option, none twice, at least one
    assert (
        client.post(f"/api/tickets/{key}/grill/2/answer", json={"chosen": ["a"]}).status_code == 400
    )  # a one-answer question takes none
    first = client.post(
        url, json={"chosen": ["green; dark", "red"], "text": "my own words"}
    )  # sent in any order, kept in the question's
    assert first.status_code == 200, first.text
    q = first.json()["grill"]["questions"][0]
    assert q["chosen"] == ["red", "green; dark"]  # a LIST: a label with "; " is not split
    assert [p["content"][0]["text"] for p in q["answerBody"]["doc"]["content"]] == [
        "red; green; dark",
        "my own words",
    ]
    only = client.post(
        url, json={"text": "none of those"}
    )  # words only: nothing chosen, the whole text kept
    q = only.json()["grill"]["questions"][0]
    assert q["chosen"] is None and q["answer"] == "none of those"
    assert [p["content"][0]["text"] for p in q["answerBody"]["doc"]["content"]] == ["none of those"]
    assert (
        client.post(url, json={"chosen": ["red", "blue"]}).status_code == 200
    )  # chosen alone is an answer
    assert (
        client.post(url, json={"chosen": ["green; dark"]}).status_code == 200
    )  # the last answer stays
    done = client.post(f"/api/tickets/{key}/grill/2/answer", json={"text": "a"})
    assert done.status_code == 200 and done.json()["grill"]["answered"] == 2
    comments = client.get(f"/api/tickets/{key}/comments").json()["comments"]
    texts = [
        "".join(
            n.get("text", "")
            for p in (c["body"] or {}).get("doc", {}).get("content", [])
            for n in p.get("content", [])
        )
        for c in comments
    ]
    assert any(
        "green; dark" in t and t.startswith("Answers to the") for t in texts
    )  # the pairs: the chosen labels, plain text
    assert any(
        "Choices (several may be chosen): red | green; dark | blue" in t for t in texts
    )  # the agent's question says so


def test_an_answer_says_which_one_it_began_from(client: TestClient) -> None:
    """Another answer there now: refused, nothing written. Who does not say it is not asked."""
    as_(client, PERSON)
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Plan"})
    key = made.json()["ticket"]["key"]
    as_(client, LEAD)
    client.post(f"/api/tickets/{key}/grill", json={"questions": ["Why?", "Who?"]})
    as_(client, PERSON)
    url = f"/api/tickets/{key}/grill/1/answer"

    def now() -> tuple[str | None, dict[str, str | None] | None]:
        q = client.get(f"/api/tickets/{key}/grill").json()["grill"]["questions"][0]
        seen = {"answerCommentId": q["answerCommentId"], "editedAt": q["answerEditedAt"]}
        return q["answer"], seen if q["answer"] is not None else None

    def save(text: str, seen: object) -> int:
        answer = client.post(url, json={"text": text, "startedFrom": seen})
        if answer.status_code == 409:
            assert answer.json()["error"]["code"] == "answer_changed"
        return answer.status_code

    assert save("one", None) == 200
    _, first = now()
    assert save("two", None) == 409 and now() == ("one", first)
    assert save("two", first) == 200
    _, second = now()
    assert second != first
    assert save("three", first) == 409 and save("three", None) == 409 and now() == ("two", second)
    assert client.post(url, json={"text": "four"}).status_code == 200 and now()[0] == "four"
    _, fourth = now()
    assert fourth is not None
    assert client.delete(f"/api/comments/{fourth['answerCommentId']}").status_code < 300
    assert save("five", fourth) == 409 and now() == (None, None)
    assert save("five", None) == 200 and now()[0] == "five"
