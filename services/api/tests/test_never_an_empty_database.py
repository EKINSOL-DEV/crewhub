"""CL-962: as long as anything points to an earlier database, crewhub never begins a new, empty one by itself. And a place that
cannot be read, or is away for a moment, is not a database that is gone. Every road that opens the database is asked."""

import json
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from crewhub_loops import serve
from crewhub_loops.api.main import build_state
from crewhub_loops.auth.cli_common import open_db
from crewhub_loops.seed import features
from crewhub_loops.settings import Settings

DAY = "2026-12-01T00:00:00.000Z"
UPLOAD = "2026/12/at_0123456789AB"


@pytest.fixture
def place(tmp_path: Path) -> Settings:
    """A data folder where nothing is, and a note that would stand outside it."""
    for name in ("state", "uploads", "config"):
        (tmp_path / name).mkdir(mode=0o700)
    return Settings(
        state_dir=tmp_path / "state",
        db_path=tmp_path / "state/crewhub.db",
        uploads_dir=tmp_path / "uploads",
        has_run_file=tmp_path / "config/has-run.json",
        config_dir=tmp_path / "config",
        plugins_dir=tmp_path / "plugins",
        migration_copy="off",
    )


def note_of(settings: Settings) -> Path:
    """Not the setting itself: these tests also run on a crewhub from before it."""
    return settings.state_dir.with_name("config") / "has-run.json"


