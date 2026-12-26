"""CL-926: something will migrate, so the database is copied first, checked, and never by halves.

The databases are tiny files: the copy and its lock are about files."""

import asyncio
import logging
import os
import re
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing, suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from conftest import settled_template
from crewhub_loops import backup_gate, checked_copy, migration_copy, owner_lock, serve
from crewhub_loops.db import migrate as runner
from crewhub_loops.migration_copy import BackupGateRefused
from crewhub_loops.plugins import check, migration_trial
from crewhub_loops.plugins.migrations import checksum
from crewhub_loops.settings import Settings
from test_plugin_left_out import add


@pytest.fixture
def old(tmp_path: Path) -> tuple[Settings, Path]:
    """A database at version 1 with a row, and the migrations of version 2."""
    steps, state = tmp_path / "steps", tmp_path / "state"
    steps.mkdir()
    state.mkdir(mode=0o700)
    (steps / "001_a.sql").write_text("CREATE TABLE a (x UNIQUE);")
    settings = Settings(state_dir=state, db_path=state / "crewhub.db", plugins_dir=tmp_path / "p")
    with sqlite3.connect(settings.db_path, isolation_level=None) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        backup_gate.migrate(conn, settings, steps)  # a new database: nothing to copy
        conn.execute("INSERT INTO a VALUES ('mine')")
    conn.close()
    assert not (state / "backup").exists()
    (steps / "002_b.sql").write_text("CREATE TABLE b (x);")
    return settings, steps


def upgrade(settings: Settings, steps: Path, *, damaged_ok: bool = False) -> int:
    conn = sqlite3.connect(settings.db_path, isolation_level=None)
    try:
        return backup_gate.migrate(conn, settings, steps, damaged_ok=damaged_ok)
    finally:
        conn.close()


def copies(settings: Settings) -> list[str]:
    folder = settings.state_dir / "backup"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def damage(database: Path) -> None:
    """Two rows of the index change places with nothing: the table no longer agrees with it."""
    conn = sqlite3.connect(database, isolation_level=None)
    root = conn.execute("SELECT rootpage FROM sqlite_master WHERE type = 'index'").fetchone()[0]
    size = conn.execute("PRAGMA page_size").fetchone()[0]
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    data = bytearray(database.read_bytes())
    at = data.rindex(b"mine", (root - 1) * size, root * size)
    data[at : at + 4] = b"ours"
    database.write_bytes(data)


def test_the_copy_is_whole_and_nobody_writes_between_it_and_the_migration(
    old: tuple[Settings, Path], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)  # with Docker somebody sees only "starting" for minutes
    settings, steps = old
    make = migration_copy.make

    def and_then_somebody_writes(*args: object) -> Path:
        made = make(*args)  # type: ignore[arg-type]
        other = sqlite3.connect(settings.db_path, timeout=0)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO a VALUES ('late')")
        other.close()
        return made

    monkeypatch.setattr(backup_gate, "make", and_then_somebody_writes)
    assert upgrade(settings, steps) == 2
    (name,) = copies(settings)
    assert name.startswith("before-1-migration-1-to-2-")
    assert "copying the database first, 0.0 MB; this can take minutes" in caplog.text
    assert "the database is copied and checked in 0 s: " in caplog.text
    copy = settings.state_dir / "backup" / name
    assert copy.stat().st_mode & 0o777 == 0o600
    conn = sqlite3.connect(copy)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert conn.execute("SELECT x FROM a").fetchall() == [("mine",)]
    conn.close()
    assert upgrade(settings, steps) == 2 and copies(settings) == [name]  # nothing to do, no copy


def test_an_install_that_makes_its_own_backup_gets_no_second_one(
    old: tuple[Settings, Path],
) -> None:
    settings, steps = old
    assert upgrade(settings.model_copy(update={"migration_copy": "off"}), steps) == 2
    assert copies(settings) == []


