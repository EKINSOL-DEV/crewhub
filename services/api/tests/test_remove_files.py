"""CL-966: a file is removed, alone or with its comment. In memory: the routes' own functions, no app and no worker."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import comments as comment_routes
from crewhub_loops.api.routers import reports as report_routes
from crewhub_loops.api.serializers import comments_out, ticket_detail
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.reports import CreateReportCommentRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import comments, reports, role_asks, tickets
from crewhub_loops.settings import Settings
from crewhub_loops.uploads import removal, store
from crewhub_loops.uploads.service import UploadService

NOW = "2026-12-23T10:00:00.000Z"
ADA = Principal("ada", "user", "Ada", "session", role="member")
BOB = Principal("bob", "user", "Bob", "session", role="member")
BOSS = Principal("boss", "user", "Boss", "session", role="admin")
READER = Principal("ada", "agent", "Ada", "key", reader=True)


class World:
    def __init__(self, db: Database, folder: Path) -> None:
        self.db, self.folder, self.count = db, folder, 0
        self.state: Any = SimpleNamespace(
            db=db, bus=Bus(), settings=Settings(db_path=Path(":memory:"), uploads_dir=folder)
        )
        with db.write() as conn:
            for who in (ADA, BOB, BOSS):
                conn.execute(
                    "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', ?, ?)",
                    (who.id, who.display_name, NOW),
                )
        self.slug = str(db.query_one("SELECT slug FROM projects LIMIT 1")["slug"])  # type: ignore[index]
        self.ticket = tickets.create_ticket(
            db, None, actor_id="ada", project=self.slug, title="With files"
        )

    def file(self, *, by: str = "ada", **owner: str | None) -> str:
        self.count += 1
        ident, key = f"at_{self.count:012d}", f"2026/12/at_{self.count:012d}"
        (self.folder / "2026/12").mkdir(parents=True, exist_ok=True)
        (self.folder / key).write_bytes(b"x")
        values = {"id": ident, "uploader_id": by, "filename": f"{self.count}.txt", "mime": "text/plain", "size": 1,
                  "sha256": "x", "storage_key": key, "created_at": NOW, **owner}  # fmt: skip
        with self.db.write() as conn:
            conn.execute(
                f"INSERT INTO attachments ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                tuple(values.values()),
            )
        return ident

    def comment(self, *shows: str, by: str = "ada") -> str:
        row = comments.create_comment(
            self.db, None, str(self.ticket["key"]), actor_id=by, body=body(*shows), body_text="text"
        )
        return str(row["id"])

    def on_comment(self, comment: str, *, by: str = "ada") -> str:
        return self.file(by=by, ticket_id=str(self.ticket["id"]), comment_id=comment)

    def report_comment(self) -> tuple[str, str]:
        report = reports.create_report(
            self.db, None, self.slug, actor_id="ada", title="t", summary="s", body=None
        )
        row = reports.create_comment(
            self.db, None, self.slug, 1, actor_id="ada", body=body(), body_text="text"
        )
        return str(report["id"]), str(row["id"])

    def there(self, *ids: str) -> list[bool]:
        """The row and the bytes: always both or neither."""
        out = []
        for ident in ids:
            row = self.db.query_one(
                "SELECT deleted_at, storage_key FROM attachments WHERE id = ?", (ident,)
            )
            assert (
                row is not None
                and (row["deleted_at"] is None) == (self.folder / row["storage_key"]).exists()
            )
            out.append(row["deleted_at"] is None)
        return out

    def lines(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM ticket_history WHERE field = 'attachment.removed' ORDER BY id"
            )
        ]

    def files(self, who: Principal) -> dict[str, Any]:
        row = tickets.get_ticket(self.db, str(self.ticket["key"]))
        return {a.id: a for a in ticket_detail(self.db, row, who).attachments}

    def delete_comment(self, comment: str, who: Principal, files: Any = "keep") -> str:
        answer = comment_routes.delete_comment(comment, who, self.state, files)
        return str(answer.headers["X-Crewhub-Files-Removed"])


def body(*shows: str) -> dict[str, Any]:
    content = [
        {"type": "image", "attrs": {"src": f"/api/attachments/{i}/raw", "alt": ""}} for i in shows
    ]
    return {
        "v": 1,
        "profile": "ticket",
        "doc": {"type": "doc", "content": content or [{"type": "paragraph"}]},
    }


@pytest.fixture
def world(project_db: Any, tmp_path: Path) -> World:
    return World(project_db, tmp_path)


def service(world: World) -> UploadService:
    made = object.__new__(UploadService)  # without its worker: only the reads and the removal
    made.db, made.root = world.db, world.folder
    return made


@pytest.mark.parametrize("place", ["ticket", "archived", "report", "deleted report comment"])
@pytest.mark.parametrize("who", [ADA, BOB, BOSS], ids=lambda p: p.id)
def test_the_button_is_there_exactly_when_the_removal_works(
    world: World, place: str, who: Principal
) -> None:
    if place in ("ticket", "archived"):
        ident = world.file(ticket_id=str(world.ticket["id"]))
    else:
        report, comment = world.report_comment()
        ident = world.file(report_id=report, report_comment_id=comment)
    with world.db.write() as conn:
        if place == "archived":
            conn.execute("UPDATE projects SET archived_at = ?", (NOW,))
        if place == "deleted report comment":
            conn.execute("UPDATE report_comments SET deleted_at = ?", (NOW,))
    rows = world.db.query("SELECT * FROM attachments")
    said = removal.facts(world.db, rows, removal.who_of(who))[ident].can_remove
    try:
        service(world).delete(ident, who)
    except ApiError:
        done = False
    else:
        done = True
    assert said == done == (place in ("ticket", "report") and who is not BOB)
    assert world.there(ident) == [not done]


def test_a_removed_file_leaves_a_line_and_tells_the_open_pages_and_nobody_else(
    world: World,
) -> None:
    ident = world.file(ticket_id=str(world.ticket["id"]))
    told = world.db.query_one("SELECT count(*) AS n FROM deliveries")["n"]  # type: ignore[index]
    service(world).delete(ident, BOSS, world.state.bus)
    (line,) = world.lines()
    assert line["actor_id"] == "boss" and line["new"] is None
    assert (
        line["old"]
        == f'{{"id":"{ident}","filename":"1.txt","mime":"text/plain","size":1,"commentId":null}}'
    )
    event = world.db.query("SELECT type, payload FROM events ORDER BY seq DESC LIMIT 1")[0]
    assert (event["type"], event["payload"]) == ("ticket.updated", '{"changed":["attachments"]}')
    assert world.db.query_one("SELECT count(*) AS n FROM deliveries")["n"] == told  # type: ignore[index]


def test_on_a_done_ticket_who_sent_a_file_with_a_comment_takes_it_from_the_disk(
    world: World,
) -> None:
    ident = world.on_comment(world.comment(by="bob"), by="bob")
    with world.db.write() as conn:
        conn.execute("UPDATE tickets SET status = 'done', closed_at = ?", (NOW,))
    (path,) = world.folder.glob("2026/12/*")
    assert path.read_bytes() == b"x" and world.files(BOB)[ident].can_remove
    service(world).delete(ident, BOB)
    assert not path.exists() and ident not in world.files(BOSS)
    assert [line["actor_id"] for line in world.lines()] == ["bob"]


def test_a_file_that_cannot_leave_the_disk_is_gone_for_everybody_and_no_fault(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(*_: object) -> None:
        raise PermissionError

    monkeypatch.setattr(store, "remove", refused)
    ident = world.file(ticket_id=str(world.ticket["id"]))
    service(world).delete(ident, ADA)
    assert ident not in world.files(BOSS) and len(world.lines()) == 1
    assert "still on the disk (PermissionError)" in caplog.text


def test_with_a_comment_its_files_go_except_one_that_another_text_shows(world: World) -> None:
    comment = world.comment()
    goes, stays = world.on_comment(comment), world.on_comment(comment)
    world.comment(stays, by="bob")
    (use,) = world.files(ADA)[stays].used_in
    assert (use.kind, use.author) == ("comment", "Bob") and world.files(ADA)[goes].used_in == []
    assert world.files(BOB)[stays].used_in == world.files(READER)[stays].used_in == []
    assert not world.files(READER)[goes].can_remove  # a key that only reads
    assert world.delete_comment(comment, ADA, "remove") == "1"
    assert world.there(goes, stays) == [False, True]
    assert [line["ticket_id"] for line in world.lines()] == [world.ticket["id"]]


def test_one_file_that_may_not_go_keeps_the_comment_and_every_file(world: World) -> None:
    comment = world.comment()
    ids = world.on_comment(comment), world.on_comment(comment, by="bob")
    with pytest.raises(ApiError) as refused:
        world.delete_comment(comment, ADA, "remove")
    assert refused.value.code == "forbidden"
    assert world.there(*ids) == [True, True] and world.lines() == []
    assert comments.get_comment(world.db, comment)["deleted_at"] is None


def test_a_comment_with_its_files_asks_the_roles_for_both_and_goes_whole_or_not_at_all(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, Any]] = []
    no: list[str] = ["attachment.delete"]

    def ask(_tx: Any, _who: str, action: str, _project: str, *, on: Any = None) -> None:
        asked.append((action, on))
        if action in no:
            raise ApiError("forbidden", "no role")

    comment = world.comment()
    one, two = world.on_comment(comment), world.on_comment(comment)
    alone = world.file(ticket_id=str(world.ticket["id"]))
    monkeypatch.setattr(role_asks, "ask", ask)
    with pytest.raises(ApiError, match="no role"):
        world.delete_comment(comment, ADA, "remove")
    with pytest.raises(ApiError, match="no role"):
        service(world).delete(alone, ADA)
    assert world.there(one, two, alone) == [True] * 3 and world.lines() == []
    assert not comments.get_comment(world.db, comment)["deleted_at"]
    no.clear()
    asked.clear()
    world.delete_comment(comment, ADA, "remove")
    assert asked == [
        ("comment.delete", ("comment", comment)),
        ("attachment.delete", ("attachment", one)),
        ("attachment.delete", ("attachment", two)),
    ]


def test_without_a_choice_the_files_stay_and_say_whose_comment_is_gone(world: World) -> None:
    comment = world.comment()
    ident = world.on_comment(comment)
    with pytest.raises(ApiError) as asked:
        world.delete_comment(comment, ADA, "ask")
    assert asked.value.detail == {"field": "files", "files": ["1.txt"]}
    (shown,) = comments_out(world.db, [comments.get_comment(world.db, comment)], ADA)
    assert shown.can_delete and shown.attachments[0].deleted_comment is None
    assert world.delete_comment(comment, BOSS) == "0"
    row = comments.get_comment(world.db, comment)
    (shown,) = comments_out(world.db, [row], ADA)
    assert not shown.can_delete and world.there(ident) == [True]
    gone = world.files(BOB)[ident].deleted_comment
    assert gone is not None and (gone.by, gone.at) == ("Boss", row["deleted_at"])
    empty = world.comment()
    assert world.delete_comment(empty, ADA, "ask") == "0"  # no files: nothing to ask


def test_the_files_of_a_report_comment_always_go_along(world: World) -> None:
    report, comment = world.report_comment()
    ident = world.file(report_id=report, report_comment_id=comment)
    other = world.file(by="boss", report_id=report, report_comment_id=comment)
    with world.db.write() as conn:  # also shown in the report itself: hidden there from now on
        conn.execute("UPDATE reports SET body_json = ?", (json.dumps(body(ident)),))
    rows, _ = reports.list_comments(world.db, report)
    assert [
        c.can_delete for w in (ADA, BOB) for c in report_routes.comments_out(world.db, rows, w)
    ] == [True, False]
    report_routes.delete_comment(world.slug, 1, comment, ADA, world.state)
    assert world.there(ident, other) == [False, False]


def test_the_words_of_a_deleted_report_comment_stay_in_its_own_row_only(world: World) -> None:
    """The comment and its answer are written, edited and deleted by the routes' own functions."""
    word = "quincewort"
    text = {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": f"hello @leader {word}"}]}]}}  # fmt: skip

    def places() -> list[str]:
        tables = world.db.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        return [
            f"{t['name']}.{column}"
            for t in tables
            for row in world.db.query(f'SELECT * FROM "{t["name"]}"')  # noqa: S608
            for column in row.keys()  # noqa: SIM118 (a sqlite3.Row)
            if word in str(row[column])
        ]

    world.report_comment()
    made = report_routes.create_comment(
        world.slug, 1, CreateReportCommentRequest(body=text), ADA, world.state
    ).comment
    assert "report_comments.body_json" in places()  # the search does find it
    report_routes.delete_comment(world.slug, 1, made.id, ADA, world.state)
    kept = ["report_comments.body_json", "report_comments.body_text"]
    assert (
        places() == kept
    )  # a deletion marks the row; no list, history, event, delivery or notice has it
    rows = world.db.query("SELECT * FROM report_comments")
    assert word not in str(report_routes.comments_out(world.db, rows, BOSS))
