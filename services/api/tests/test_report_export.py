"""CL-498 S9: the export of a project's reports is ONE zip: reports.json and the images, named by id only. The archived reports are in it, a
deleted report and a deleted comment are NOT, the previous values of an edit are, and an export over the size cap is refused (413), never cut.
In memory (the uploads folder is a temp dir)."""

import json
import os
import shutil
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import report_archive, report_export, reports
from crewhub_loops.timeutil import now_iso, utcnow
from crewhub_loops.uploads import store
from owner_id import OWNER_ID

HOLDER = "abcdef0123456789"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def _agent(name: str) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead")


def _body(words: str) -> dict[str, object]:
    return {
        "v": 1,
        "profile": "ticket",
        "doc": {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": words}]}],
        },
    }


def test_the_export_holds_the_live_and_archived_reports_with_their_files_and_nothing_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('lead', 'agent', 'Lead', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
        for name in ("member", "stranger"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'demo', 'DM', 'Demo', 'lead', ?, ?)",
            (now, now),
        )
    store.ensure_root(tmp_path)
    (tmp_path / "2026" / "10").mkdir(parents=True)
    (tmp_path / "2026" / "10" / "at_00000000000A").write_bytes(b"PNGDATA")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256, width, height, storage_key, created_at) VALUES"
            " ('at_00000000000A', 'lead', '../evil\nname.png', 'image/png', 7, 'x', 1, 1, '2026/10/at_00000000000A', ?)",
            (now,),
        )

    first = reports.create_report(
        db,
        None,
        "demo",
        actor_id="lead",
        title="Kept",
        summary="s",
        body=_body("hello"),
        body_text="hello",
    )
    with db.write() as conn:  # the image belongs to the first report
        conn.execute(
            "UPDATE attachments SET report_id = ? WHERE id = 'at_00000000000A'", (first["id"],)
        )
    keep = reports.create_comment(
        db, None, "demo", 1, actor_id=OWNER_ID, body=_body("a question"), body_text="a question"
    )
    gone = reports.create_comment(
        db, None, "demo", 1, actor_id=OWNER_ID, body=_body("a secret"), body_text="a secret"
    )
    (tmp_path / "2026" / "10" / "at_00000000000B").write_bytes(b"SECRETPIC")
    with (
        db.write() as conn
    ):  # an image in the comment that is deleted next: it is not exported either
        conn.execute(
            "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256, width, height, storage_key, created_at, report_id, report_comment_id)"
            f" VALUES ('at_00000000000B', '{OWNER_ID}', 'secretpic.png', 'image/png', 9, 'x', 1, 1, '2026/10/at_00000000000B', ?, ?, ?)",
            (now, first["id"], gone["id"]),
        )
        conn.execute(
            f"INSERT INTO agent_projects (agent_id, project_id, added_by, added_at) VALUES ('member', 'pr_1', '{OWNER_ID}', ?)",
            (now,),
        )
    reports.delete_comment(db, None, "demo", 1, str(gone["id"]), actor_id=OWNER_ID, is_admin=True)
    reports.update_report(
        db,
        None,
        "demo",
        1,
        actor_id="lead",
        is_admin=False,
        title="Kept 2",
        summary=None,
        body=None,
    )
    reports.create_report(
        db, None, "demo", actor_id="lead", title="Archived", summary="s", body=None
    )
    report_archive.archive_report(db, None, "demo", 2, actor_id="lead", is_admin=False)
    reports.create_report(
        db, None, "demo", actor_id="lead", title="Deleted", summary="s", body=None
    )
    reports.delete_report(db, None, "demo", 3, actor_id="lead", is_admin=False)

    path, count, size = report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)
    assert (
        count == 2
        and path.stat().st_size == size
        and path.parent == report_export.exports_dir(tmp_path)
    )  # a file in the exports folder
    with zipfile.ZipFile(path) as archive:
        names = sorted(archive.namelist())
        comment_entry = f"reports/1/comments/{keep['id']}.json"
        # one entry per report, comment and earlier version; named by id and number only, never by a title or a file name
        assert names == sorted(
            [
                "images/at_00000000000A.png",
                "manifest.json",
                "reports/1/report.json",
                "reports/1/attachments/at_00000000000A.json",
                comment_entry,
                "reports/1/revisions/1.json",
                "reports/2/report.json",
            ]
        )
        assert archive.read("images/at_00000000000A.png") == b"PNGDATA"
        manifest = json.loads(archive.read("manifest.json"))
        first_report = json.loads(archive.read("reports/1/report.json"))
        second_report = json.loads(archive.read("reports/2/report.json"))
        comment = json.loads(archive.read(comment_entry))
        revision = json.loads(archive.read("reports/1/revisions/1.json"))
        attachment = json.loads(archive.read("reports/1/attachments/at_00000000000A.json"))
        everything = b"".join(archive.read(n) for n in names if n.endswith(".json")).decode()
    path.unlink()
    assert manifest["format"] == "crewhub-reports" and manifest["project"] == {
        "slug": "demo",
        "key": "DM",
    }
    assert (
        second_report["archivedAt"] and first_report["archivedAt"] is None
    )  # the archived report is in, marked; the deleted one is not
    assert comment["id"] == keep["id"] and comment["author"]["id"] == OWNER_ID
    assert (
        "secret" not in everything
    )  # neither the deleted comment's text nor its image (bytes or file name)
    assert (
        revision["title"] == "Kept" and first_report["title"] == "Kept 2"
    )  # the previous values of the edit
    assert (
        attachment["file"] == "images/at_00000000000A.png"
    )  # one entry per file, written one row at a time
    assert (
        first_report["body"]["doc"]["content"][0]["content"][0]["text"] == "hello"
    )  # the stored envelope as it was

    # who may export: a person; an agent only when it is a member or the lead (whatever the write boundary's mode)
    for who in (_agent("member"), _agent("lead")):
        made = report_export.build_to_file(db, "demo", tmp_path, who, HOLDER)
        assert made[1] == 2
        made[0].unlink()
    with pytest.raises(ApiError) as outsider:
        report_export.build_to_file(db, "demo", tmp_path, _agent("stranger"), HOLDER)
    assert outsider.value.status == 404

    # the rows are counted the same way in both places: each kind against its own cap (1 comment + 1 revision pass at 1)
    monkeypatch.setattr(report_export, "MAX_ROWS", 1)
    again_path = report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)[0]
    again_path.unlink()

    # the caps are counted BEFORE anything is loaded: rows, and the bytes of the text and the files together; nothing is left behind
    monkeypatch.setattr(report_export, "MAX_ROWS", 0)
    with pytest.raises(ApiError) as many:
        report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)
    assert many.value.status == 413
    monkeypatch.setattr(report_export, "MAX_ROWS", 50_000)
    monkeypatch.setattr(report_export, "MAX_ZIP_BYTES", 100)  # the text alone is over it
    with pytest.raises(ApiError) as text:
        report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)
    assert text.value.status == 413
    monkeypatch.setattr(report_export, "MAX_ZIP_BYTES", 3)
    with pytest.raises(ApiError) as over:
        report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)
    assert over.value.status == 413
    assert list(report_export.exports_dir(tmp_path).iterdir()) == []

    # the running totals are checked while writing too (the preflight is skipped here): over a cap stops, deletes, refuses
    monkeypatch.setattr(report_export, "_preflight", lambda *_: None)
    monkeypatch.setattr(report_export, "MAX_ZIP_BYTES", 100)
    with pytest.raises(ApiError) as writing:
        report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)
    assert writing.value.status == 413 and list(report_export.exports_dir(tmp_path).iterdir()) == []

    # ONE export at a time per install: a lease row, held only while building, that expires and is taken over
    holder = report_export.acquire(db)
    with pytest.raises(ApiError) as busy:
        report_export.acquire(db)
    assert busy.value.status == 429
    report_export.release(db, "someone-else")  # not ours: the lease stays
    with pytest.raises(ApiError):
        report_export.acquire(db)
    report_export.release(db, holder)
    again = report_export.acquire(db)  # given back: free again
    later = utcnow() + timedelta(seconds=report_export.LEASE_SECONDS + 5)
    assert (
        report_export.acquire(db, later) != again
    )  # an expired lease (a dead request) is taken over