def _put(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


SIGNS: dict[str, Callable[[Settings], None]] = {
    "the note": lambda s: _put(
        note_of(s), json.dumps({"v": 1, "database": str(s.db_path), "since": DAY})
    ),
    "a damaged note": lambda s: _put(note_of(s), "{"),
    "its last changes": lambda s: _put(s.state_dir / "crewhub.db-wal"),
    "half a restore": lambda s: _put(s.state_dir / "crewhub.db.new"),
    "a backup": lambda s: _put(s.state_dir / "backup/crewhub-20261201T000000Z.db"),
    "a database set aside": lambda s: _put(s.state_dir / "set-aside-1/crewhub.db"),
    "a copy that crewhub saved": lambda s: _put(s.state_dir / "crewhub-rescued-1/crewhub.db"),
    "an uploaded file": lambda s: _put(s.uploads_dir / UPLOAD),
    "an uploaded file, put aside": lambda s: _put(s.uploads_dir / ".aside/2026-12-02" / UPLOAD),
    "a file of a request": lambda s: _put(s.uploads_dir / "intake" / UPLOAD),
    "what the observer keeps": lambda s: (s.state_dir / "permission-observer.db").touch(),
    "what the write boundary keeps": lambda s: (s.state_dir / "write-boundary.db").touch(),
    "that Intake was closed": lambda s: (s.state_dir / "intake-closed").touch(),
}


def journal(before: bytes) -> bytes:
    """What SQLite writes in a `-journal` before it changes the first page of this database."""
    nonce, page = 7, before[:4096]
    head = b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7"
    for number in (1 if page else 0, nonce, len(before) // 4096, 512, 4096):
        head += number.to_bytes(4, "big")
    if not page:
        return head.ljust(512, b"\0")
    check = (nonce + sum(page[n] for n in range(4096 - 200, 0, -200))) & 0xFFFFFFFF
    return head.ljust(512, b"\0") + b"\0\0\0\1" + page + check.to_bytes(4, "big")


def _cut_off(folder: Path, tail: str) -> None:
    """What a hard kill in a first start leaves: a part of one large transaction is written, and
    no COMMIT ever came. Until the first page stands SQLite uses a `-journal`, after it the `-wal`."""
    making = folder / "making.db"
    if tail == "-journal":  # the change to the WAL mode, of a file that had no page yet
        with sqlite3.connect(making) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
        conn.close()
        making.rename(folder / "crewhub.db")
        (folder / "crewhub.db-journal").write_bytes(journal(b""))
        return
    conn = sqlite3.connect(making, isolation_level=None)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA cache_size = 1")
    conn.execute("BEGIN IMMEDIATE")
    for n in range(12):
        conn.execute(f"CREATE TABLE t{n} (a)")
        conn.execute(f"INSERT INTO t{n} VALUES (zeroblob(9000))")
    for part in ("", tail):
        (folder / f"crewhub.db{part}").write_bytes(Path(f"{making}{part}").read_bytes())
    conn.close()
    for left in folder.glob("making.db*"):
        left.unlink()


def _serve(settings: Settings, monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr(serve, "Settings", lambda: settings)
    monkeypatch.setattr(serve.signal, "signal", lambda *_a: None)
    monkeypatch.setattr("sys.argv", ["serve", *args])
    serve.main()


def _start(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def bound(*_a: object) -> None:
        raise AssertionError("it went on to listen")

    monkeypatch.setattr(serve, "bind_unix", bound)
    _serve(settings, monkeypatch)


def _seed(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(features, "Settings", lambda: settings)
    raise SystemExit(features.main(["--import-missing"]))


ROADS: dict[str, Callable[[Settings, pytest.MonkeyPatch], object]] = {
    "the start": _start,
    "the migration of an update": lambda s, m: _serve(s, m, "--migrate-only"),
    "the server itself": lambda s, _m: build_state(s),
    "a command": lambda s, _m: open_db(s),
    "the seed": _seed,
}


def _refused(road: str, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> object:
    with pytest.raises((SystemExit, RuntimeError)) as stopped:
        ROADS[road](settings, monkeypatch)
    return getattr(stopped.value, "code", 7)


@pytest.mark.parametrize("empty", [False, True], ids=["no file", "an empty file"])
@pytest.mark.parametrize("sign", SIGNS)
def test_no_road_begins_an_empty_database_while_anything_points_to_an_earlier_one(
    place: Settings, monkeypatch: pytest.MonkeyPatch, sign: str, empty: bool
) -> None:
    SIGNS[sign](place)
    if empty:
        place.db_path.touch()
    before = sorted(p for p in place.state_dir.rglob("*"))
    for road in ROADS:
        assert _refused(road, place, monkeypatch) == 7, road
        assert not place.db_path.exists() or place.db_path.stat().st_size == 0, road
        assert sorted(p for p in place.state_dir.rglob("*")) == before, road  # not one file


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("what", ["state", "state/backup", "uploads"])
def test_a_folder_that_cannot_be_read_is_not_a_database_that_is_gone(
    place: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    what: str,
) -> None:
    folder = place.state_dir.parent / what
    folder.mkdir(exist_ok=True)
    folder.chmod(0)
    try:
        for road in ("the start", "the migration of an update", "a command"):
            assert _refused(road, place, monkeypatch) == 7, road
    finally:
        folder.chmod(0o700)
    assert not place.db_path.exists()
    said = caplog.text + capsys.readouterr().err
    assert "crewhub cannot see whether its database is there" in said
    assert "ran here before" not in said


@pytest.mark.parametrize("away", ["the folder", "the disk behind a link"])
def test_a_folder_that_is_away_for_a_moment_is_not_a_database_that_is_gone(
    place: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, away: str
) -> None:
    SIGNS["the note"](place)
    with sqlite3.connect(place.db_path) as conn:
        conn.execute("CREATE TABLE users (id)")
        conn.execute("INSERT INTO users VALUES (1)")
    conn.close()
    elsewhere = place.state_dir.with_name("disk")
    place.state_dir.rename(elsewhere)
    if away == "the disk behind a link":
        place.state_dir.symlink_to(place.state_dir.with_name("not-yet"))
    assert _refused("the start", place, monkeypatch) == 7
    assert "cannot see whether its database is there" in caplog.text
    assert "ran here before" not in caplog.text
    assert not os.path.exists(place.state_dir)  # the folder is not made in its place
    if away == "the disk behind a link":
        place.state_dir.unlink()
    elsewhere.rename(place.state_dir)  # it is back: the next try goes on
    with pytest.raises(AssertionError, match="listen"):
        _start(place, monkeypatch)


def test_a_database_that_is_locked_is_there(place: Settings, monkeypatch) -> None:  # noqa: ANN001
    SIGNS["the note"](place)
    holder = sqlite3.connect(place.db_path, isolation_level=None)
    holder.execute("CREATE TABLE users (id)")
    holder.execute("BEGIN EXCLUSIVE")
    try:
        real = sqlite3.connect
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **(k | {"timeout": 0})))
        with pytest.raises(AssertionError, match="listen"):  # the start's own checks go on
            _start(place, monkeypatch)
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_a_first_installation_is_never_stopped(place: Settings) -> None:
    """Also when it was cut off before its first account, and with what a first start leaves."""
    for name in (".owner.lock", ".owner-lock-v1", "device-cookie.key"):
        _put(place.state_dir / name)
    (place.uploads_dir / ".tmp").mkdir()
    (place.state_dir / "backup").mkdir()
    for _ in range(2):
        build_state(place).db.close()
    assert place.db_path.stat().st_size > 0
    assert not note_of(place).exists()


@pytest.mark.parametrize("copies", ["off", "on"])
@pytest.mark.parametrize("tail", ["-journal", "-wal"])
def test_a_first_installation_that_was_cut_off_goes_on(
    place: Settings, monkeypatch: pytest.MonkeyPatch, tail: str, copies: str
) -> None:
    place = place.model_copy(update={"migration_copy": copies})
    _cut_off(place.state_dir, tail)
    assert (place.state_dir / f"crewhub.db{tail}").stat().st_size > 32
    assert ROADS["the migration of an update"](place, monkeypatch) is None
    build_state(place).db.close()
    with sqlite3.connect(place.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone()
    assert not note_of(place).exists()


def test_what_the_log_keeps_for_itself_is_no_proof_that_crewhub_ran(
    place: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody who removes by hand what stopped it is not stopped by crewhub's own log."""
    left = place.state_dir / "crewhub.db-wal"
    _put(left)
    assert _refused("the start", place, monkeypatch) == 7
    assert note_of(place).exists()  # so that the log stays quiet
    left.unlink()
    build_state(place).db.close()


def test_what_lies_beside_the_file_that_a_link_goes_to_counts_too(
    place: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = place.uploads_dir / "work.db"
    real.touch()
    real.with_name("work.db-wal").write_bytes(b"the last changes")
    place.db_path.symlink_to(real)
    with pytest.raises(SystemExit) as stopped:
        _serve(place, monkeypatch, "--migrate-only")
    assert stopped.value.code == 7 and real.stat().st_size == 0
