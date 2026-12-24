"""CL-856: the files of Intake requests: who may send and read one, that nothing else ever meets
them, and that they are never lost (in memory, a throwaway folder)."""

import io
import os
import sqlite3
import tarfile
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import attachments
from crewhub_loops.api.state import AppState
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import intake_erase, intake_files
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import mark_storage, write_tx
from crewhub_loops.plugins import bundled, intake_guard, intake_package
from crewhub_loops.plugins.context import PluginReader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.timeutil import utcnow
from crewhub_loops.uploads import intake_janitor, janitor, limits, store
from crewhub_loops.uploads.service import AttachmentRow, UploadService
from test_intake_service import (
    ADMIN,
    OTHER,
    PROJECT,
    REQUESTER,
    SECOND,
    TRIAGER,
    Host,
    prepare_intake,
)
from test_plugin_intake_host import app as app
from test_plugin_intake_host import mount
from test_plugin_permissions import _switch
from test_real_door_restricted import _mark

OLD = "2026-12-01T00:00:00.000Z"
SENT = "at_0000000000S1"
LOOSE = "at_0000000000L1"


def keep(root: Path, file_id: str, who: str = "kim", size: int = 4) -> AttachmentRow:
    """The bytes of a file as an upload leaves them, a week old."""
    row = AttachmentRow(
        file_id,
        None,
        who,
        "week.txt",
        "text/plain",
        size,
        None,
        None,
        f"2026/12/{file_id}",
        intake=True,
    )
    path = store.intake_root(root) / row.storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("data")
    os.utime(path, (time.time() - 7 * 24 * 3600,) * 2)
    return row


@pytest.fixture
def db(project_db: Database) -> Database:
    prepare_intake(project_db)
    return project_db


@pytest.fixture
def two(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Kim's request with a file, and a file Kim never sent; both a while ago."""
    monkeypatch.setattr(intake_files, "now_iso", lambda: OLD)
    with write_tx(db) as tx:
        kim = Intake(tx, REQUESTER, PROJECT, Host())
        for file_id in (SENT, LOOSE):
            kim.add_file(keep(tmp_path, file_id))
        kim.submit("R1", "Totals", "Show them", [SENT])
    return tmp_path


def files(root: Path) -> set[str]:
    return {p.name for p in store.intake_root(root).glob("[0-9]*/*/*")}


def test_a_file_is_read_by_whoever_is_shown_its_message(db: Database, tmp_path: Path) -> None:
    with write_tx(db) as tx:
        kim, jo, sam = (Intake(tx, who, PROJECT, Host()) for who in (REQUESTER, TRIAGER, OTHER))
        for who, name in (
            (kim, "own"),
            (kim, "second"),
            (jo, "note"),
            (jo, "question"),
            (sam, "sams"),
        ):
            who.add_file(keep(tmp_path, name, who.actor.id))
        kim.submit("R1", "Totals", "Show them", ["own"])
        kim.submit("R2", "Another", "Also", ["second"])
        for taken in ("own", "sams", "unknown"):  # sent already, somebody else's, none
            with pytest.raises(ApiError) as refused, tx.savepoint():
                jo.ask(jo.triage("R1").scope, "Private", [taken], internal=True)
            assert refused.value.code == "attachment_foreign"
        jo.ask(jo.triage("R1").scope, "Private", ["note"], internal=True)
        jo.ask(jo.triage("R1").scope, "Which week?", ["question"])

        def reads(who: Intake, request: str = "R1") -> list[str]:
            found = []
            for name in ("own", "second", "note", "question", "comment", "sams"):
                try:
                    who.file(request, name)
                except ApiError as answer:
                    assert (answer.code, answer.message) == ("not_found", "Project not found")
                else:
                    found.append(name)
            return found

        assert reads(kim) == ["own", "question"]
        assert reads(kim, "R2") == ["second"]
        assert reads(jo) == ["own", "note", "question"]
        assert reads(sam) == reads(kim, "R9") == []
        jo.clarify(jo.triage("R1").scope, frozenset({"copy"}), "Words only")
        jo.accept(jo.triage("R1").scope, "planned")
        tx.execute(
            "INSERT INTO comments (id,ticket_id,author_id,kind,body_json,body_text,created_at)"
            " SELECT 'c1',id,'jo','normal','{}','Done','t' FROM tickets"
        )
        tx.execute(
            "INSERT INTO attachments (id,ticket_id,comment_id,uploader_id,filename,mime,size,"
            "sha256,storage_key,created_at,bound_at)"
            " SELECT 'comment',id,'c1','jo','f','text/plain',1,'','x','t','t' FROM tickets"
        )
        assert reads(kim) == ["own", "question", "comment"]  # Kim is shown the discussion
        tx.execute("UPDATE comments SET deleted_at = 't' WHERE id = 'c1'")
        assert reads(kim) == ["own", "question"]
        tx.execute("UPDATE comments SET deleted_at = NULL WHERE id = 'c1'")
        Intake(tx, ADMIN, PROJECT, Host()).set_visibility("outcome", 0)
        assert reads(kim) == ["own", "question"]


def test_switched_off_a_triager_still_reads_the_files_and_nobody_adds_one(
    app: AppState, tmp_path: Path
) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db, app.bus) as tx:
        kim = Intake(tx, REQUESTER, PROJECT, host)
        kim.add_file(keep(tmp_path, SENT))
        kim.submit("R1", "Totals", "Show them", [SENT])
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    with write_tx(app.db, app.bus) as tx:
        assert Intake(tx, TRIAGER, PROJECT, host).file("R1", SENT) is not None
        with pytest.raises(UnavailableError):
            Intake(tx, REQUESTER, PROJECT, host).file("R1", SENT)
        for who in (REQUESTER, TRIAGER):
            with pytest.raises(UnavailableError):
                Intake(tx, who, PROJECT, host).may_send_files()


