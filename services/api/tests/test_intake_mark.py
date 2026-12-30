"""CL-856: an older copy of the database that is put back is noticed at the start, once."""

import ast
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.db.connection import Database, commit_guard, delegated_in_flight
from crewhub_loops.domain import audit, intake_mark, intake_reopened
from crewhub_loops.domain.tx import write_tx
from world_db import migrated

PROJECT = "alpha"


class Place:
    """A database on a disk that can be copied, and a server that starts and stops on it."""

    def __init__(self, home: Path) -> None:
        self.home, self.db = home, None

    @property
    def file(self) -> Path:
        return self.home / intake_mark.NAME

    def start(self) -> bool:
        self.stop()
        self.db = Database(self.home / "crewhub.db")
        migrated(self.db)
        self.mark = intake_mark.Mark(self.db)
        return self.mark.start()

    def stop(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def line(self, action: str, target: str = PROJECT, **evidence: Any) -> None:
        with write_tx(self.db) as tx:
            audit.record(
                tx,
                actor_id="system",
                action=action,
                target_id=target,
                evidence=evidence,
                outcome="done",
            )

    def off(self) -> None:
        self.line("plugins.disable", plugin="intake", revision=1)

    def asked(self) -> int:
        row = self.db.query_one(
            "SELECT count(*) AS n FROM audit_entries WHERE action = ?", (intake_mark.OLDER_COPY,)
        )
        return int(row["n"])

    def right(self) -> bool:
        return intake_mark._right(self.db, self.file)


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Place]:
    made = Place(tmp_path / "state")
    assert made.start()
    made.line("plugins.enable", plugin="intake", revision=1)
    yield made
    made.stop()


def _whole_folder(place: Place, aside: Path) -> None:
    shutil.rmtree(place.home)
    shutil.copytree(aside, place.home)


def _moved_in(place: Place, aside: Path) -> None:
    os.rename(place.home, place.home.with_name("old"))
    os.rename(aside, place.home)


def _database_only(place: Place, aside: Path) -> None:
    shutil.copy2(aside / "crewhub.db", place.home / "crewhub.db")


@pytest.mark.parametrize("back", [_whole_folder, _moved_in, _database_only])
def test_an_older_copy_is_noticed_once(place: Place, tmp_path: Path, back: Any) -> None:
    place.stop()
    shutil.copytree(place.home, tmp_path / "backup")
    assert place.start() and place.asked() == 0
    place.off()
    place.stop()
    back(place, tmp_path / "backup")
    assert place.start() and place.asked() == 1
    before = intake_reopened.closed(place.db, PROJECT)
    assert before.line > 0  # it counts as a closing in every project
    for _ in range(2):
        assert place.start() and place.asked() == 1
    assert intake_reopened.closed(place.db, PROJECT) == before


def test_ordinary_days_ask_nothing(place: Place, tmp_path: Path) -> None:
    for _ in range(2):
        place.off()
        assert place.start() and place.asked() == 0 and place.right()
    place.stop()
    shutil.copytree(place.home, tmp_path / "backup")  # making a backup changes nothing
    _database_only(place, tmp_path / "backup")  # nothing was closed since that copy
    assert place.start() and place.asked() == 0


@pytest.mark.parametrize("what", ["gone", "folder", "link", "chmod"])
def test_what_cannot_be_told_asks_and_the_start_goes_on(place: Place, what: str) -> None:
    if what == "chmod":
        place.file.chmod(0o640)
    else:
        place.file.unlink()
    if what == "folder":
        place.file.mkdir()
    if what == "link":
        place.file.symlink_to("crewhub.db")
    assert place.start() and place.asked() == 1
    assert place.right() is (what != "folder")  # somebody's folder stays where it is
    assert (place.home / "crewhub.db").is_file()


def test_the_first_start_without_intake_says_nothing(tmp_path: Path) -> None:
    place = Place(tmp_path / "state")
    assert place.start() and place.asked() == 0 and place.right()
    assert place.file.stat().st_size == 0 and place.file.stat().st_mode & 0o777 == 0o600
    place.stop()


