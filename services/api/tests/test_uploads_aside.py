"""CL-931: putting an older backup back never costs attachments (in memory, a throwaway folder)."""

import logging
import os
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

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

    def file(self, n: int, *, hours: float = 48) -> str:
        key = f"2026/12/at_{n:012d}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key)
        os.utime(path, (time.time() - hours * 3600,) * 2)
        return key

    def database(self, *bound: str, drafts: tuple[str, ...] = ()) -> Database:
        db = Database(":memory:")
        migrated(db)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('ada','user','Ada',?)",
                (OLD,),
            )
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
    assert "moved 2 files" in caplog.text

    world.start(newer)
    assert all(map(world.there, (before, draft_then, after)))
    assert not world.aside() and not list(store.aside_dir(world.root).iterdir())
    assert "2 files came back" in caplog.text


def test_a_file_set_aside_goes_after_thirty_days_unless_the_database_knows_it(
    world: World, monkeypatch, caplog
) -> None:
    lost, known = world.file(1), world.file(2)
    world.start(world.database())
    on_day(monkeypatch, TODAY + timedelta(days=30))
    world.start(world.database())
    assert set(world.aside()) == {lost, known}
    on_day(monkeypatch, TODAY + timedelta(days=31))
    world.start(world.database(known))
    assert world.there(known) and not world.aside() and not world.there(lost)
    assert "removed 1 files that were in" in caplog.text


def test_many_unknown_files_stop_the_clean_up_until_a_person_lets_it_go_on(
    world: World, monkeypatch, caplog
) -> None:
    earlier = world.file(99)
    world.start(world.database())
    on_day(monkeypatch, TODAY + timedelta(days=40))
    draft = world.file(98)
    # Most are new: they would otherwise pass one by one as they get a day old.
    unknown = [world.file(n, hours=48 if n < 3 else 2) for n in range(11)]
    older = world.database(drafts=(draft,))
    server = janitor.Janitor(older, world.root)
    for _ in range(3):
        server._run_once()
    assert all(map(world.there, (*unknown, draft))) and set(world.aside()) == {earlier}
    let_go = store.aside_dir(world.root) / "LET-GO"
    stops = [r.getMessage() for r in caplog.records if "STOPPED" in r.message]
    assert len(stops) == 1 and "11 uploaded files" in stops[0] and str(let_go) in stops[0]

    let_go.touch()
    server._run_once()
    assert set(world.aside()) == {*unknown, draft} and not let_go.exists()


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
    with db.write() as conn:
        conn.execute("UPDATE attachments SET deleted_at = ? WHERE bound_at IS NOT NULL", (OLD,))
    store.set_aside(world.root, removed[1], TODAY)
    world.start(db)
    assert set(world.aside()) == set(drafts) and world.there(in_flight)
    assert not any(map(world.there, removed))
    left = db.query_one("SELECT COUNT(*) AS n FROM attachments WHERE deleted_at IS NULL")
    assert left is not None and left["n"] == 0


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
