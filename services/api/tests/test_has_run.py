"""CL-962: the note that crewhub ran here, what the log says when the database is gone, and beginning anew."""

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops import begin_anew, has_run, owner_lock, serve
from crewhub_loops.api.main import build_state
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import utcnow
from test_never_an_empty_database import DAY, SIGNS, UPLOAD, _put, place  # noqa: F401

# ruff: noqa: F811

SRC = Path(has_run.__file__).parent


def database(settings: Settings, *people: str) -> None:
    with closing(sqlite3.connect(settings.db_path)) as conn, conn:
        conn.execute("CREATE TABLE users (id)")
        conn.executemany("INSERT INTO users VALUES (?)", [(p,) for p in people])


def refusal(settings: Settings) -> has_run.NotThere:
    with pytest.raises(has_run.NotThere) as said:
        has_run.look(settings)
    return said.value


def test_the_note_comes_with_the_first_account_and_not_before(place: Settings) -> None:
    database(place)
    with closing(Database(place.db_path)) as db:
        has_run.remember(place, db)
        assert not place.has_run_file.exists()
        with db.write() as conn:
            conn.execute("INSERT INTO users VALUES ('a')")
        has_run.remember(place, db)
        first = json.loads(place.has_run_file.read_text())
        assert first.keys() == {"v", "database", "since"}
        assert first["database"] == str(place.db_path)
        assert place.has_run_file.stat().st_mode & 0o777 == 0o600
        has_run.remember(place, db)
    assert json.loads(place.has_run_file.read_text()) == first  # the day it began stays


