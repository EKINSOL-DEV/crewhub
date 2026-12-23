"""CL-853: turning the project roles off closes Intake, and that is noted beside the database
(`intake_mark`). Off goes on when that note cannot be made."""

import logging
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops import fault_record
from crewhub_loops.auth.service import HOST, AuthService
from crewhub_loops.domain import intake_mark, project_access, roles_switch
from crewhub_loops.domain.tx import write_tx
from test_intake_mark import Place

OWNER = "anna"


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Place]:
    made = Place(tmp_path / "state")
    assert made.start()
    AuthService(made.db).create_user(OWNER, "Anna", "admin", None, acting=HOST)
    made.line("plugins.enable", plugin="intake", revision=1)
    with made.db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','x','t')")
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced','true','t',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (OWNER,),
        )
    assert made.right() and project_access.position(made.db) == "on"
    yield made
    made.stop()


def _off(place: Place) -> None:
    roles_switch.turn_off(place.db, None, actor_id=OWNER, owner_user_id=OWNER)
    assert project_access.position(place.db) == "off"
    row = place.db.query_one(
        "SELECT count(*) AS n FROM audit_entries WHERE action='feature.global.set'"
    )
    assert row["n"] == 1


def test_off_notes_beside_the_database_that_intake_is_closed(place: Place) -> None:
    before = place.file.lstat().st_ctime_ns
    _off(place)
    assert place.right() and place.file.lstat().st_ctime_ns != before


def test_off_goes_on_when_the_file_cannot_be_made(
    place: Place, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def full(*_: object, **__: object) -> int:
        raise OSError(28, "no space")

    monkeypatch.setattr(os, "open", full)
    with caplog.at_level(logging.ERROR):
        _off(place)
    monkeypatch.undo()
    assert not place.right() and "could not be made" in caplog.text
    assert place.start() and place.asked() == 1  # the next start asks an admin to choose again


@pytest.mark.parametrize("broken", ["the table is gone", "the row cannot go"])
def test_off_goes_on_when_the_note_in_the_database_fails(place: Place, broken: str) -> None:
    with place.db.exclusive("a test breaks the note") as conn:
        if broken == "the table is gone":
            conn.execute("PRAGMA legacy_alter_table = ON")
            conn.execute("ALTER TABLE meta RENAME TO gone")
        else:
            conn.execute(
                "CREATE TRIGGER no_note BEFORE DELETE ON meta"
                " BEGIN SELECT RAISE(ABORT, 'planted'); END"
            )
    _off(place)
    assert not place.file.exists()  # what is not noted is doubt, never "all is well"
    if broken == "the row cannot go":
        with place.db.exclusive("the note is whole again") as conn:
            conn.execute("DROP TRIGGER no_note")
        assert place.start() and place.asked() == 1  # so an admin chooses again


def test_off_goes_on_when_the_file_cannot_go_either(
    place: Place, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(*_: object, **__: object) -> None:
        raise PermissionError

    with place.db.exclusive("a test breaks the note") as conn:
        conn.execute("PRAGMA legacy_alter_table = ON")
        conn.execute("ALTER TABLE meta RENAME TO gone")
    monkeypatch.setattr(Path, "unlink", refused)
    with caplog.at_level(logging.ERROR):
        _off(place)
    assert "could not be removed" in caplog.text


def test_a_transaction_that_ended_saves_nothing_of_off(place: Place) -> None:
    with place.db.exclusive("a test breaks the note") as conn:
        conn.execute(
            "CREATE TRIGGER no_note BEFORE DELETE ON meta"
            " BEGIN SELECT RAISE(ROLLBACK, 'planted'); END"
        )
    with pytest.raises(sqlite3.Error):
        roles_switch.turn_off(place.db, None, actor_id=OWNER, owner_user_id=OWNER)
    assert project_access.position(place.db) == "on"
    told = []
    with pytest.raises(sqlite3.Error), write_tx(place.db) as tx:
        try:
            intake_mark.closing(tx)
        except sqlite3.Error:
            told.append("at once")  # before a later write could save on its own
            raise
    assert told == ["at once"]


def test_a_fault_after_the_file_went_does_not_say_that_nothing_was_saved(place: Place) -> None:
    with place.db.exclusive("a test breaks the note") as conn:
        conn.execute(
            "CREATE TRIGGER no_note BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'planted'); END"
        )
    record = fault_record.Record()
    token = fault_record._current.set(record)
    try:
        with pytest.raises(RuntimeError), write_tx(place.db) as tx:
            assert record.certain()
            intake_mark.closing(tx)
            raise RuntimeError("the closing fails after that")
    finally:
        fault_record._current.reset(token)
    assert not place.file.exists() and not record.certain()