def test_only_who_sends_messages_here_may_upload(db: Database) -> None:
    with write_tx(db) as tx:
        for who, may in (
            (REQUESTER, True),
            (TRIAGER, True),
            (SECOND, False),  # the second reviewer only
            (ADMIN, False),  # an administrator of the installation
            (replace(TRIAGER, restricted=True), False),
        ):
            sender = Intake(tx, who, PROJECT, Host())
            if may:
                assert sender.may_send_files()
            else:
                with pytest.raises(ApiError, match="unavailable"):
                    sender.may_send_files()
        with pytest.raises(ApiError):  # no such project
            Intake(tx, REQUESTER, "pr_9", Host()).may_send_files()


def test_one_person_holds_a_limited_number_of_bytes(db: Database, tmp_path: Path) -> None:
    with write_tx(db) as tx:
        kim = Intake(tx, REQUESTER, PROJECT, Host())
        kim.add_file(keep(tmp_path, "a", size=limits.INTAKE_BYTES_PER_PERSON))
        with pytest.raises(ApiError) as full:
            kim.add_file(keep(tmp_path, "b", size=1))
        assert full.value.code == "upload_full"
        Intake(tx, TRIAGER, PROJECT, Host()).add_file(keep(tmp_path, "c", "jo", size=1))


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM p_intake_files WHERE file_id=?",
        *(
            f"UPDATE p_intake_files SET {column}='9' WHERE file_id=?"  # noqa: S608
            for column in ("filename", "mime", "size", "sha256", "uploader_id", "project_id")
        ),
        *(
            f"UPDATE p_intake_files SET {column}=9 WHERE file_id=?"  # noqa: S608
            for column in ("request_id", "revision", "storage_key", "file_id")
        ),
        "INSERT OR REPLACE INTO p_intake_files SELECT project_id,file_id,uploader_id,'other',mime,"
        "size,sha256,storage_key,created_at,NULL,NULL,NULL FROM p_intake_files WHERE file_id=?",
    ],
)
def test_a_sent_file_is_never_changed_or_deleted(db: Database, two: Path, change: str) -> None:
    before = [tuple(r) for r in db.query("SELECT * FROM p_intake_files")]
    with pytest.raises(sqlite3.IntegrityError, match="Intake file"), db.write() as conn:
        conn.execute(change, (SENT,))
    assert [tuple(r) for r in db.query("SELECT * FROM p_intake_files")] == before


@pytest.mark.parametrize("column", ["filename", "sha256"])
def test_joining_a_message_brings_no_name_or_checksum_along(
    db: Database, two: Path, column: str
) -> None:
    """They would stand in a table where they cannot be erased."""
    with pytest.raises(sqlite3.IntegrityError, match="only joins"), db.write() as conn:
        conn.execute(
            f"UPDATE p_intake_files SET {column}='9', request_id='r1', revision=1, sent_at='t'"  # noqa: S608
            " WHERE file_id=?",
            (LOOSE,),
        )


def test_the_ordinary_clean_up_never_touches_the_files_of_intake(db: Database, two: Path) -> None:
    for startup in (True, False, False):
        swept = janitor.sweep(db, two, startup=startup)
        assert (swept.moved, swept.drafts, swept.expired, swept.held) == (0, 0, 0, 0)
    assert files(two) == {SENT, LOOSE}