def test_half_a_copy_never_stays_and_takes_no_older_one_along(
    old: tuple[Settings, Path], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings, steps = old
    folder = settings.state_dir / "backup"
    folder.mkdir()
    for name in ("before-1-migration-1-to-2-20250101T000000Z.db", "crewhub-20250101T000000Z.db"):
        (folder / name).touch()  # (an empty file: its state cannot be known, so it always stays)
    (folder / "kept-1-before-1-migration-0-to-1-20240101T000000Z.db").touch()
    (folder / "damaged-before-7-migration-7-to-8-20240101T000000Z.db").touch()
    half = folder / checked_copy.TMP
    half.write_text("a stop left this")

    def full(_path: Path) -> None:
        raise OSError(28, "No space left on device")

    before = copies(settings)
    with monkeypatch.context() as broken, pytest.raises(OSError, match="No space"):
        broken.setattr(checked_copy, "_to_disk", full)
        upgrade(settings, steps)
    before.remove(half.name)
    assert copies(settings) == before  # nothing of it left, nothing old removed
    assert upgrade(settings, steps) == 2
    assert set(before) < set(copies(settings)) and len(copies(settings)) == len(before) + 1


def test_without_room_nothing_changes_and_room_is_all_it_takes(
    old: tuple[Settings, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, steps = old
    wal = settings.db_path.with_name("crewhub.db-wal")
    wal.write_bytes(b"")
    data = settings.db_path.stat().st_size
    usage = type("Usage", (), {"free": 2 * data + migration_copy.MARGIN - 1})
    monkeypatch.setattr(migration_copy.shutil, "disk_usage", lambda _path: usage)
    with pytest.raises(BackupGateRefused, match=r"\d+ MB needed, \d+ MB free.*The way back"):
        upgrade(settings, steps)
    assert copies(settings) == []
    usage.free += 1
    half = settings.state_dir / "backup" / checked_copy.TMP  # it would take the room it needs
    half.touch()
    room = migration_copy.refuse_without_room
    monkeypatch.setattr(
        migration_copy,
        "refuse_without_room",
        lambda *a, **k: (
            (room(*a, **k), pytest.fail("half a copy")) if half.exists() else room(*a, **k)
        ),
    )
    assert upgrade(settings, steps) == 2
    # the installer asks for its own build too, and counts the write-ahead log
    wal.write_bytes(b"x" * 100)
    usage.free = 2 * (settings.db_path.stat().st_size + 100) + migration_copy.MARGIN
    migration_copy.refuse_without_room(settings.db_path, settings.state_dir)
    with pytest.raises(BackupGateRefused, match="Nothing was changed"):
        migration_copy.refuse_without_room(settings.db_path, settings.state_dir, extra=1)


def test_old_damage_is_said_and_migrated_only_when_somebody_says_so(
    old: tuple[Settings, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, steps = old
    damage(settings.db_path)
    before = settings.db_path.read_bytes()
    with pytest.raises(BackupGateRefused) as said:
        upgrade(settings, steps)
    for words in ("damaged already", "Nothing was changed", "The way back", "--migrate-damaged"):
        assert words in str(said.value)
    assert "docs/compose.md" in str(said.value) and "The risk: " in str(said.value)
    assert settings.db_path.read_bytes() == before and copies(settings) == []
    # a bad copy of a good database is another story: no word that helps
    answers = iter([False, True])
    with monkeypatch.context() as odd, pytest.raises(BackupGateRefused) as other:
        odd.setattr(checked_copy, "is_whole", lambda _conn: next(answers))
        upgrade(settings, steps, damaged_ok=True)
    assert "itself is" in str(other.value) and "--migrate-damaged" not in str(other.value)
    assert upgrade(settings, steps, damaged_ok=True) == 2
    (name,) = copies(settings)
    assert name.startswith("damaged-before-1-migration-1-to-2-")


@pytest.fixture
def current(tmp_path: Path) -> Settings:
    """A database of this version, and a plugin with tables that brings a second migration."""
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    settings = Settings(state_dir=state, db_path=state / "crewhub.db", plugins_dir=tmp_path / "p")
    add(settings.plugins_dir, "notes")
    first = settings.plugins_dir / "notes/migrations/001_init.sql"
    conn = sqlite3.connect(settings.db_path, isolation_level=None)
    settled_template().backup(conn)
    conn.execute("CREATE TABLE p_notes_notes (id TEXT)")
    conn.execute("INSERT INTO plugin_schema VALUES ('notes', 1, ?)", (checksum([(1, first)]),))
    conn.close()
    return settings


def step(settings: Settings) -> None:
    lock = owner_lock.take(settings.state_dir, road="container")
    assert lock is not None
    try:
        migration_copy.run(settings, lock)
    finally:
        lock.release()


def version_of(settings: Settings) -> int:
    conn = sqlite3.connect(settings.db_path)
    try:
        return int(conn.execute("SELECT version FROM plugin_schema").fetchone()[0])
    finally:
        conn.close()


def test_a_plugin_alone_gets_one_copy_and_a_new_one_when_somebody_worked_since(
    current: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step before a start makes it and the start does not repeat it: launchd gives a start 60
    seconds. The plugin itself migrates in the loader, after its checks."""
    add(current.plugins_dir, "fresh")  # no tables here yet: nothing to lose
    assert not migration_copy.is_due(current)
    more = current.plugins_dir / "notes/migrations/002_more.sql"
    more.write_text("ALTER TABLE p_notes_notes ADD COLUMN more;")
    with pytest.raises(ValueError, match="owner lock"):
        migration_copy.run(current, None)
    step(current)
    step(current)
    (name,) = copies(current)
    assert name.startswith("before-1-plugins-at-") and version_of(current) == 1
    # back to the older version, some work there, and the update again: a new copy
    with closing(sqlite3.connect(current.db_path)) as conn:
        conn.execute("INSERT INTO sqlite_sequence VALUES ('ten_minutes_of_work', 1)")
        conn.commit()
    assert migration_copy.is_due(current)
    step(current)
    assert len(copies(current)) == 2 and name in copies(current)
    assert not migration_copy.is_due(current)


def test_a_plugin_that_cannot_be_judged_does_not_cost_another_its_copy(current: Settings) -> None:
    (current.plugins_dir / "notes/migrations/oops.sql").write_text("a name that is no number")
    step(current)
    assert len(copies(current)) == 1


def test_a_relative_state_folder_updates_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    settings, steps = Settings(state_dir=Path("state")), tmp_path / "steps"
    settings.state_dir.mkdir(mode=0o700)
    steps.mkdir()
    for number in (1, 2):
        (steps / f"00{number}_a.sql").write_text(f"CREATE TABLE a{number} (x);")
        assert upgrade(settings, steps) == number
    assert len(copies(settings)) == 1


STARTS = 3  # at the third one the copy from before the update was gone


def test_the_copy_from_before_the_update_outlives_every_failed_start(
    current: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The program migrates and then a plugin fails, at every start. Docker and launchd start again
    by themselves, so this must not depend on how often."""
    known = len(runner.discover())
    steps = tmp_path / "steps"
    steps.mkdir()
    for _number, path in runner.discover():
        (steps / path.name).symlink_to(path)
    (steps / f"{known + 1:03}_new.sql").write_text("CREATE TABLE brand_new (x);")
    monkeypatch.setattr(runner.discover, "__defaults__", (steps,))
    monkeypatch.setattr(backup_gate, "migrate", partial(backup_gate.migrate, directory=steps))
    days = (datetime(2026, 1, day, tzinfo=UTC) for day in range(1, 31))
    monkeypatch.setattr(
        migration_copy, "datetime", type("Clock", (), {"now": lambda _z: next(days)})
    )
    bad = current.plugins_dir / "notes/migrations/002_more.sql"
    bad.write_text("DROP TABLE p_notes_none;")
    for _ in range(STARTS):
        with suppress(BackupGateRefused):
            step(current)
    (before,) = (current.state_dir / "backup").glob(f"*before-*migration-{known}-to-{known + 1}-*")
    assert version_of_program(before) == known  # whole, and what the older version can open
    assert len(copies(current)) == 1  # it is enough for the plugin too
    migration_copy.say_copies(current)
    assert f"{before.name}: 2026-01-01 00:00 UTC, database version {known}\n" in caplog.text
    # The command of the guide, which scripts/test_source_copy_back.py runs.
    guide = (Path(__file__).parents[3] / "docs/install-source.md").read_text(encoding="utf-8")
    command = next(line for line in guide.splitlines() if "backup/COPY.db crewhub.db.new" in line)
    said = caplog.text.split("`")[1]
    aside = re.findall(r"set-aside-2026010\dT000000Z", said)[0]
    assert said.replace(f"cd {current.state_dir} && ", "") == command.replace(
        '"$aside', aside
    ).replace(f'{aside}/"', f"{aside}/").replace(f'{aside}"', aside)
    assert f"to the folder {aside} beside it; when that folder cannot be made" in caplog.text
    assert f"do not start crewhub: move the files in {aside} back first" in caplog.text
    caplog.clear()
    elsewhere = current.model_copy(update={"db_path": current.state_dir.parent / "my db" / "a.db"})
    migration_copy.say_copies(elsewhere)  # `CHL_DB_PATH`: the copies stay where they were
    said = caplog.text.split("`")[1]
    assert said.startswith(
        f"( cd '{elsewhere.db_path.parent}' && cp {before.parent}/COPY.db a.db.new"
    )
    assert "for f in a.db-journal a.db-shm a.db-wal a.db;" in said
    assert said.endswith("&& mv a.db.new a.db )")
    assert (
        "the OLDEST copy that was made AFTER you last used the version you go back to"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("made", "said"),
    [  # <day>:<version of the program><version of a plugin>
        ("01:5a 02:5a 03:5a 04:5a", "01:5 04:5"),  # the same step fails: the first and the newest
        ("01:5a 02:6a 03:6a 04:6a", "01:5 02:6 04:6"),  # the program is good, a plugin fails
        ("01:5a 02:5b 03:5c", "01:5 02:5 03:5"),  # a plugin has its second update already
        ("01:5a 20:5a", "01:5 20:5"),  # given up on the 1st, tried again on the 20th
        ("01:3a 20:5a 21:6a", "01:3 20:5 21:6"),  # and a version without this work in between
        ("01:3a 02:5a 03:6a 04:5a", "01:3 02:5 03:6 04:5"),  # another database was put back
        ("01:5a 02:?? 03:5a 04:5a", "01:5 02:? 04:5"),  # one that cannot be read never goes
        ("20:5a 02:5a 01:5a", "20:5 01:5"),  # the clock went back
    ],
)
def test_a_person_sees_every_copy_they_may_need_also_after_the_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    made: str,
    said: str,
) -> None:
    folder, settings = tmp_path / "backup", Settings(state_dir=tmp_path)
    for number, (day, state) in enumerate((one.split(":") for one in made.split()), 1):
        if state == "??":
            (folder / f"damaged-before-{number}-x-202601{day}T000000Z.db").write_text("no database")
            continue
        clock = type(
            "Clock", (), {"now": lambda _z, day=day: datetime(2026, 1, int(day), tzinfo=UTC)}
        )
        monkeypatch.setattr(migration_copy, "datetime", clock)
        database = tmp_path / f"{number}.db"
        with closing(sqlite3.connect(database)) as conn:
            conn.execute("CREATE TABLE plugin_schema (plugin_id, version)")
            conn.execute("INSERT INTO plugin_schema VALUES ('a', ?)", (state[1],))
            conn.execute("CREATE TABLE principals (id, created_at)")
            conn.execute("INSERT INTO principals VALUES ('system', '2026-01-01')")
            conn.execute(f"PRAGMA user_version = {state[0]}")
            conn.commit()
        whole = database.read_bytes()
        migration_copy.make(database, folder, "x")
    migration_copy.say_copies(settings)
    lines = re.findall(
        r"\n  (\S+): 2026-01-(\d\d) 00:00 UTC, (?:database version (\d)|cannot be read)",
        caplog.text,
    )
    assert " ".join(f"{day}:{version or '?'}" for _, day, version in lines) == said
    named = {name: (folder / name).read_bytes() for name, _, _ in lines}
    assert set(named) == {p.name for p in folder.iterdir()}
    # the update ends: of the older ones only the last set stays, of its own set nothing goes
    for old in (1, 2):
        (folder / f"kept-{old}-before-1-x-20270101T000000Z.db").write_bytes(whole)
    migration_copy.close_set(folder)
    kept = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert kept.pop("kept-2-before-1-x-20270101T000000Z.db") == whole
    assert kept == {f"kept-3-{name}": copy for name, copy in named.items()}


def test_a_wrong_older_copy_put_back_does_not_cost_the_one_with_more_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(state_dir=tmp_path / "state")
    settings.state_dir.mkdir(mode=0o700)
    steps = tmp_path / "steps"
    steps.mkdir()
    table = "CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, what)"
    (steps / "001_a.sql").write_text(f"{table};")
    upgrade(settings, steps)

    def work(month: str) -> None:
        with closing(sqlite3.connect(settings.db_path)) as conn:
            conn.execute("INSERT INTO events (what) VALUES (?)", (month,))
            conn.commit()

    work("january")
    (steps / "002_b.sql").write_text("DROP TABLE none_such;")
    with suppress(sqlite3.Error):
        upgrade(settings, steps)  # it fails, the person goes back to the older version and works on
    work("february")
    (steps / "002_b.sql").write_text("CREATE TABLE b (x);")
    upgrade(settings, steps)  # the program migrates; say that a plugin fails after it
    january, february = (settings.state_dir / "backup" / name for name in copies(settings))
    for end in ("-wal", "-shm"):
        Path(f"{settings.db_path}{end}").unlink(missing_ok=True)
    settings.db_path.write_bytes(january.read_bytes())  # the wrong one, and once more
    upgrade(settings, steps)
    assert february.exists(), "the only copy with the work of february is gone"
    with closing(sqlite3.connect(february)) as conn:
        assert conn.execute("SELECT count(*) FROM events").fetchone() == (2,)


def test_an_update_ends_only_when_the_server_has_really_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "before-1-migration-1-to-2-20260101T000000Z.db").touch()
    server = serve.Server(serve.uvicorn.Config(app=lambda: None))
    server.copies = tmp_path
    for started in (False, True):

        async def startup(self: serve.Server, _sockets: object, ok: bool = started) -> None:
            self.started = ok

        monkeypatch.setattr(serve.uvicorn.Server, "startup", startup)
        asyncio.run(server.startup())
        assert [p.name.startswith("kept-1-before-1-") for p in tmp_path.iterdir()] == [started]


def test_a_failure_says_its_cause_and_the_way_back_only_where_that_helps(
    current: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    (current.plugins_dir / "notes/migrations/002_more.sql").write_text(
        "CREATE TABLE p_notes_b (x);"
    )
    (current.state_dir / "backup").write_text("a file where the folder belongs")
    with pytest.raises(BackupGateRefused, match="File exists.*Solve that and start again") as said:
        step(current)
    assert "The way back" not in str(said.value)

    fault = sqlite3.OperationalError("database is locked")

    def refused(_path: Path) -> None:
        raise fault

    monkeypatch.setattr(migration_copy.checked_copy, "read_only", refused)
    fault.sqlite_errorcode = sqlite3.SQLITE_BUSY
    with pytest.raises(BackupGateRefused, match="database is locked.*Start again"):
        step(current)  # and not: nothing to do, and a plugin that migrates without a copy
    fault.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN  # a new start alone never solves this one
    with pytest.raises(BackupGateRefused, match="Look whether the disk is there") as said:
        step(current)
    assert "Start again" not in str(said.value)


def version_of_program(database: Path) -> int:
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def test_the_step_is_done_before_anything_binds_and_only_when_there_is_one(
    current: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def never(*_a: object, **_k: object) -> None:
        raise AssertionError("a listener was bound")

    monkeypatch.setattr(serve, "bind_unix", never)
    monkeypatch.setattr(serve, "Settings", lambda: current)
    monkeypatch.setattr(serve.signal, "signal", lambda *_a: None)
    monkeypatch.setattr("sys.argv", ["serve", "--migrate-only"])
    running = owner_lock.take(current.state_dir, road="container")
    assert running is not None
    serve.main()  # nothing to migrate: beside a running server it is quietly done
    second = current.plugins_dir / "notes/migrations/002_more.sql"
    second.write_text("ALTER TABLE p_notes_notes ADD COLUMN more;")
    with pytest.raises(SystemExit) as stopped:
        serve.main()
    assert stopped.value.code == serve.EXIT_REFUSED and copies(current) == []
    running.release()
    serve.main()
    (name,) = copies(current)  # the copy; the plugin itself migrates in the loader
    # the start that follows makes no second one; and it says which copies there are when it fails
    monkeypatch.setattr("sys.argv", ["serve"])
    with pytest.raises(AssertionError, match="listener"), caplog.at_level(logging.ERROR):
        serve.main()
    assert copies(current) == [name] and f"\n  {name}: " in caplog.text


@pytest.mark.parametrize("argv", [["serve"], ["serve", "--migrate-only"]])
def test_a_file_that_is_no_database_gets_a_way_out_too(
    current: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    argv: list[str],
) -> None:
    current.db_path.write_text("not a database, and long enough to be read" * 30)
    monkeypatch.setattr(serve, "Settings", lambda: current)
    monkeypatch.setattr(serve.signal, "signal", lambda *_a: None)
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as stopped:
        serve.main()
    assert stopped.value.code == serve.EXIT_REFUSED
    assert "put a copy from the folder `backup`" in caplog.text


def rows(database: Path) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(database)) as conn:
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        return {t: conn.execute(f'SELECT * FROM "{t}"').fetchall() for (t,) in tables}  # noqa: S608


@pytest.mark.parametrize("folder", ["", "/state"])
@pytest.mark.parametrize("fits", [True, False])
def test_who_does_what_it_says_has_a_whole_database_again_and_keeps_the_old_files(
    current: Settings, tmp_path: Path, folder: str, fits: bool
) -> None:
    """After a crash the `-wal` is left. Beside a copy that it fits, it silently brings back what
    was there (and `integrity_check` says ok); beside another copy it damages that one."""
    database = current.db_path
    with closing(sqlite3.connect(database, isolation_level=None)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("CREATE TABLE a (x UNIQUE)")
        conn.executemany("INSERT INTO a VALUES (?)", [(f"{n:0200}",) for n in range(200)])
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup = checked_copy.copy(database, tmp_path / "COPY.db")
        conn.execute("DELETE FROM a WHERE rowid % 3 = 0")
        if not fits:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.executemany("INSERT INTO a VALUES (?)", [(f"{n:0200}",) for n in range(500, 600)])
        left = {p: p.read_bytes() for p in database.parent.glob("crewhub.db*")}
    left[database] = left[database][:4096].ljust(len(left[database]), b"\0")
    for path, was in left.items():
        path.write_bytes(was)
    seen = current.model_copy(update={"state_dir": Path(folder)}) if folder else current
    with pytest.raises(BackupGateRefused) as refused:
        migration_copy.is_due(seen)
    said = str(refused.value)

    kept = tmp_path / "another folder"
    kept.mkdir()
    for name in set(re.findall(r"crewhub\.db[-\w]*", said)):  # every file that it names
        (database.parent / name).rename(kept / name)
    shutil.copy(backup, database)

    assert rows(database) == rows(backup)
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert {p.name for p in kept.iterdir()} == {p.name for p in left}
    for path, was in left.items():
        assert path.name.endswith("-shm") or (kept / path.name).read_bytes() == was
    assert said.endswith(
        "Nothing was changed. Stop crewhub. First move crewhub.db, and crewhub.db-wal and"
        " crewhub.db-shm if they are there, together to another folder and keep them. Only then put"
        " a copy from the folder `backup`, or your own backup, in place as crewhub.db"
        + (": docs/compose.md has the steps." if folder else ".")
    )


@pytest.mark.parametrize("stopped", [True, False])
def test_why_it_says_to_stop_crewhub_before_anything_is_moved(
    old: tuple[Settings, Path], tmp_path: Path, stopped: bool
) -> None:
    """Docker starts it again by itself: a new, empty database, and its `-wal` wins from the copy."""
    settings, steps = old
    backup = shutil.copy(settings.db_path, tmp_path / "COPY.db")
    settings.db_path.rename(tmp_path / "crewhub.db")  # moved, as it says
    with closing(sqlite3.connect(":memory:" if stopped else settings.db_path)) as server:
        server.isolation_level = None
        server.execute("PRAGMA journal_mode = WAL")
        backup_gate.migrate(server, settings, steps)
        shutil.copy(backup, settings.db_path)
    assert rows(backup)["a"] == [("mine",)]
    assert (rows(settings.db_path) == rows(backup)) is stopped
    assert stopped or rows(settings.db_path)["a"] == []


def test_the_installer_asks_before_it_builds(
    current: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ask = ["--plugins", str(current.plugins_dir), "--db", str(current.db_path), "--before-build"]
    monkeypatch.setattr(checked_copy, "is_whole", lambda _conn: False)
    assert check.main(ask) == 0  # nothing migrates: it does not even look
    second = current.plugins_dir / "notes/migrations/002_more.sql"
    second.write_text("ALTER TABLE p_notes_notes ADD COLUMN more;")
    before = sorted(os.listdir(current.state_dir)), current.db_path.read_bytes()
    assert check.main(ask) == check.EXIT_NO_COPY
    assert "damaged already" in capsys.readouterr().err
    assert check.main([*ask, "--migrate-damaged"]) == 0
    usage = type("Usage", (), {"free": 2 * current.db_path.stat().st_size + (300 << 20)})
    monkeypatch.setattr(migration_copy.shutil, "disk_usage", lambda _path: usage)
    assert check.main([*ask, "--migrate-damaged"]) == check.EXIT_NO_COPY  # the build needs room too
    assert "not enough room" in capsys.readouterr().err
    assert (sorted(os.listdir(current.state_dir)), current.db_path.read_bytes()) == before


@pytest.fixture
def waiting(current: Settings) -> tuple[Settings, Path, list[str]]:
    """Two equal notes, and an update of the plugin that cannot live with them."""
    with closing(sqlite3.connect(current.db_path)) as conn, conn:
        conn.executemany("INSERT INTO p_notes_notes (id) VALUES (?)", [("same",), ("same",)])
    update = current.plugins_dir / "notes/migrations/002_more.sql"
    update.write_text("CREATE UNIQUE INDEX p_notes_one ON p_notes_notes (id);")
    room = current.state_dir.parent / "download"
    room.mkdir()
    ask = ["--plugins", str(current.plugins_dir), "--db", str(current.db_path), "--before-build"]
    return current, update, [*ask, "--trial-in", str(room)]


def test_an_update_that_fails_on_this_data_is_found_on_a_copy(
    waiting: tuple[Settings, Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The old program still works then: nothing was built over it, and the data was only read."""
    current, update, ask = waiting
    before = sorted(os.listdir(current.state_dir)), current.db_path.read_bytes()
    assert check.main(ask) == check.EXIT_TRIAL_FAILED
    assert "the plugin notes cannot migrate it" in capsys.readouterr().err
    update.write_text("ALTER TABLE p_notes_notes ADD COLUMN more;")
    assert check.main(ask) == 0
    assert "the migrations work on a copy of your database" in capsys.readouterr().out
    with monkeypatch.context() as scoped:

        def fails(_conn: sqlite3.Connection) -> int:
            raise sqlite3.IntegrityError("two rows are the same")

        scoped.setattr(migration_trial, "migrate", fails)
        assert check.main(ask) == check.EXIT_TRIAL_FAILED
        assert "crewhub itself cannot migrate it" in capsys.readouterr().err

        def full(_conn: sqlite3.Connection) -> int:
            raise OSError(28, "No space left on device")

        scoped.setattr(migration_trial, "migrate", full)
        assert check.main(ask) == check.EXIT_NO_COPY  # says nothing about the update itself
        assert "No space left" in capsys.readouterr().err
    monkeypatch.setattr(checked_copy, "is_whole", lambda _conn: False)
    assert check.main(ask) == check.EXIT_NO_COPY
    assert "damaged already" in capsys.readouterr().err
    assert (sorted(os.listdir(current.state_dir)), current.db_path.read_bytes()) == before
    assert list(Path(ask[-1]).iterdir()) == []  # no copy stays


def test_the_first_migration_of_a_new_plugin_is_tried_on_a_copy_too(
    waiting: tuple[Settings, Path, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    current, update, ask = waiting
    update.unlink()
    assert check.main(ask) == 0 and "copy" not in capsys.readouterr().out  # nothing new: no trial
    new = current.plugins_dir / "pots"
    shutil.copytree(update.parent.parent, new)
    for file in [p for p in new.rglob("*") if p.is_file()]:
        file.write_text(file.read_text().replace("notes", "pots"))
    [first] = (new / "migrations").glob("*.sql")
    good = first.read_text()
    before = sorted(os.listdir(current.state_dir)), current.db_path.read_bytes()
    first.write_text(f"{good}\nCREATE INDEX p_pots_size ON p_pots_pots (size);")
    assert check.main(ask) == check.EXIT_TRIAL_FAILED
    said = capsys.readouterr().err
    assert "the plugin pots cannot migrate it" in said
    assert said.endswith("Your own database was not touched\n")
    first.write_text(good)
    assert check.main(ask) == 0
    assert "the migrations work on a copy of your database" in capsys.readouterr().out
    with closing(sqlite3.connect(current.db_path)) as conn:
        assert not migration_copy.is_pending(conn, current.plugins_dir)  # a start makes no copy
    assert (sorted(os.listdir(current.state_dir)), current.db_path.read_bytes()) == before


def test_only_the_owner_can_read_the_copy_of_the_trial(
    waiting: tuple[Settings, Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also with a wide umask and a wide folder: a run that is killed leaves the copy behind."""
    _, update, ask = waiting
    update.write_text("ALTER TABLE p_notes_notes ADD COLUMN more;")
    seen: dict[str, int] = {}

    def look() -> None:
        for path in Path(ask[-1]).rglob("*"):
            seen[path.name.split("-")[0]] = path.stat().st_mode & 0o777

    def half(conn: sqlite3.Connection, real: Callable[..., bool] = checked_copy.is_whole) -> bool:
        look()  # not whole yet, under its other name
        return real(conn)

    def migrates(conn: sqlite3.Connection) -> int:
        version = runner.migrate(conn)
        look()  # with what SQLite writes beside it
        return version

    monkeypatch.setattr(checked_copy, "is_whole", half)
    monkeypatch.setattr(migration_trial, "migrate", migrates)
    before = os.umask(0)
    try:
        assert check.main(ask) == 0
    finally:
        os.umask(before)
    assert seen.pop("trial") == 0o700
    assert {"crewhub.db", checked_copy.TMP.split("-")[0]} <= set(seen)
    assert set(seen.values()) == {0o600}


def test_the_trial_asks_for_room_where_its_copy_comes(
    waiting: tuple[Settings, Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`data/` can be a disk of its own, with room enough."""
    _, _, ask = waiting
    small, large = (type("Usage", (), {"free": free}) for free in (100 << 20, 1 << 50))
    where = Path(ask[-1])
    monkeypatch.setattr(
        migration_copy.shutil, "disk_usage", lambda path: small if path == where else large
    )
    monkeypatch.setattr(checked_copy, "copy", Mock(side_effect=AssertionError))
    assert check.main(ask) == check.EXIT_NO_COPY
    said = capsys.readouterr().err
    assert "not enough room for a copy of the database" in said
    assert f"100 MB free in {where}. Nothing was changed" in said


def test_nothing_is_copied_when_nothing_migrates(
    current: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = ["--plugins", str(current.plugins_dir), "--db", str(current.db_path), "--before-build"]
    monkeypatch.setattr(migration_trial, "run", Mock(side_effect=AssertionError))
    assert check.main([*ask, "--trial-in", str(current.state_dir)]) == 0