def test_a_note_that_cannot_be_written_or_read_stops_no_start(
    place: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    database(place, "a")
    lost = place.model_copy(update={"has_run_file": place.db_path / "below-a-file/has-run.json"})
    assert has_run.look(lost) is True
    with closing(Database(place.db_path)) as db:
        has_run.remember(lost, db)
    assert "cannot write down that it ran here" in caplog.text
    place.db_path.unlink()  # but now nobody can tell whether there was one
    _put(place.uploads_dir / "x")
    assert not refusal(place.model_copy(update={"has_run_file": place.uploads_dir / "x/y"})).gone


def test_an_empty_database_in_the_place_of_the_right_one_counts_as_gone(place: Settings) -> None:
    database(place)
    assert has_run.look(place) is True  # a first installation, before its first account
    SIGNS["the note"](place)
    said = refusal(place)
    assert said.gone
    assert f"the database that is there holds no account: {place.db_path}." in str(said)


def test_the_sentence_says_what_to_do_and_what_not_to_remove(
    place: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(place.state_dir.with_name("nobody")))
    SIGNS["the note"](place)
    path = place.db_path
    guide = "in docs/install-source.md, or with Docker in docs/compose.md"
    whole = (
        f"crewhub ran here before, but its database is not there: {path}. It does not start, so that nothing new is"
        " written into an empty one. Is a disk not connected, or was the file moved? Put it back, and start again. Is it"
        f' lost? Put a backup back: "Putting a backup back" {guide}. Only to begin with nothing: "Beginning anew" {guide}.'
    )
    said = refusal(place)
    assert str(said) == whole
    assert said.short == f"Still no database at {path}; crewhub waits for it."
    service = refusal(place.model_copy(update={"service_profile": True}))
    assert "Put a backup back: crewhub service restore. " in str(service)
    assert str(service).endswith("Only to begin with nothing: crewhub service begin-anew.")
    _put(place.has_run_file, json.dumps({"database": "/old/crewhub.db", "since": DAY}))
    SIGNS["its last changes"](place)
    SIGNS["a copy that crewhub saved"](place)
    saved = f" A copy that crewhub saved itself is in {place.state_dir / 'crewhub-rescued-1'}."
    assert str(refusal(place)) == (  # before the backup: it is usually the newest
        whole.replace(
            " Is it lost? Put a",
            f"{saved} Is it lost? Look first at what crewhub saved itself: it is usually the newest. Or put a",
        )
        + " The last time it was in /old/crewhub.db. Do not remove crewhub.db-wal: it can hold your last changes."
    )
    home = place.state_dir.with_name("home")
    monkeypatch.setenv("HOME", str(home))
    _put(home / "crewhub-rescued-2/damaged.db")
    assert f" A damaged copy that crewhub saved itself is in {home / 'crewhub-rescued-2'}." in str(
        refusal(place)
    )


def test_the_log_says_it_whole_once_and_then_at_most_once_an_hour(
    place: Settings, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every try is a new process: only the file remembers."""
    SIGNS["an uploaded file"](place)  # no note yet: a start that is refused leaves one
    said, now = refusal(place), utcnow()

    def after(minutes: int) -> list[str]:
        caplog.clear()
        monkeypatch.setattr(has_run, "utcnow", lambda: now + timedelta(minutes=minutes))
        monkeypatch.setattr(
            has_run, "now_iso", lambda: has_run_iso(now + timedelta(minutes=minutes))
        )
        has_run.tell(place, refusal(place), typed=False)
        return caplog.messages

    assert after(0) == [str(said)]
    assert after(1) == after(59) == []
    assert after(61) == [said.short]
    assert after(62) == []
    monkeypatch.setattr("socket.gethostname", lambda: "a-new-container")  # with a log of its own
    assert after(63) == [str(said)]
    assert after(64) == []
    assert after(-600) == [said.short]  # a clock that was put back does not make it silent
    caplog.clear()
    has_run.tell(place, said, typed=True)
    assert caplog.messages == [str(said)]
    database(place, "a")  # it is back, and goes again: whole once more
    with closing(Database(place.db_path)) as db:
        has_run.remember(place, db)
    place.db_path.unlink()
    assert after(63) == [str(refusal(place))]


def has_run_iso(when: Any) -> str:
    return str(when.strftime("%Y-%m-%dT%H:%M:%S.000Z"))


def test_nothing_listens_when_the_database_is_gone(
    place: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """So the path in the sentence reaches the log and nobody who is not signed in."""
    SIGNS["the note"](place)

    def never(*_a: object, **_k: object) -> None:
        raise AssertionError("it listened, or took the lock")

    for name in ("bind_unix", "bind_tcp", "make_config"):
        monkeypatch.setattr(serve, name, never)
    monkeypatch.setattr(serve.owner_lock, "take_for", never)
    monkeypatch.setattr(serve, "Settings", lambda: place)
    monkeypatch.setattr("sys.argv", ["serve"])
    with pytest.raises(SystemExit) as stopped:
        serve.main()
    assert stopped.value.code == 7
    assert len(caplog.messages) == 1


def test_a_file_that_goes_away_after_the_look_is_not_made_anew(
    place: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    SIGNS["the note"](place)
    monkeypatch.setattr(has_run, "look", lambda _s: True)
    with pytest.raises(sqlite3.OperationalError):
        has_run.open_database(place)
    assert not place.db_path.exists()


def test_no_other_line_opens_the_database_of_the_installation() -> None:
    """A line that calls `Database` with that path makes an empty one when it is gone."""
    call = re.compile(rb"\bDatabase\(\s*(?:str\()?(?:\w+\.)*settings\.db_path")
    read = ((p, p.read_bytes()) for p in SRC.rglob("*.py"))
    may = ((p, text) for p, text in read if b"settings.db_path" in text and b"Database(" in text)
    found = {str(p.relative_to(SRC)) for p, text in may if call.search(text)}
    assert found == {"has_run.py"}


def anew(settings: Settings, typed: str = "BEGIN ANEW") -> tuple[bool, str]:
    said: list[str] = []
    return begin_anew.begin_anew(settings, lambda _q: typed, said.append), "\n".join(said)


@pytest.fixture
def cheap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The migrations are not what is asked here: one table stands for them."""
    monkeypatch.setattr(
        serve.backup_gate,
        "migrate",
        lambda conn, _s, _d: conn.execute("CREATE TABLE users (id)"),
    )


@pytest.mark.usefixtures("cheap")
def test_beginning_anew_throws_nothing_away_and_the_next_start_is_a_first_one(
    place: Settings,
) -> None:
    database(place)  # an empty one that an older version made
    for sign in SIGNS.values():
        sign(place)
    _put(place.state_dir / "intake-closed")
    had = {p.name: p.read_bytes() for p in place.state_dir.rglob("*") if p.is_file()}
    assert anew(place, "yes")[0] is False
    assert refusal(place).gone  # nothing was changed
    done, said = anew(place)
    assert done and "with an EMPTY database" in said
    (aside,) = place.state_dir.glob("before-anew-*")
    assert {p.name for p in aside.iterdir()} - {"crewhub.db-shm"} == {
        "crewhub.db", "crewhub.db-wal", "crewhub.db.new", "intake-closed"
    }  # fmt: skip
    after = {p.name: p.read_bytes() for p in place.state_dir.rglob("*") if p.is_file()}
    assert {n: after[n] for n in had if n not in (".owner.lock", "crewhub.db")} == {
        n: had[n] for n in had if n not in (".owner.lock", "crewhub.db")
    }
    (kept,) = place.uploads_dir.iterdir()  # inside: in a container only that folder is kept
    assert (kept / UPLOAD).exists() and (kept / "intake" / UPLOAD).exists()
    assert not place.has_run_file.exists()
    assert has_run.look(place) is True  # the new one, without an account


@pytest.mark.usefixtures("cheap")
@pytest.mark.parametrize("cut", ["_move", "serve.migrate_only"])
def test_beginning_anew_that_is_cut_off_leaves_a_start_that_refuses(
    place: Settings, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    SIGNS["the note"](place)
    SIGNS["its last changes"](place)

    def off(*_a: object, **_k: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(f"crewhub_loops.begin_anew.{cut}", off)
        with pytest.raises(KeyboardInterrupt):
            anew(place)
    assert refusal(place).gone
    assert anew(place)[0]  # and it can be done again


REFUSALS: dict[str, tuple[Callable[[Settings], object], str]] = {
    "accounts": (lambda s: database(s, "a"), "there is a database with accounts"),
    "no database": (lambda s: _put(s.db_path, "x" * 5000), "cannot be read"),
    "the folder is away": (lambda s: s.state_dir.rmdir(), "is not there"),
}


@pytest.mark.parametrize("what", REFUSALS)
def test_beginning_anew_refuses_what_may_be_a_database(place: Settings, what: str) -> None:
    make, words = REFUSALS[what]
    make(place)
    SIGNS["the note"](place)
    with pytest.raises(begin_anew.Refused, match=words):
        anew(place)
    assert place.has_run_file.exists()


def test_beginning_anew_waits_for_a_server_that_runs_and_for_a_person(
    place: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    SIGNS["the note"](place)
    running = owner_lock.take(place.state_dir, road="container")
    assert running is not None
    with pytest.raises(begin_anew.Refused, match="stop crewhub first"):
        anew(place)
    running.release()
    monkeypatch.setattr(begin_anew, "Settings", lambda: place)
    assert begin_anew.main() == 2  # no terminal here
    assert place.has_run_file.exists()


def test_beginning_anew_on_a_new_place_does_nothing(place: Settings) -> None:
    assert anew(place) == (
        False,
        "There is nothing here of an earlier database: just start crewhub.",
    )
    assert not place.db_path.exists()


def test_a_real_start_leaves_the_note_as_soon_as_there_is_an_account(place: Settings) -> None:
    state = build_state(place)
    try:
        has_run.remember(place, state.db)
        assert not place.has_run_file.exists()
    finally:
        state.db.close()


def test_a_note_that_nobody_can_read_through_is_still_a_note(place: Settings) -> None:
    place.has_run_file.write_text("[" * 100_000)
    assert refusal(place).gone
