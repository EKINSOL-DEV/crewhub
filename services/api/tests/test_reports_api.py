"""CL-498 S2: the one security edge of the reports API, through the real app in memory. A report's image is the report's:
it cannot be put into a ticket's text or comment (the files of a report and of a ticket are never mixed), and a reader key (an
external bot that only reads) reads and writes no report: the report routes are not in its table."""

import secrets
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers.reports import comments_out
from crewhub_loops.auth.agents import key_digest
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import agent_admin, reports
from crewhub_loops.domain.tx import Tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from crewhub_loops.uploads import bind_report
from crewhub_loops.uploads.service import UploadService
from owner_id import OWNER_ID

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
CONFIG = Path(__file__).resolve().parents[3] / "config"
IMAGE = "at_00000000000A"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path))
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with TestClient(create_app(settings), base_url="http://localhost") as c:
        c.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]
        yield c


def _image_doc() -> dict[str, object]:
    src = f"/api/attachments/{IMAGE}/raw"
    return {
        "v": 1,
        "profile": "ticket",
        "doc": {"type": "doc", "content": [{"type": "image", "attrs": {"src": src}}]},
    }


def test_a_reports_image_is_not_a_tickets_and_a_reader_key_reads_no_report(
    client: TestClient,
) -> None:
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    with (
        db.write() as conn
    ):  # an uploaded, unbound image of the owner (the upload itself is not under test)
        conn.execute(
            "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256, width, height, storage_key, created_at)"
            f" VALUES (?, '{OWNER_ID}', 'a.png', 'image/png', 10, 'x', 4, 4, 'k', ?)",
            (IMAGE, now_iso()),
        )
    made = client.post(
        "/api/projects/crewhub-loops/reports",
        json={"title": "Weekly", "summary": "All quiet", "body": _image_doc()},
    )
    assert made.status_code == 201, made.text
    report = made.json()["report"]
    assert (
        report["number"] == 1 and report["source"] == "manual" and len(report["attachments"]) == 1
    )

    assert (
        client.post(  # one plain line only
            "/api/projects/crewhub-loops/reports", json={"title": "a\nb", "summary": "s"}
        ).status_code
        == 400
    )
    edited = client.patch("/api/projects/crewhub-loops/reports/1", json={"title": "Weekly 2"})
    assert edited.json()["report"]["version"] == 2
    revisions = db.query("SELECT title FROM report_revisions WHERE report_id = ?", (report["id"],))
    assert [r["title"] for r in revisions] == ["Weekly"]  # the previous values, kept once

    path = "/api/projects/crewhub-loops/reports/1/comments"
    first = client.post(path, json={"bodyMarkdown": "A question"}).json()["comment"]
    reply = client.post(path, json={"bodyMarkdown": "A reply", "parentId": first["id"]}).json()[
        "comment"
    ]
    assert reply["rootId"] == first["id"]
    assert client.patch(f"{path}/{first['id']}", json={"bodyMarkdown": "Edited"}).status_code == 200
    assert client.delete(f"{path}/{reply['id']}").status_code == 204
    listed = client.get(path).json()["comments"]
    assert [c["bodyMarkdown"] for c in listed if c["deletedAt"] is None] == ["Edited"]
    assert client.get("/api/reports").json()["reports"][0]["commentCount"] == 1

    assert client.post("/api/projects/crewhub-loops/reports/1/archive").status_code == 200
    archived = client.get("/api/projects/crewhub-loops/reports?onlyArchived=true").json()
    live = client.get("/api/projects/crewhub-loops/reports").json()
    assert [r["number"] for r in archived["reports"]] == [1] and archived[
        "archivedCount"
    ] == 1  # the count is the same in the archive view
    assert live["reports"] == [] and live["archivedCount"] == 1
    assert client.post("/api/projects/crewhub-loops/reports/1/restore").status_code == 200
    for _ in range(2):  # the export sends a zip; the one-at-a-time lease is given back each time
        exported = client.post("/api/projects/crewhub-loops/reports/export")
        assert exported.status_code == 200 and exported.headers["content-type"] == "application/zip"
        assert exported.content[:2] == b"PK" and int(exported.headers["content-length"]) == len(
            exported.content
        )
        tmp = client.app.state.chl.settings.uploads_dir / ".tmp" / "exports"  # type: ignore[attr-defined]
        assert (
            list(tmp.iterdir()) == []
        )  # the file is deleted once it is sent, and the lease is free again
    ticket = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "T", "kind": "task"}
    ).json()["ticket"]["key"]
    for url, body in (
        (f"/api/tickets/{ticket}/comments", {"body": _image_doc()}),
        (
            "/api/tickets",
            {"project": "crewhub-loops", "title": "U", "kind": "task", "body": _image_doc()},
        ),
    ):
        refused = client.post(url, json=body)
        assert (
            refused.status_code == 400 and refused.json()["error"]["code"] == "attachment_foreign"
        ), url

    key = "chl_" + secrets.token_urlsafe(32)  # made here: no real secret in a test
    agent_admin.create_agent(
        db, None, actor_id=OWNER_ID, owner_user_id=OWNER_ID, authorization=OWNER, name="grok",
        display_name="Grok", herdr_session="", external=True, reader=True,
    )  # fmt: skip
    client.app.state.chl.services["auth"].keys.register_digest(
        "grok", key_digest(key), human_session=True
    )  # type: ignore[attr-defined]
    client.app.dependency_overrides.clear()  # type: ignore[attr-defined]
    header = {"authorization": f"Bearer {key}"}
    for method, path in (
        ("GET", "/api/reports"),
        ("GET", "/api/projects/crewhub-loops/reports/1"),
        ("POST", "/api/projects/crewhub-loops/reports"),
        ("POST", "/api/projects/crewhub-loops/reports/1/comments"),
    ):
        got = client.request(method, path, headers=header, json={} if method != "GET" else None)
        assert got.status_code == 403, (method, path)