def test_the_sweep_spares_the_live_export_and_the_janitor_never_touches_the_folder(
    tmp_path: Path,
) -> None:
    db = Database(":memory:")
    migrate(db.conn)
    folder = report_export.exports_dir(tmp_path)
    store.ensure_root(tmp_path)
    folder.mkdir()
    old = utcnow().timestamp() - 7200

    def zip_file(name: str, age: float) -> Path:
        path = folder / name
        path.write_bytes(b"zip")
        os.utime(path, (age, age))
        return path

    dead = zip_file("deadbeefdeadbeef-aa.zip", old)  # a dead export, old
    building = zip_file(
        f"{HOLDER}-bb.zip", old
    )  # the export that holds the lease: building, even if old
    sent = zip_file("cafecafecafecafe-cc.zip", utcnow().timestamp())  # finished, being sent: young
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
            (
                report_export.LEASE_KEY,
                json.dumps({"holder": HOLDER, "until": "9999-01-01T00:00:00.000Z"}),
                now_iso(),
            ),
        )
    assert (
        store.sweep_tmp(tmp_path, older_than=0) == 0
    )  # the store's own sweep removes files, never this folder
    assert report_export.sweep_stale(db, tmp_path) == 1
    assert not dead.exists() and building.exists() and sent.exists()