def test_a_stop_between_the_closing_and_the_file_is_doubt(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(intake_mark, "renew", lambda db: True)
        place.off()
    assert place.file.is_file() and intake_mark.missing(place.db, place.db)
    assert place.start() and place.asked() == 1


def test_a_closing_taken_back_changes_nothing(place: Place) -> None:
    with pytest.raises(ZeroDivisionError), write_tx(place.db) as tx:
        tx.emit("project.archived", actor_id="system", project_id=None)
        raise ZeroDivisionError
    assert place.right()


def test_a_full_disk_stops_no_closing_and_is_tried_again_each_hour(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [10_000.0]
    monkeypatch.setattr(intake_mark.time, "monotonic", lambda: now[0])
    real, tries = os.open, []

    def full(path: Any, *rest: Any) -> int:
        tries.append(path)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(intake_mark.os, "open", full)
    place.off()
    assert intake_reopened.closed(place.db, PROJECT).line > 0  # closed all the same
    assert intake_mark.missing(place.db, place.db) and not place.file.exists()
    place.mark.sweep()
    place.mark.sweep()
    assert len(tries) == 2  # the closing itself and the first round
    monkeypatch.setattr(intake_mark.os, "open", real)
    place.mark.sweep()
    assert intake_mark.missing(place.db, place.db)
    now[0] += intake_mark.AGAIN_S
    place.mark.sweep()
    assert place.right() and not intake_mark.missing(place.db, place.db)


def test_whatever_stops_the_file_the_closing_that_is_saved_gives_no_error(place: Place) -> None:
    """As when an identity migration begins just between the two saves."""
    saves: list[int] = []

    def guard(_: Any) -> None:
        saves.append(1)
        if len(saves) == 2:
            raise RuntimeError("frozen")

    token = commit_guard.set(guard)
    try:
        place.off()
    finally:
        commit_guard.reset(token)
    assert len(saves) == 2 and intake_mark.missing(place.db, place.db)
    assert intake_reopened.closed(place.db, PROJECT).line > 0


def test_doubt_that_no_start_has_seen_is_not_taken_away(place: Place, tmp_path: Path) -> None:
    """The older database is back, and an account is changed with the command before the start."""
    place.stop()
    shutil.copytree(place.home, tmp_path / "backup")
    place.start()
    place.off()
    place.stop()
    _database_only(place, tmp_path / "backup")
    place.db = Database(place.home / "crewhub.db")
    place.line("users.update", "ada", changed=["role"])
    assert place.start() and place.asked() == 1


def test_doubt_that_cannot_be_saved_keeps_intake_off_and_is_asked_again(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    place.file.unlink()

    def broken(*_: Any, **__: Any) -> int:
        raise RuntimeError("no line")

    with monkeypatch.context() as patch:
        patch.setattr(audit, "record", broken)
        assert not place.start()
    place.off()
    place.mark.sweep()
    assert not place.right()
    assert place.start() and place.asked() == 1


def test_a_confirmed_request_of_an_agent_leaves_the_file_to_the_round(place: Place) -> None:
    class Once:
        def begin(self, conn: Any) -> None: ...
        def finish(self, conn: Any, state: None) -> None: ...

    token = delegated_in_flight.set(Once())
    try:
        place.off()
    finally:
        delegated_in_flight.reset(token)
    assert intake_mark.missing(place.db, place.db)
    place.mark.sweep()
    assert place.right()


def test_everything_that_closes_renews_the_file() -> None:
    """The lines `intake_reopened` counts and the ones that renew the file are the same."""
    said = intake_reopened._LINES + intake_reopened._EVENTS
    words = {w for w in said.split("'") if "." in w and " " not in w and "$" not in w}
    ours = intake_mark._OF_THE_PLUGIN | intake_mark._BY_TARGET.keys() | {"users.update"}
    assert words == ours | intake_mark.EVENTS
    for action in ours:
        target = intake_mark._BY_TARGET.get(action, PROJECT)
        assert intake_mark.closes(action, target, {"plugin": "intake"}), action
    assert not intake_mark.closes("plugins.disable", PROJECT, {"plugin": "other"})
    assert not intake_mark.closes("feature.global.set", "other", {})


def test_the_start_looks_before_the_plugins_answer() -> None:
    source = (Path(intake_mark.__file__).parents[1] / "plugins/loader.py").read_text()
    assert ast.parse(source) and source.index("mark.start()") < source.index("intake_package.bind(")
