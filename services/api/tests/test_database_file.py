"""CL-964: the file of the database goes away while crewhub runs. The admins hear it, and a copy of
what is still open is made, over nothing."""

import asyncio
import errno
import hashlib
import os
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from crewhub_loops import checked_copy, database_file
from crewhub_loops.api import main
from crewhub_loops.auth import service as auth
from crewhub_loops.database_file import DatabaseFile
from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from shared_app import served, shared_app


@pytest.fixture
def world(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    db = Database(state / "crewhub.db")
    with db.write() as conn:
        conn.execute("CREATE TABLE work (what TEXT)")
        conn.execute("INSERT INTO work VALUES ('before')")
    yield state, db, DatabaseFile(db, state, tmp_path / "home")
    db.close()


def look(file: DatabaseFile, times: int = 2):
    for _ in range(times):
        file.tick()
    return file.lost


def work_in(folder: str | None) -> list[str]:
    copy = Path(str(folder)) / "crewhub.db"
    total = hashlib.sha256(copy.read_bytes()).hexdigest()
    assert (copy.parent / "SHA256SUMS").read_text() == f"{total}  crewhub.db\n"
    with sqlite3.connect(copy) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return [row[0] for row in conn.execute("SELECT what FROM work ORDER BY rowid")]


def remove(path: Path) -> None:
    path.unlink()


def move(path: Path) -> None:
    path.rename(path.with_name("elsewhere.db"))


def move_all(path: Path) -> None:
    aside = path.parent / "set-aside"
    aside.mkdir()
    for part in sorted(path.parent.glob("crewhub.db*")):
        part.rename(aside / part.name)


def replace(path: Path) -> None:
    other = path.with_name("other.db")
    with sqlite3.connect(other) as conn:
        conn.execute("CREATE TABLE strange (what TEXT)")
    conn.close()
    other.replace(path)


@pytest.mark.parametrize(
    ("happens", "kind"),
    [(remove, "gone"), (move, "gone"), (move_all, "gone"), (replace, "replaced")],
)
def test_everything_that_is_open_is_saved(world, happens, kind) -> None:
    state, db, file = world
    assert look(file) is None
    happens(state / "crewhub.db")
    there = {p: p.read_bytes() for p in state.rglob("*") if p.is_file() and p.suffix == ".db"}
    with db.write() as conn:
        conn.execute("INSERT INTO work VALUES ('after')")
    assert look(file, 1) is None  # one look can fall in the middle of a rename
    lost = look(file, 1)
    assert (lost.kind, lost.damaged, lost.failed) == (kind, False, None)
    assert work_in(lost.folder) == ["before", "after"]
    assert (Path(lost.folder).stat().st_mode & 0o777, Path(lost.folder).parent) == (0o700, state)
    assert all(path.read_bytes() == held for path, held in there.items())


def test_it_is_quiet_while_the_file_is_ours(world) -> None:
    state, db, file = world
    db.checkpoint_on_start()
    path = state / "crewhub.db"
    path.touch()
    look(file, 1)
    path.rename(state / "x")
    look(file, 1)
    (state / "x").rename(path)  # renamed and back, between two looks
    assert look(file, 3) is None
    assert list(state.glob("crewhub-rescued-*")) == []
    path.rename(state / "x")
    assert look(file).kind == "gone"
    (state / "x").rename(path)
    assert look(file, 1) is None  # put back: the notice goes, the copy stays
    assert len(list(state.glob("crewhub-rescued-*"))) == 1


def test_what_cannot_be_told_is_no_alarm(world, monkeypatch) -> None:
    _, _, file = world

    def refused(_: str):
        raise PermissionError

    monkeypatch.setattr(database_file, "file_id", refused)
    assert look(file, 3) is None


def test_a_full_disk_is_said_and_another_place_is_tried(world, tmp_path, monkeypatch) -> None:
    state, _, file = world
    (state / "crewhub.db").unlink()
    real = checked_copy.copy

    def full(database: Path, final: Path, **how):
        if final.is_relative_to(state):
            raise OSError(errno.ENOSPC, "full")
        return real(database, final, **how)

    monkeypatch.setattr(checked_copy, "copy", full)
    lost = look(file)
    assert (lost.folder, lost.failed) == (None, "full")
    assert list(state.glob("crewhub-rescued-*")) == []  # no empty folder that looks like a copy
    (tmp_path / "home").mkdir()
    assert look(file).folder is None  # not at every look
    file._next_copy = 0.0
    lost = look(file, 1)
    assert Path(lost.folder).parent == tmp_path / "home" and lost.failed is None
    assert work_in(lost.folder) == ["before"]


def test_the_folder_of_the_data_is_gone_too(world, tmp_path) -> None:
    state, _, file = world
    state.rename(tmp_path / "unplugged")
    assert look(file).failed == "failed"
    assert not state.exists()  # nothing is made where the disk was
    (tmp_path / "home").mkdir()
    file._next_copy = 0.0
    assert work_in(look(file, 1).folder) == ["before"]


def next_copy(file: DatabaseFile, monkeypatch, n: int) -> str:
    monkeypatch.setattr(database_file.time, "monotonic", lambda: 10_000.0 * (n + 1))
    clock = database_file.utcnow()
    monkeypatch.setattr(database_file, "utcnow", lambda: clock.replace(year=2030 + n))
    return look(file).folder


def test_newer_copies_follow_and_the_newest_two_stay(world, monkeypatch) -> None:
    state, db, file = world
    (state / "crewhub.db").unlink()
    made = []
    for n in range(4):
        with db.write() as conn:
            conn.execute("INSERT INTO work VALUES (?)", (str(n),))
        made.append(next_copy(file, monkeypatch, n))
    assert sorted(map(str, state.glob("crewhub-rescued-*"))) == made[-2:]
    assert work_in(made[-1]) == ["before", "0", "1", "2", "3"]


def test_damaged_copies_do_not_pile_up_and_no_good_one_goes_for_them(world, monkeypatch) -> None:
    state, _, file = world
    (state / "crewhub.db").unlink()
    good = [next_copy(file, monkeypatch, n) for n in (0, 1)]
    monkeypatch.setattr(checked_copy, "is_whole", lambda _: False)
    damaged = [next_copy(file, monkeypatch, n) for n in range(2, 7)]
    assert file.lost.damaged
    assert sorted(map(str, state.glob("crewhub-rescued-*"))) == good + damaged[-2:]
    assert [work_in(folder) for folder in good] == [["before"], ["before"]]


def test_a_copy_that_somebody_moved_stays_also_behind_a_link(world, tmp_path, monkeypatch) -> None:
    state, _, file = world
    (state / "crewhub.db").unlink()
    first = Path(next_copy(file, monkeypatch, 0))
    safe = tmp_path / "safe"
    first.rename(safe)
    first.symlink_to(safe)
    for n in range(1, 4):
        next_copy(file, monkeypatch, n)
    assert work_in(str(safe)) == ["before"] and first.is_symlink()


def test_a_copy_that_cannot_fit_is_not_begun(world, monkeypatch) -> None:
    state, _, file = world
    (state / "crewhub.db").unlink()
    monkeypatch.setattr(database_file.shutil, "disk_usage", lambda _: Mock(free=4095))
    monkeypatch.setattr(checked_copy, "copy", Mock(side_effect=AssertionError))
    assert look(file).failed == "full"


def test_the_empty_folder_of_a_disk_that_went_away_is_not_filled(world, monkeypatch) -> None:
    state, _, file = world
    (state / "crewhub.db").unlink()
    monkeypatch.setitem(file._disks, state, -1)
    assert look(file).failed == "failed"
    assert list(state.glob("crewhub-rescued-*")) == []


def test_a_name_that_is_taken_is_never_written_over(world, monkeypatch) -> None:
    state, _, file = world
    now = database_file.utcnow()
    monkeypatch.setattr(database_file, "utcnow", lambda: now)
    taken = state / f"crewhub-rescued-{now.strftime('%Y%m%d-%H%M%S')}"
    taken.mkdir()
    (taken / "crewhub.db").write_text("mine")
    os.unlink(state / "crewhub.db")
    assert look(file).failed == "failed"
    assert (taken / "crewhub.db").read_text() == "mine"


def test_the_running_server_tells_an_admin_and_nobody_else(
    real_door, monkeypatch, tmp_path
) -> None:
    async def a_few_beats() -> None:
        timer = asyncio.ensure_future(main._database_file_timer(app.state.chl))
        for _ in range(500):
            await asyncio.sleep(0.001)
            if file.lost is not None and file.lost.folder:
                break
        timer.cancel()

    monkeypatch.setattr(main, "LOOK_S", 0.0)
    for app in shared_app(real_door, monkeypatch):
        with served(app) as http:
            file = app.state.chl.services["database_file"]
            with app.state.chl.db.write() as conn:
                conn.execute(
                    "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at,"
                    " expires_at) VALUES (?, ?, ?, ?, '2999-01-01T00:00:00Z')",
                    (auth.token_hash("t"), OWNER_ID, now_iso(), now_iso()),
                )
            admin = {"cookie": f"{auth.SESSION_COOKIE}=t"}
            assert "databaseFile" not in http.get("/api/health", headers=admin).json()
            monkeypatch.setattr(file, "_places", (tmp_path,))
            monkeypatch.setattr(file, "_ours", (0, 0))  # as if another file stood there
            http.portal.call(a_few_beats)
            said = http.get("/api/health", headers=admin).json()
            assert said["ok"] is True  # a restart would lose what is still open
            assert said["databaseFile"]["kind"] in ("gone", "replaced")
            assert Path(said["databaseFile"]["folder"]).parent == tmp_path
            assert "databaseFile" not in http.get("/api/health").json()
