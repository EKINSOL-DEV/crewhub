"""CL-966: a file was removed from a text that shows it. That text can still be saved, and only that: every other mention stays refused."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import comments
from owner_id import OWNER_ID
from shared_app import shared_app

OWNER = Principal(OWNER_ID, "user", "N", "session", role="admin")
REPORTS = "/api/projects/crewhub-loops/reports"
NOW = "2026-12-23T10:00:00.000Z"


@pytest.fixture
def client(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for app in shared_app(real_door, monkeypatch):
        app.dependency_overrides[current_principal] = lambda: OWNER
        with app.state.chl.db.write() as conn:
            conn.executemany(
                "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256, storage_key, created_at)"
                f" VALUES (?, '{OWNER_ID}', 'a.txt', 'text/plain', 3, 'x', '2026/12/' || ?, '{NOW}')",
                [(ident(n), ident(n)) for n in range(1, 4)],
            )
        client = TestClient(app, base_url="http://localhost")
        client.get("/api/activity")  # the first request builds the routes
        yield client


def ident(n: int) -> str:
    return f"at_{n:012d}"


def text(*files: int, words: str = "x") -> dict[str, Any]:
    shown = [
        {
            "type": "fileAttachment",
            "attrs": {"attachmentId": ident(n), "name": "sent.exe", "size": 9},
        }
        for n in files
    ]
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": words}]}
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": [paragraph, *shown]}}


def made(client: TestClient, path: str, body: Any) -> Any:
    answer = client.post(path, json=body)
    assert answer.status_code in (200, 201), answer.text
    return next(v for v in answer.json().values() if isinstance(v, dict))


Place = Callable[
    [TestClient, dict[str, Any]], tuple[str, str]
]  # the text's address, and where a new one is made


def description(client: TestClient, body: dict[str, Any]) -> tuple[str, str]:
    ticket = made(client, "/api/tickets", {"project": "crewhub-loops", "title": "t", "body": body})
    return f"/api/tickets/{ticket['key']}", f"/api/tickets/{ticket['key']}/comments"


def comment(client: TestClient, body: dict[str, Any]) -> tuple[str, str]:
    ticket = made(client, "/api/tickets", {"project": "crewhub-loops", "title": "t"})
    comments = f"/api/tickets/{ticket['key']}/comments"
    return f"/api/comments/{made(client, comments, {'body': body})['id']}", comments


def report(client: TestClient, body: dict[str, Any]) -> tuple[str, str]:
    made(client, REPORTS, {"title": "r", "summary": "s", "body": body})
    return f"{REPORTS}/1", f"{REPORTS}/1/comments"


def report_comment(client: TestClient, body: dict[str, Any]) -> tuple[str, str]:
    made(client, REPORTS, {"title": "r", "summary": "s"})
    comments = f"{REPORTS}/1/comments"
    return f"{comments}/{made(client, comments, {'body': body})['id']}", comments


PLACES = pytest.mark.parametrize("place", [description, comment, report, report_comment])


def remove(client: TestClient, *files: int) -> None:
    for n in files:
        assert client.delete(f"/api/attachments/{ident(n)}").status_code == 204


def save(client: TestClient, address: str, *files: int, words: str = "changed") -> Any:
    version = {}
    if address.startswith("/api/tickets/"):
        version = {"version": client.get(address).json()["ticket"]["version"]}
    return client.patch(address, json={"body": text(*files, words=words), **version})


def refused(answer: Any) -> bool:
    return bool(answer.status_code == 400 and answer.json()["error"]["code"] == "richtext_invalid")


@PLACES
def test_a_text_that_shows_a_removed_file_can_be_saved(client: TestClient, place: Place) -> None:
    address, _ = place(client, text(1))
    remove(client, 1)
    answer = save(client, address, 1)
    assert answer.status_code == 200, answer.text
    assert "changed" in answer.text and "a.txt" in answer.text and "sent.exe" not in answer.text
    assert client.get(f"/api/attachments/{ident(1)}/raw").status_code == 404


@PLACES
def test_who_takes_it_out_cannot_put_it_back(client: TestClient, place: Place) -> None:
    address, _ = place(client, text(1))
    remove(client, 1)
    assert save(client, address, words="without it").status_code == 200
    assert refused(save(client, address, 1))


@PLACES
def test_a_new_text_cannot_show_it(client: TestClient, place: Place) -> None:
    _, others = place(client, text(1))
    remove(client, 1)
    assert refused(client.post(others, json={"body": text(1)}))


@PLACES
def test_a_text_of_somewhere_else_cannot_show_it(client: TestClient, place: Place) -> None:
    """Another ticket of the same project, another comment on the same report, the report's own text. Even when it says already that it does:
    the file never belonged there."""
    address, others = place(client, text(1))
    remove(client, 1)
    other = made(client, "/api/tickets", {"project": "crewhub-loops", "title": "other"})["key"]
    elsewhere = [f"/api/tickets/{other}"]
    if "/reports/" in address:
        elsewhere.append(f"{others}/{made(client, others, {'body': text()})['id']}")
        if address != f"{REPORTS}/1":
            elsewhere.append(f"{REPORTS}/1")
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        for table in ("tickets", "reports", "report_comments"):
            conn.execute(f"UPDATE {table} SET body_json = ?", (json.dumps(text(1)),))
    for place_ in elsewhere:
        assert refused(save(client, place_, 1)), place_


def test_the_stored_text_is_read_in_the_write_itself(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody else takes the file out between the first look and the write."""
    address, _ = comment(client, text(1))
    remove(client, 1)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    real = comments.update_comment

    def later(*args: Any, **kwargs: Any) -> Any:
        with db.write() as conn:
            conn.execute("UPDATE comments SET body_json = ?", (json.dumps(text()),))
        return real(*args, **kwargs)

    monkeypatch.setattr(comments, "update_comment", later)
    assert refused(save(client, address, 1))


def test_an_erased_intake_file_never_comes_back(client: TestClient) -> None:
    """Such a file has its own table and is never in `attachments`, where the name is read: also a stored text that shows it cannot be saved."""
    address, _ = comment(client, text())
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE comments SET body_json = ?", (json.dumps(text(9)),))
    assert refused(save(client, address, 9))