def test_report_text_and_files_are_held_to_the_rules_of_their_object(tmp_path: Path) -> None:
    """Outside review r1/r2 on #956: a key-looking text is refused, the file caps hold over the object's whole life, a deleted report's or
    comment's file is gone (read, list) and locked (delete) like the report. In memory: a database, no app, no worker."""
    db = Database(":memory:")
    migrate(db.conn)
    uploads = UploadService(db, tmp_path / "uploads", janitor=False)
    slug = "crewhub-loops"
    with db.write() as conn:  # a person and a project (the app's seed is not run here)
        now = now_iso()
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'N', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', ?, 'CL', 'CL', '{OWNER_ID}', ?, ?)",
            (slug, now, now),
        )

    def made_key() -> str:
        return "chl_" + secrets.token_urlsafe(32)  # made here: no real secret in a test

    def text(words: str) -> dict[str, object]:
        paragraph = {"type": "paragraph", "content": [{"type": "text", "text": words}]}
        return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": [paragraph]}}

    def make(**kw: object) -> object:
        return reports.create_report(db, None, slug, actor_id=OWNER_ID, **kw)  # type: ignore[arg-type]

    with pytest.raises(ApiError):
        make(title="ok", summary=made_key(), body=None)
    with pytest.raises(ApiError):
        make(title="ok", summary="s", body=text("key " + made_key()), body_text="x")
    report = make(title="ok", summary="s", body=None)
    assert report["number"] == 1  # type: ignore[index]

    def draft(n: int) -> str:
        ident = f"at_0000000000{n:02d}"
        with db.write() as conn:
            conn.execute(
                "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256, width, height, storage_key, created_at)"
                f" VALUES (?, '{OWNER_ID}', 'a.png', 'image/png', 10, 'x', 4, 4, 'k', ?)",
                (ident, now_iso()),
            )
        return ident

    ids = [draft(n) for n in range(1, 18)]

    def on_comment(comment_ids: list[str]) -> Callable[[Tx, sqlite3.Row], None]:
        def bind(tx: Tx, row: sqlite3.Row) -> None:
            bind_report(tx, str(row["report_id"]), str(row["id"]), comment_ids, OWNER_ID, cap=5)

        return bind

    def on_report(file_ids: list[str]) -> Callable[[Tx, sqlite3.Row], None]:
        def bind(tx: Tx, row: sqlite3.Row) -> None:
            bind_report(tx, str(row["id"]), None, file_ids, OWNER_ID, cap=10)

        return bind

    comment = reports.create_comment(
        db,
        None,
        slug,
        1,
        actor_id=OWNER_ID,
        body=text("files"),
        body_text="files",
        extra=on_comment(ids[:3]),
    )

    def edit(file_ids: list[str]) -> None:
        reports.update_comment(
            db,
            None,
            slug,
            1,
            comment["id"],
            actor_id=OWNER_ID,
            body=text("x"),
            body_text="x",
            extra=on_comment(file_ids),
        )

    with pytest.raises(ApiError):
        edit(ids[3:6])  # 3 + 3 > 5
    edit(ids[3:5])  # 5
    with pytest.raises(ApiError):
        edit(ids[5:6])  # a 6th, in a later edit

    def change_report(file_ids: list[str]) -> None:
        reports.update_report(
            db,
            None,
            slug,
            1,
            actor_id=OWNER_ID,
            is_admin=True,
            title=None,
            summary=None,
            body=None,
            extra=on_report(file_ids),
        )

    change_report(ids[5:15])  # 10 on the report
    with pytest.raises(ApiError) as over:
        change_report(ids[15:16])  # an 11th, in a later edit
    assert over.value.status == 400

    assert uploads.get_visible(ids[5], OWNER).id == ids[5]
    reports.delete_comment(db, None, slug, 1, comment["id"], actor_id=OWNER_ID, is_admin=True)
    rows, _ = reports.list_comments(db, str(report["id"]))  # type: ignore[index]
    assert [c.attachments for c in comments_out(db, rows)] == [
        []
    ]  # a deleted comment lists no file
    with pytest.raises(ApiError) as gone:
        uploads.get_visible(ids[0], OWNER)
    assert gone.value.status == 404
    reports.delete_report(db, None, slug, 1, actor_id=OWNER_ID, is_admin=True)
    with pytest.raises(ApiError) as gone_report:
        uploads.get_visible(ids[5], OWNER)
    assert gone_report.value.status == 404

    second = make(title="two", summary="s", body=None, extra=on_report(ids[15:16]))
    assert second["number"] == 2  # type: ignore[index]
    with db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = ? WHERE slug = ?", (now_iso(), slug))
    with pytest.raises(ApiError) as locked:
        uploads.delete(ids[15], OWNER)
    assert locked.value.code == "project_archived"
    uploads.close()