def test_an_exports_folder_that_is_a_link_is_refused_and_the_sweep_touches_only_regular_files(
    tmp_path: Path,
) -> None:
    db = Database(":memory:")
    migrate(db.conn)
    store.ensure_root(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "old.zip").write_bytes(b"not ours to remove")
    os.utime(elsewhere / "old.zip", (1, 1))
    link = report_export.exports_dir(tmp_path)
    link.symlink_to(
        elsewhere, target_is_directory=True
    )  # the store's `exports` is a link out of the store
    with pytest.raises(ApiError) as refused:
        report_export.build_to_file(db, "demo", tmp_path, OWNER, HOLDER)
    assert refused.value.status in (
        404,
        503,
    )  # 404: no such project yet; the folder is judged before any file is made
    with pytest.raises(ApiError) as sweep:
        report_export.sweep_stale(db, tmp_path)
    assert (
        sweep.value.status == 503
        and (elsewhere / "old.zip").exists()
        and list(elsewhere.iterdir()) == [elsewhere / "old.zip"]
    )
    link.unlink()

    folder = report_export.exports_dir(
        tmp_path
    )  # a real folder: a nested folder and a link inside it are never touched
    folder.mkdir()
    (folder / "nested").mkdir()
    (folder / "pointer.zip").symlink_to(elsewhere / "old.zip")
    os.utime(folder / "nested", (1, 1))
    assert report_export.sweep_stale(db, tmp_path) == 0
    assert (
        (folder / "nested").is_dir()
        and (folder / "pointer.zip").is_symlink()
        and (elsewhere / "old.zip").exists()
    )


def test_an_exports_folder_whose_real_path_leaves_the_store_is_refused(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    outside = tmp_path / "outside"
    outside.mkdir()
    store.ensure_root(store_root)
    tmp_dir = report_export.exports_dir(store_root).parent
    if tmp_dir.exists() and not tmp_dir.is_symlink():
        shutil.rmtree(tmp_dir)
    tmp_dir.symlink_to(outside, target_is_directory=True)  # `.tmp` itself is the link
    with pytest.raises(ApiError) as refused:
        report_export._open_exports_dir(store_root, create=True)
    assert refused.value.status == 503 and list(outside.iterdir()) == []


def test_without_directory_descriptors_the_same_checks_run_path_based(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "supports_dir_fd", set())  # the Windows case
    store.ensure_root(tmp_path)
    folder = report_export._open_exports_dir(tmp_path, create=True)
    assert folder is not None and folder.fd is None
    fd = folder.create("a-1.zip")
    os.close(fd)
    with pytest.raises(FileExistsError):
        folder.create("a-1.zip")
    (folder.path / "nested").mkdir()
    os.utime(folder.path / "a-1.zip", (1, 1))
    os.utime(folder.path / "nested", (1, 1))
    db = Database(":memory:")
    migrate(db.conn)
    assert report_export.sweep_stale(db, tmp_path) == 1
    assert (folder.path / "nested").is_dir() and not (folder.path / "a-1.zip").exists()
