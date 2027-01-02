"""CL-931: putting an older backup back never costs attachments (in memory, a throwaway folder)."""

import logging
import os
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.uploads import janitor, limits, store
from world_db import migrated

OLD = "2026-12-01T00:00:00.000Z"
TODAY = date(2026, 12, 22)


class World:
    """One uploads folder and the databases that are put beside it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        store.ensure_root(root)

    def file(self, n: int, *, hours: float = 48, month: str = "2026/12") -> str:
        key = f"{month}/at_{n:012d}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key)
        os.utime(path, (time.time() - hours * 3600,) * 2)
        return key

    def database(self, *bound: str, drafts: tuple[str, ...] = (), new: bool = False) -> Database:
        """One of long ago that knows at least one file. `new`: made just now, and it knows none."""
        db = Database(":memory:")
        migrated(db)
        if not (new or bound or drafts):
            bound = ("2026/12/at_elsewhere00",)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('ada','user','Ada',?)",
                (OLD,),
            )
            if not new:
                conn.execute("UPDATE principals SET created_at = ? WHERE id = 'system'", (OLD,))
            for key in (*bound, *drafts):
                conn.execute(
                    "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256,"
                    " storage_key, created_at, bound_at) VALUES (?,'ada','f','text/plain',1,'',?,?,?)",
                    (key[8:], key, OLD, None if key in drafts else OLD),
                )
        return db

    def start(self, db: Database) -> None:
        """The clean-up of a server start (without its thread)."""
        janitor.Janitor(db, self.root)._run_once(startup=True)

    def there(self, key: str) -> bool:
        path = self.root / key
        return path.is_file() and path.read_text() == key

    def aside(self) -> dict[str, date]:
        return {key: day for day, key, _ in store.iter_aside(self.root)}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog) -> World:
    caplog.set_level(logging.INFO, logger=janitor.__name__)
    on_day(monkeypatch, TODAY)
    return World(tmp_path / "uploads")


def delete(db: Database, *keys: str) -> None:
    """What a person does: the row stays and says so."""
    with db.write() as conn:
        for key in keys:
            conn.execute("UPDATE attachments SET deleted_at = ? WHERE storage_key = ?", (OLD, key))


def on_day(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    now = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    monkeypatch.setattr(janitor, "utcnow", lambda: now)


def test_attachments_survive_an_older_database_and_come_back_with_the_newer_one(
    world: World, caplog
) -> None:
    before, draft_then, after = world.file(1), world.file(2), world.file(3)
    # At the backup the second one was still a draft; it was put on a ticket afterwards.
    older = world.database(before, drafts=(draft_then,))
    newer = world.database(before, draft_then, after)

    world.start(older)
    assert world.there(before)
    assert world.aside() == {draft_then: TODAY, after: TODAY}
    assert "moved 1 files the database does not know" in caplog.text
    assert "moved 1 unsent files" in caplog.text

    world.start(newer)
    assert all(map(world.there, (before, draft_then, after)))
    assert not world.aside() and not list(store.aside_dir(world.root).iterdir())
    assert "2 files came back" in caplog.text


def test_a_file_set_aside_goes_after_thirty_days_unless_the_database_knows_it(
    world: World, monkeypatch, caplog
) -> None:
    lost, known = world.file(1), world.file(2)
    world.start(world.database())
    server = janitor.Janitor(world.database(), world.root)
    on_day(monkeypatch, TODAY + timedelta(days=30))
    for _ in range(3):
        server._run_once()
    assert set(world.aside()) == {lost, known}
    on_day(monkeypatch, TODAY + timedelta(days=31))
    server = janitor.Janitor(world.database(known), world.root)
    server._run_once(startup=True)
    assert world.there(known) and set(world.aside()) == {lost}
    server._run_once()
    assert not world.aside() and not world.there(lost)
    assert "removed 1 files that were in" in caplog.text


def test_many_unknown_files_stop_the_clean_up_until_a_person_lets_it_go_on(
    world: World, monkeypatch, caplog
) -> None:
    earlier = world.file(99)
    world.start(world.database())
    on_day(monkeypatch, TODAY + timedelta(days=40))
    draft, removed = world.file(98), world.file(97)
    # Most are new: they would otherwise pass one by one as they get a day old.
    unknown = [world.file(n, hours=48 if n < 3 else 2) for n in range(11)]
    older = world.database(removed, drafts=(draft,))
    delete(older, removed)
    server = janitor.Janitor(older, world.root)
    for _ in range(3):
        server._run_once()
    assert all(map(world.there, (*unknown, draft))) and set(world.aside()) == {earlier}
    assert not world.there(removed)  # a person deleted it: that goes on
    let_go = store.aside_dir(world.root) / "LET-GO"
    stops = [r.getMessage() for r in caplog.records if "STOPPED" in r.message]
    assert len(stops) == 1 and "11 uploaded files" in stops[0] and str(let_go) in stops[0]
    server._held_told -= limits.HELD_AGAIN_SECONDS  # a week later
    server._run_once()
    server._run_once()
    assert caplog.text.count("STOPPED") == 2

    let_go.touch()
    server._run_once()
    assert set(world.aside()) == {earlier, *unknown, draft} and not let_go.exists()
    server._run_once()
    assert set(world.aside()) == {*unknown, draft}


@pytest.mark.parametrize("many", [1, 5, 10])
def test_a_database_that_knows_no_file_at_all_never_costs_one(
    world: World, monkeypatch, caplog, many: int
) -> None:
    """CL-962: the database was gone and the start made a new one. With ten files or fewer they were
    set aside at once and removed after thirty days."""
    files = [world.file(n) for n in range(many)]
    server = janitor.Janitor(world.database(new=True), world.root)
    for days in (0, 1, 31, 32, 60, 61):
        on_day(monkeypatch, TODAY + timedelta(days=days))
        server._run_once(startup=days == 0)
    assert all(map(world.there, files)) and not world.aside()
    assert caplog.text.count("STOPPED") == 1
    assert f"knows no uploaded file at all, and there are {many} (" in caplog.text


def test_files_older_than_the_database_stay_also_when_it_knows_newer_ones(
    world: World, monkeypatch, caplog
) -> None:
    earlier, lost = world.file(1), world.file(2)
    world.start(world.database())
    lost_too, new = world.file(3), world.file(4, hours=0)
    db = world.database(new, new=True)
    with db.write() as conn:
        born = f"{date.today()}T00:00:00.000Z"
        conn.execute("UPDATE principals SET created_at = ? WHERE id = 'system'", (born,))
    server = janitor.Janitor(db, world.root)
    for days in (40, 41):
        on_day(monkeypatch, TODAY + timedelta(days=days))
        server._run_once()
    assert set(world.aside()) == {earlier, lost} and world.there(lost_too) and world.there(new)
    assert "3 uploaded files" in caplog.text and "older than the database" in caplog.text

    (store.aside_dir(world.root) / "LET-GO").touch()  # a person says that they may go
    server._run_once()
    moved = TODAY + timedelta(days=41)  # the thirty days begin now, also for the first two
    assert world.aside() == dict.fromkeys((earlier, lost, lost_too), moved)
    on_day(monkeypatch, moved + timedelta(days=31))
    server._run_once()
    server._run_once()
    assert not world.aside() and world.there(new) and caplog.text.count("STOPPED") == 1


def test_files_that_an_earlier_version_put_aside_beside_a_new_database_stay(
    world: World, monkeypatch, caplog
) -> None:
    lost = [world.file(n) for n in range(5)]
    for key in lost:  # after the new database was made, so the day of the move says nothing
        store.set_aside(world.root, key, TODAY + timedelta(days=5))
    server = janitor.Janitor(world.database(new=True), world.root)
    for days in (40, 41):
        on_day(monkeypatch, TODAY + timedelta(days=days))
        server._run_once()
    assert set(world.aside()) == set(lost) and caplog.text.count("STOPPED") == 1


def test_files_copied_back_with_a_new_time_are_known_by_the_month_of_their_upload(
    world: World, monkeypatch, caplog
) -> None:
    lost = [world.file(n, hours=30, month="2026/11") for n in range(5)]
    db = world.database(world.file(9, hours=0), new=True)
    with db.write() as conn:  # made before the files were copied back
        conn.execute("UPDATE principals SET created_at = ? WHERE id = 'system'", (OLD,))
    server = janitor.Janitor(db, world.root)
    for days in (0, 31, 32):
        on_day(monkeypatch, TODAY + timedelta(days=days))
        server._run_once()
    assert all(map(world.there, lost)) and caplog.text.count("STOPPED") == 1


def test_a_let_go_that_was_cut_off_starts_no_days_that_are_over(world: World, monkeypatch) -> None:
    long_ago, today = world.file(1), world.file(2)
    store.set_aside(world.root, long_ago, TODAY - timedelta(days=40))
    store.set_aside(world.root, today, TODAY)
    server = janitor.Janitor(world.database(new=True), world.root)
    let_go = store.aside_dir(world.root) / "LET-GO"
    let_go.touch()
    with monkeypatch.context() as cut:
        cut.setattr(store, "set_aside_anew", Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            server._run_once()
    let_go.unlink()
    server._run_once()
    server._run_once()
    assert set(world.aside()) == {long_ago, today}

    let_go.touch()
    server._run_once()
    assert world.aside() == {long_ago: TODAY, today: TODAY}
    on_day(monkeypatch, TODAY + timedelta(days=31))
    server._run_once()
    server._run_once()
    assert not world.aside()


def test_a_first_upload_in_flight_is_no_alarm(world: World, caplog) -> None:
    db = world.database(new=True)
    # Its month is read after the database was made, so it is never an earlier one.
    first = world.file(1, hours=-0.01, month=f"{datetime.now(UTC):%Y/%m}")
    janitor.Janitor(db, world.root)._run_once()
    assert world.there(first) and "STOPPED" not in caplog.text


def test_a_let_go_that_was_not_needed_never_counts_for_a_later_restore(world: World) -> None:
    store.ensure_aside(world.root)
    let_go = store.aside_dir(world.root) / "LET-GO"
    let_go.touch()
    world.start(world.database())
    assert not let_go.exists()


def test_ordinary_drafts_uploads_in_flight_and_deleted_files_keep_their_rules(world: World) -> None:
    drafts = tuple(world.file(n) for n in range(20))  # many abandoned drafts are no alarm
    in_flight = world.file(50, hours=0)
    removed = [world.file(60), world.file(61)]
    db = world.database(*removed, drafts=drafts)
    delete(db, *removed)
    store.set_aside(world.root, removed[1], TODAY)
    world.start(db)
    assert set(world.aside()) == set(drafts) and world.there(in_flight)
    assert not any(map(world.there, removed))
    left = db.query_one("SELECT COUNT(*) AS n FROM attachments WHERE deleted_at IS NULL")
    assert left is not None and left["n"] == 0


def test_a_clock_that_is_wrong_for_one_round_removes_nothing(world: World, monkeypatch) -> None:
    lost = world.file(1)
    world.start(world.database())
    server = janitor.Janitor(world.database(), world.root)
    for days in (400, 0, 400, 0):  # at the start, and a jump later
        on_day(monkeypatch, TODAY + timedelta(days=days))
        server._run_once(startup=days == 400)
        assert set(world.aside()) == {lost}


def test_a_known_file_that_cannot_come_back_is_never_removed_for_its_age(
    world: World, monkeypatch
) -> None:
    known = world.file(1)
    world.start(world.database())
    on_day(monkeypatch, TODAY + timedelta(days=99))
    server = janitor.Janitor(world.database(known), world.root)
    with monkeypatch.context() as full:
        full.setattr(store.os, "rename", Mock(side_effect=OSError(28, "No space left")))
        for _ in range(3):
            server._run_once()
    assert set(world.aside()) == {known}
    server._run_once()
    assert world.there(known)


def test_a_draft_that_a_person_deleted_is_never_set_aside(world: World, monkeypatch) -> None:
    left, gone, lost = world.file(1), world.file(2), world.file(3)
    for key in (gone, lost):
        (world.root / key).unlink()
    db = world.database(drafts=(left, gone, lost))
    delete(db, left, gone)
    with monkeypatch.context() as open_elsewhere:
        open_elsewhere.setattr(store, "discard", Mock(side_effect=PermissionError(13, "In use")))
        world.start(db)
    assert world.there(left) and not world.aside()
    world.start(db)
    assert not world.there(left) and not store.aside_dir(world.root).exists()
    assert not db.query("SELECT id FROM attachments")


def test_damaged_rows_never_cost_a_file(world: World) -> None:
    outside = world.root.parent / "outside"
    outside.write_text("not an upload")
    twice, lost = world.file(1), world.file(2)
    db = world.database(twice, drafts=("../outside", "../outside/."))
    delete(db, "../outside")
    with db.write() as conn:  # a second row for the same file, deleted and later in the table
        conn.execute(
            "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256, storage_key,"
            " created_at, bound_at, deleted_at) VALUES ('at_z','ada','f','t',1,'',?,?,?,?)",
            (twice, OLD, OLD, OLD),
        )
    world.start(db)
    assert outside.exists() and world.there(twice)
    assert set(world.aside()) == {lost}  # the round goes on after such a row


def test_a_round_that_fails_does_not_count_as_one_of_the_two(world: World, monkeypatch) -> None:
    lost = world.file(1)
    world.start(world.database())
    server = janitor.Janitor(world.database(), world.root)
    on_day(monkeypatch, TODAY + timedelta(days=99))
    server._run_once()
    with monkeypatch.context() as broken:
        broken.setattr(store, "iter_stored", Mock(side_effect=RuntimeError))
        server._run_once()
    server._run_once()
    assert set(world.aside()) == {lost}


def test_drafts_that_cannot_be_moved_stay_drafts_and_are_no_alarm(
    world: World, monkeypatch, caplog
) -> None:
    drafts = tuple(world.file(n) for n in range(12))
    server = janitor.Janitor(world.database(drafts=drafts), world.root)
    with monkeypatch.context() as full:
        full.setattr(store.os, "rename", Mock(side_effect=OSError(28, "No space left")))
        server._run_once()
        server._run_once()
    assert all(map(world.there, drafts)) and "STOPPED" not in caplog.text
    server._run_once()
    assert set(world.aside()) == set(drafts)


def test_a_file_that_comes_back_never_replaces_one_that_is_there(world: World, caplog) -> None:
    key = world.file(1)
    world.start(world.database())
    (world.root / key).parent.mkdir(parents=True, exist_ok=True)
    (world.root / key).write_text("already here")
    server = janitor.Janitor(world.database(key), world.root)
    server._run_once()
    server._run_once()
    assert (world.root / key).read_text() == "already here" and set(world.aside()) == {key}
    assert caplog.text.count("a file with that name is there already") == 1


@pytest.mark.parametrize("error", [OSError(28, "No space left"), OSError(18, "Cross-device link")])
def test_a_move_that_fails_leaves_the_file_where_it_is(
    world: World, monkeypatch, caplog, error: OSError
) -> None:
    unknown, draft = world.file(1), world.file(2)

    def refuse(*_: object) -> None:
        raise error

    monkeypatch.setattr(store.os, "rename", refuse)
    world.start(world.database(drafts=(draft,)))
    assert world.there(unknown) and world.there(draft) and not world.aside()
    assert "2 files could not be moved" in caplog.text and str(error.strerror) in caplog.text


def test_the_limits_are_the_documented_ones() -> None:
    assert (limits.ASIDE_DAYS, limits.MAX_UNKNOWN_FILES) == (30, 10)
