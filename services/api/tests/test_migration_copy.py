"""CL-926: something will migrate, so the database is copied first, checked, and never by halves.

The databases are tiny files: the copy and its lock are about files."""

import logging
import os
import sqlite3
from pathlib import Path

import pytest

from conftest import settled_template
from crewhub_loops import backup_gate, checked_copy, migration_copy, owner_lock, serve
from crewhub_loops.migration_copy import BackupGateRefused
from crewhub_loops.plugins import check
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
    assert name.startswith("before-migration-1-to-2-")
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


def test_half_a_copy_never_stays_and_only_the_newest_two_good_ones_do(
    old: tuple[Settings, Path], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings, steps = old
    folder = settings.state_dir / "backup"
    folder.mkdir()
    for name in ("before-migration-7-to-8-20250101T000000Z.db", "crewhub-20250101T000000Z.db"):
        (folder / name).touch()
    (folder / "before-plugins-at-9-20260101T000000Z.db").touch()
    (folder / "damaged-before-migration-7-to-8-20240101T000000Z.db").touch()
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
    # an old one that cannot be removed does not stop the migration
    unlink = Path.unlink

    def stuck(path: Path, missing_ok: bool = False) -> None:
        if path.name.startswith("before-"):
            raise PermissionError
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "unlink", stuck)
        assert upgrade(settings, steps) == 2
    assert "could not be removed" in caplog.text and len(copies(settings)) == 5
    (steps / "003_c.sql").write_text("CREATE TABLE c (x);")
    assert upgrade(settings, steps) == 3
    good = [n for n in copies(settings) if n.startswith("before-")]
    assert len(good) == 2 and not any("2025" in n or "20260101" in n for n in good)
    assert (
        len(copies(settings)) == 4
    )  # the daily backup and the damaged copy are not ours to remove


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
    assert "docker compose run" in str(said.value) and "The risk: " in str(said.value)
    assert settings.db_path.read_bytes() == before and copies(settings) == []
    # a bad copy of a good database is another story: no word that helps
    answers = iter([False, True])
    with monkeypatch.context() as odd, pytest.raises(BackupGateRefused) as other:
        odd.setattr(checked_copy, "is_whole", lambda _conn: next(answers))
        upgrade(settings, steps, damaged_ok=True)
    assert "itself is" in str(other.value) and "--migrate-damaged" not in str(other.value)
    assert upgrade(settings, steps, damaged_ok=True) == 2
    (name,) = copies(settings)
    assert name.startswith("damaged-before-migration-1-to-2-")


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


def version_of(settings: Settings) -> int:
    conn = sqlite3.connect(settings.db_path)
    try:
        return int(conn.execute("SELECT version FROM plugin_schema").fetchone()[0])
    finally:
        conn.close()


def test_a_plugin_alone_that_migrates_gets_its_copy_too(current: Settings) -> None:
    add(current.plugins_dir, "fresh")  # no tables here yet: nothing to lose
    assert not migration_copy.is_due(current)
    second = current.plugins_dir / "notes/migrations/002_more.sql"
    second.write_text("ALTER TABLE p_notes_notes ADD COLUMN more;")
    assert migration_copy.is_due(current)
    with pytest.raises(ValueError, match="owner lock"):
        migration_copy.run(current, None)
    lock = owner_lock.take(current.state_dir, road="container")
    assert lock is not None
    migration_copy.run(current, lock)
    (name,) = copies(current)
    assert name.startswith("before-plugins-at-") and version_of(current) == 2
    assert not migration_copy.is_due(current)
    # a migration that fails: one sentence with the way back, and the copy is there
    (current.plugins_dir / "notes/migrations/003_bad.sql").write_text("DROP TABLE p_notes_none;")
    with pytest.raises(BackupGateRefused, match="FAILED, the server does not start. The way back"):
        migration_copy.run(current, lock)
    lock.release()
    assert version_of(current) == 2 and copies(current)[-1].startswith("before-plugins-at-")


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
    assert version_of(current) == 2 and len(copies(current)) == 1
    # a refusal: before the port, one sentence, exit 6
    (current.plugins_dir / "notes/migrations/003_bad.sql").write_text("DROP TABLE p_notes_none;")
    monkeypatch.setattr("sys.argv", ["serve"])
    with pytest.raises(SystemExit) as stopped, caplog.at_level(logging.ERROR):
        serve.main()
    assert stopped.value.code == serve.EXIT_REFUSED and "The way back" in caplog.text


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