def test_intake_cleans_up_its_own_unsent_files_only(db: Database, two: Path) -> None:
    keep(two, "at_0000000000N1")  # a file nobody has a row for
    intake_janitor.clean(db, two)
    assert files(two) == {SENT, "at_0000000000N1"}
    assert [r["file_id"] for r in db.query("SELECT file_id FROM p_intake_files")] == [SENT]


@pytest.mark.parametrize("marked", [True, False])
def test_an_unsent_file_goes_also_when_the_database_knows_no_other(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    """In a folder with the mark of Intake; without it nobody can tell, and then nothing goes."""
    root = store.intake_root(tmp_path)
    keep(tmp_path, LOOSE)
    store.set_aside(root, f"2026/12/{LOOSE}", utcnow().date())
    if marked:
        assert store.mark_intake(root) is None
    intake_janitor.clean(db, tmp_path)
    assert len(list(store.iter_aside(root))) == 1  # set aside today: it stays for a while
    later = utcnow() + timedelta(days=limits.ASIDE_DAYS + 1)
    monkeypatch.setattr(intake_janitor, "utcnow", lambda: later)
    intake_janitor.clean(db, tmp_path)
    assert len(list(store.iter_aside(root))) == (0 if marked else 1)


def test_a_sent_file_that_cannot_be_put_back_is_kept(
    db: Database, two: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = store.intake_root(two)
    store.set_aside(root, f"2026/12/{SENT}", date(2026, 1, 1))
    with monkeypatch.context() as stuck:
        stuck.setattr(store, "bring_back", Mock(side_effect=OSError))
        intake_janitor.clean(db, two)
    assert [key for _, key, _ in store.iter_aside(root) if SENT in key]
    intake_janitor.clean(db, two)
    assert SENT in files(two)


@pytest.mark.parametrize("off", ["not verified", "no table", "unreadable"])
def test_without_its_storage_nothing_of_intake_is_cleaned_up(
    db: Database, two: Path, caplog: pytest.LogCaptureFixture, off: str
) -> None:
    if off == "not verified":
        mark_storage(db, intake_guard.ID, verified=False)
    else:
        with db.write() as conn:
            conn.execute("DROP TRIGGER p_intake_files_no_delete")
            conn.execute(
                "DROP TABLE p_intake_files"
                if off == "no table"
                else "ALTER TABLE p_intake_files RENAME COLUMN storage_key TO other"
            )
    intake_janitor.clean(db, two)
    assert files(two) == {SENT, LOOSE}
    assert "Intake files:" in caplog.text


def _strange(root: Path) -> Path:
    """An ordinary file of 40 days ago that this database does not know: the clean-up stops."""
    path = root / "2026/11/at_000000000001"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("data")
    os.utime(path, (time.time() - 40 * 24 * 3600,) * 2)
    return path


def _long_aside(root: Path) -> None:
    keep(root, "at_0000000000A1")
    long_ago = utcnow().date() - timedelta(days=limits.ASIDE_DAYS + 1)
    store.set_aside(store.intake_root(root), "2026/12/at_0000000000A1", long_ago)
    assert store.mark_intake(store.intake_root(root)) is None


def _aside(root: Path) -> set[str]:
    return {path.name for _, _, path in store.iter_aside(store.intake_root(root))}


@pytest.mark.parametrize("why", ["stopped", "failed", "no answer"])
def test_while_the_clean_up_is_stopped_intake_finishes_only_what_a_person_erased(
    db: Database, two: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """The unsent file can be one that was sent later, in the database that was here before."""
    _long_aside(two)
    server = janitor.Janitor(db, two)
    server._since = date.min  # the round before this one had no doubt
    if why == "stopped":
        _strange(two)
    elif why == "failed":
        monkeypatch.setattr(janitor, "sweep", Mock(side_effect=OSError))
    else:
        monkeypatch.setattr(janitor, "_let_go_day", lambda *_, **__: None)
    server._round()
    assert files(two) == {SENT, LOOSE} and _aside(two) == {"at_0000000000A1"}
    store.set_aside(store.intake_root(two), f"2026/12/{SENT}", utcnow().date())
    server._round()  # a file the database knows comes back all the same
    assert files(two) == {SENT, LOOSE}
    with write_tx(db) as tx:
        intake_erase.remove_file(tx, PROJECT, "R1", SENT, ADMIN.id)
    server._round()
    assert files(two) == {LOOSE} and _aside(two) == {"at_0000000000A1"}


def test_without_a_doubt_intake_cleans_up_as_before(db: Database, two: Path) -> None:
    _long_aside(two)
    janitor.Janitor(db, two)._round()
    assert files(two) == {SENT} and _aside(two) == {LOOSE}


def test_after_let_go_the_days_of_intake_begin_again_also_after_a_restart(
    db: Database, two: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strange(two)
    _long_aside(two)
    janitor.Janitor(db, two)._round()
    let_go = store.aside_dir(two) / janitor.LET_GO
    let_go.touch()
    janitor.Janitor(db, two)._run_once(startup=True)  # this start uses it up
    assert not let_go.exists()
    janitor.Janitor(db, two)._round()  # another start: the unsent file goes, the old one waits
    assert files(two) == {SENT} and _aside(two) == {LOOSE, "at_0000000000A1"}
    for days, left in ((limits.ASIDE_DAYS, {LOOSE, "at_0000000000A1"}), (1, set())):
        now = intake_janitor.utcnow() + timedelta(days=days)
        monkeypatch.setattr(intake_janitor, "utcnow", lambda now=now: now)
        janitor.Janitor(db, two)._round()
        assert _aside(two) == left


def test_let_go_counts_for_nobody_until_its_day_is_written(
    db: Database, two: Path, caplog: pytest.LogCaptureFixture
) -> None:
    strange = _strange(two)
    _long_aside(two)
    store.ensure_aside(two)
    let_go = store.aside_dir(two) / janitor.LET_GO
    let_go.touch()
    day = let_go.with_name(janitor.LET_GO_AT)
    day.symlink_to(day.with_name("gone") / "nowhere")
    server = janitor.Janitor(db, two)
    server._round()
    assert let_go.exists() and strange.exists()  # the ordinary clean-up waits as well
    assert _aside(two) == {"at_0000000000A1"} and LOOSE in files(two)
    assert "STOPPED" in caplog.text and f"({janitor.LET_GO_AT}: No such file" in caplog.text
    held = strange.rename(two / "held")  # the right database is back, so nobody needs it now
    server._round()
    assert not let_go.exists()
    held.rename(strange)
    server._round()  # and it does not count for a later backup
    assert strange.exists() and LOOSE in files(two)
    let_go.touch()
    day.unlink()
    server._round()
    assert not let_go.exists() and not strange.exists() and LOOSE not in files(two)


def test_no_clean_up_takes_the_mark_of_the_folder(db: Database, two: Path) -> None:
    mark = store.intake_root(two) / store.INTAKE_MARK
    store.mark_intake(mark.parent)
    os.utime(mark, (0, 0))
    for startup in (True, False):
        janitor.sweep(db, two, startup=startup)
        intake_janitor.clean(db, two)
    assert mark.is_file() and mark.stat().st_size == 0
    assert store.open_read(mark.parent, store.INTAKE_MARK) is None  # no road reads it


def test_a_backup_takes_the_files_of_intake_along(two: Path) -> None:
    import crewhub_host  # noqa: PLC0415
    import service_backup  # noqa: PLC0415
    import service_fs  # noqa: PLC0415
    import service_restore  # noqa: PLC0415

    store.mark_intake(store.intake_root(two))
    whole = io.BytesIO()
    assert crewhub_host.make_uploads_tar(two, whole) == []
    whole.seek(0)
    service_backup._uploads_tar(two, two.parent / "u.tar")
    for tar in (tarfile.open(fileobj=whole), tarfile.open(two.parent / "u.tar")):
        with tar:
            assert any(name.endswith(f"intake/2026/12/{SENT}") for name in tar.getnames())
            [mark] = [n for n in tar.getnames() if n.endswith(f"intake/{store.INTAKE_MARK}")]
            assert service_backup.member_name_ok(mark)  # what the restore asks of a name
    back = two.parent / "back"  # and the restore itself
    service_restore._stage_uploads(service_fs.RealFs(two.parent), two.parent / "u.tar", back)
    assert store.is_intake_root(store.intake_root(back), {}) and SENT in files(back)


def test_no_plugin_and_no_ordinary_road_meets_a_file_of_intake(db: Database, two: Path) -> None:
    plugin = PluginReader(db, "other")
    assert plugin.query("SELECT * FROM attachments") == []
    with pytest.raises(PluginError, match="private plugin data"):
        plugin.query("SELECT filename FROM p_intake_files")
    service = UploadService(db, two, worker=Mock(), janitor=False)
    for road in (service.get_visible, service.delete):
        with pytest.raises(ApiError, match="not found"):
            road(SENT, ADMIN)


def test_uploading_over_http(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The own route only, for a requester of that project; nothing is kept of a refused file."""
    monkeypatch.setattr(IntakeHost, "permits", lambda *_, **__: True)
    db, origin = real_door.db, {"origin": real_door.origin}
    kim, sam = (real_door.session(who, role="member") for who in ("kim", "sam"))
    for person in ("kim", "sam"):
        _mark(real_door, person)

    def send(who: Any, name: str = "week.csv", data: bytes = b"a,b", project: str = "pr_1") -> Any:
        upload = {"file": (name, data)}
        return who.post(f"/api/intake/{project}/files", files=upload, headers=origin)

    assert intake_guard.startup(db, bundled.program_plugins_dir()) == "off"
    real_door.services.setdefault("intake_host", IntakeHost(real_door.state, Mock()))
    with db.write() as conn:
        for sql in (
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_1','own','OW','Own','kim','t','t'), ('pr_2','off','OF','Off','kim','t','t')",
            "INSERT INTO project_access_seed VALUES (1,'seed','kim','t')",
            "INSERT OR REPLACE INTO global_features VALUES ('roles_enforced','true',1,'t','kim')",
            "INSERT INTO project_access_revisions"
            " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',1,'seed','seed','kim','t')",
            "INSERT INTO project_plugins VALUES ('pr_1','intake',1,1,'t','kim')",
            "INSERT INTO project_roles VALUES ('pr_1','kim','intake','admin',1,NULL)",
        ):
            conn.execute(sql)
    uploads = real_door.services["uploads"]
    received = Mock(side_effect=AssertionError("the body was read"))
    with monkeypatch.context() as unread:
        unread.setattr(uploads, "receive_intake", received)
        answers = [send(sam), send(kim, project="pr_2"), send(kim, project="pr_9")]
    assert {a.status_code for a in answers} <= {403, 404, 503}
    ordinary = kim.post("/api/attachments", files={"file": ("a.csv", b"a")}, headers=origin)
    assert ordinary.status_code == 403
    for name, data, status in (
        ("empty.txt", b"", 400),
        ("page.html", b"<html><script>1</script>", 415),
        ("many.zip", b"PK\x03\x04", 415),
        ("big.txt", b"a" * (limits.INTAKE_MAX_FILE_BYTES + 1), 413),
    ):
        assert send(kim, name, data).status_code == status, name
    assert not files(uploads.root) and not list(store.tmp_dir(uploads.root).iterdir())
    file = send(kim).json()["id"]
    form = {"title": "Totals", "body": "Show them", "attachmentIds": [file]}
    assert kim.post("/api/intake/pr_1/requests", json=form, headers=origin).status_code == 200
    [own] = kim.get("/api/intake/pr_1/requests").json()["requests"]
    got = kim.get(own["files"][0]["url"])
    assert got.content == b"a,b"
    assert got.headers["content-disposition"].startswith("attachment")
    assert sam.get(own["files"][0]["url"]).status_code in (403, 404)
    with monkeypatch.context() as picture:  # what opens in the browser elsewhere is a download too
        picture.setattr(attachments, "IMAGE_MIMES", {"text/csv"})
        shown = kim.get(own["files"][0]["url"])
    assert shown.headers["content-disposition"].startswith("attachment")
    with monkeypatch.context() as small:
        small.setattr(limits, "INTAKE_BYTES_PER_PERSON", 5)
        full = send(kim)
    assert (full.status_code, full.json()["error"]["code"]) == (413, "upload_full")
    folder = store.intake_root(uploads.root)
    folder.rename(uploads.root / "elsewhere")  # its disk is not connected
    assert send(kim).status_code == 503 and not folder.exists()
    folder.mkdir()  # and an empty place is no folder with files
    assert send(kim).status_code == 503 and not list(folder.iterdir())
    folder.rmdir()
    with monkeypatch.context() as full_disk:  # no mark, then no file either
        full_disk.setattr(store, "mark_intake", Mock(return_value="ENOSPC"))
        (uploads.root / "elsewhere").rename(folder)
        assert send(kim).status_code == 503
        folder.rename(uploads.root / "elsewhere")
    (uploads.root / "elsewhere").rename(folder)
    uploads.intake_rate.limit = 12  # eleven so far, the refused ones included
    try:
        assert [send(kim).status_code for _ in range(2)] == [201, 429]
    finally:
        uploads.intake_rate.limit = limits.INTAKE_RATE_PER_HOUR
