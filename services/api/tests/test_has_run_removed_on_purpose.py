"""CL-962: removing crewhub WITH the data and installing it again works without the sentence that the
database is gone. The removal leaves the uploaded files, by its own promise, and an uploaded file
points to an earlier database. So it says itself that this was on purpose, with an empty file in the
state folder. That file excuses uploaded files and nothing else."""

import os
import sqlite3
import tarfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
import service_backup
import service_fs

from crewhub_loops import half_journal, has_run
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings
from fake_service_fs import FakeFs
from test_has_run import database, refusal
from test_never_an_empty_database import SIGNS, UPLOAD, _put, journal, place  # noqa: F401
from test_service_commands import fake_tools  # noqa: F401
from test_service_purge import WORD, delete
from test_service_remove import IID, XS, World

# ruff: noqa: F811

MARK = "removed-on-purpose"
DB = XS / "state/crewhub.db"
FILE = XS / "uploads" / UPLOAD
ROADS = ["uninstall --purge-data", "purge-my-data"]
UPLOADED = ["an uploaded file", "an uploaded file, put aside", "a file of a request"]


def remove(w: World, road: str) -> int:
    return delete(w)[0] if road == "purge-my-data" else w.uninstall("--purge-data")


def world() -> World:
    w = World()
    w.put(FILE, "an uploaded file")
    return w


def keep_uploads(w: World) -> None:
    """`purge-my-data` takes the uploaded files too: here it is cut off right after the database."""
    plain = w.fs.remove_if

    def remove_if(path: Path, *rest: object) -> str:
        return "cut off" if XS / "uploads" in path.parents else plain(path, *rest)  # type: ignore[arg-type]

    w.fs.remove_if = remove_if  # type: ignore[method-assign,assignment]


def _copy(fs: FakeFs, folder: Path, to: Path) -> None:
    """What the removal left, on a real disk: the question reads one."""
    to.mkdir(parents=True)
    for name in fs.names(folder):
        entry = fs.lstat(folder / name)
        assert entry is not None
        if entry.kind == "dir":
            _copy(fs, folder / name, to / name)
        else:
            (to / name).write_bytes(fs.read_bytes(folder / name))


@pytest.mark.parametrize("road", ROADS)
def test_removed_with_the_data_and_installed_again_it_starts(road: str, tmp_path: Path) -> None:
    w = world()
    if road == "purge-my-data":
        keep_uploads(w)
    remove(w, road)
    assert w.left(FILE) and not w.left(DB)
    left = tmp_path / "data"
    _copy(w.fs, XS, left)
    (left / "state").mkdir(exist_ok=True)  # as the installer does
    again = Settings(state_dir=left / "state", uploads_dir=left / "uploads", service_profile=True)
    assert has_run.look(again) is False


@pytest.mark.parametrize("road", ROADS)
def test_it_is_written_before_anything_is_removed_and_with_the_lock_held(road: str) -> None:
    w = world()
    seen: list[tuple[int, int]] = []
    plain = service_fs.d_create

    def d_create(fs: FakeFs, path: Path, data: bytes, mode: int = 0o600) -> None:
        if path.name == MARK:
            seen.append((len(fs.removed), len(fs.locks)))
        plain(fs, path, data, mode)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service_fs, "d_create", d_create)
        remove(w, road)
    assert seen == [(0, 1)]


@pytest.mark.parametrize("answers", [("wrong",), ("",), (IID[:-1],), (IID, "no")])
def test_without_the_typed_install_id_it_is_never_written(answers: tuple[str, ...]) -> None:
    w = world()
    assert delete(w, *answers)[0] == 6
    assert not w.left(XS / "state" / MARK) and w.left(DB)
    if len(answers) == 1:
        w = world()
        w.answer = answers[0]
        assert w.uninstall("--purge-data") == 6
        assert not w.left(XS / "state" / MARK) and w.left(DB)


def test_a_dry_run_and_a_removal_that_keeps_the_data_do_not_write_it() -> None:
    for tty, flags in ((False, ["--purge-data"]), (True, [])):
        w = world()
        w.tty = tty
        assert w.uninstall(*flags) == 0
        assert not w.left(XS / "state" / MARK) and w.left(DB)


@pytest.mark.parametrize("road", ROADS)
def test_it_does_not_stay_beside_a_database_that_stayed(road: str) -> None:
    w = world()
    plain = w.fs.remove_if
    w.fs.remove_if = lambda path, *rest: "changed" if path == DB else plain(path, *rest)  # type: ignore[method-assign,assignment]
    remove(w, road)
    assert w.left(DB) and not w.left(XS / "state" / MARK)


def test_nothing_uploaded_is_left_so_there_is_nothing_to_excuse() -> None:
    w = world()
    assert delete(w, IID, WORD)[0] == 0
    assert not w.left(FILE) and not w.left(XS / "state" / MARK)


@pytest.mark.parametrize("what", UPLOADED)
def test_it_excuses_uploaded_files(place: Settings, what: str) -> None:
    SIGNS[what](place)
    assert refusal(place).gone
    (place.state_dir / MARK).touch()
    assert has_run.look(place) is False


STOPS: dict[str, Callable[[Settings], None]] = {
    **{name: put for name, put in SIGNS.items() if name not in UPLOADED},
    "-wal": lambda s: _put(s.state_dir / "crewhub.db-wal"),
    "-shm": lambda s: _put(s.state_dir / "crewhub.db-shm"),
    "-journal": lambda s: _put(s.state_dir / "crewhub.db-journal"),
    "an empty -wal": lambda s: _put(s.state_dir / "crewhub.db-wal", ""),
    "an empty -shm": lambda s: _put(s.state_dir / "crewhub.db-shm", ""),
    "an empty -journal": lambda s: _put(s.state_dir / "crewhub.db-journal", ""),
    # as `half_journal` makes them: one folder deeper
    "a kept copy": lambda s: _put(s.state_dir / f"{half_journal.KEPT}abcd1234/aside/crewhub.db"),
    "a half copy": lambda s: _put(s.state_dir / f"{half_journal.FOLDER}abcd1234/aside/crewhub.db"),
    "a copy to try": lambda s: _put(
        s.state_dir / f"{half_journal.FOLDER}abcd1234/trial/crewhub.db"
    ),
    "a half restore": lambda s: _put(s.state_dir / "crewhub.db.restoring"),
}


@pytest.mark.parametrize("what", STOPS)
def test_it_excuses_nothing_else(place: Settings, what: str) -> None:
    (place.state_dir / MARK).touch()
    SIGNS["an uploaded file"](place)
    assert has_run.look(place) is False
    STOPS[what](place)
    assert refusal(place).gone


@pytest.mark.parametrize(
    ("half", "goes_on"),
    [(journal(b""), True), (b"", True), (journal(b"x" * 4096), False), (b"x" * 600, False)],
    ids=["of a first start", "empty", "with pages of a database", "unreadable"],
)
def test_beside_an_empty_database_only_the_journal_of_a_first_start_goes_on(
    place: Settings, half: bytes, goes_on: bool
) -> None:
    """A first start after the removal can be cut off too. Another journal can hold a database."""
    (place.state_dir / MARK).touch()
    SIGNS["an uploaded file"](place)
    place.db_path.touch()
    (place.state_dir / "crewhub.db-journal").write_bytes(half)
    if goes_on:
        assert has_run.look(place) is False
    else:
        assert refusal(place).gone


def test_a_kept_copy_beside_the_file_that_a_link_goes_to_still_stops(place: Settings) -> None:
    (place.state_dir / MARK).touch()
    SIGNS["an uploaded file"](place)
    real = place.state_dir.parent / "disk/crewhub.db"
    _put(real, "")
    place.db_path.symlink_to(real)
    assert has_run.look(place) is False
    _put(real.parent / f"{half_journal.KEPT}abcd1234/aside/crewhub.db")
    assert refusal(place).gone


def test_a_kept_copy_is_a_sign_without_the_marker_too(place: Settings) -> None:
    STOPS["a kept copy"](place)
    assert refusal(place).gone


def test_a_database_with_an_account_is_opened_and_never_made_anew(place: Settings) -> None:
    (place.state_dir / MARK).touch()
    SIGNS["an uploaded file"](place)
    database(place, "a")
    assert has_run.look(place) is True


@pytest.mark.parametrize("odd", ["a folder", "a link", "with something in it"])
def test_only_an_empty_plain_file_of_that_name_excuses(place: Settings, odd: str) -> None:
    mark = place.state_dir / MARK
    SIGNS["an uploaded file"](place)
    if odd == "a folder":
        mark.mkdir()
    elif odd == "a link":
        (place.state_dir / "empty").touch()
        mark.symlink_to("empty")
    else:
        mark.write_text("x")
    assert refusal(place).gone


@pytest.mark.parametrize("noted", [True, False])
def test_the_first_account_removes_it(place: Settings, noted: bool) -> None:
    if not noted:  # an installation that keeps no note
        place = place.model_copy(update={"has_run_file": Path()})
    mark = place.state_dir / MARK
    mark.touch()
    SIGNS["an uploaded file"](place)
    database(place)
    with closing(Database(place.db_path)) as db:
        has_run.remember(place, db)
        assert mark.exists()
        with db.write() as conn:
            conn.execute("INSERT INTO users VALUES ('a')")
        has_run.remember(place, db)
    assert not mark.exists()
    for path in place.state_dir.iterdir():
        path.unlink()
    assert refusal(place).gone


def test_a_backup_never_takes_it_along(tmp_path: Path) -> None:
    xs = tmp_path / "xs"
    _put(xs / "uploads" / UPLOAD)
    (xs / "state").mkdir()
    (xs / "state" / MARK).touch()
    with closing(sqlite3.connect(xs / "state/crewhub.db")) as conn:
        conn.execute("CREATE TABLE users (id)")
        conn.execute("PRAGMA user_version=1")
    archive, _ = service_backup.make_archive(xs, version="1.0.0", commit="0" * 40, install_id=IID)
    service_backup.make_daily(xs)
    service_backup.make_uploads(xs)
    tars = list((xs / "backup").rglob("*.tar"))
    assert archive in tars and len(tars) == 2
    names = {name for tar in tars for name in tarfile.open(tar).getnames()}
    with tarfile.open(archive) as whole:
        inner = whole.extractfile(service_backup.UPLOADS)
        assert inner is not None
        names |= set(tarfile.open(fileobj=inner).getnames())
    names |= {name for _, folders, files in os.walk(xs / "backup") for name in folders + files}
    assert any(name.endswith(Path(UPLOAD).name) for name in names)
    assert not [name for name in names if MARK in name]


def test_the_two_sides_mean_the_same_file() -> None:
    import service_remove

    assert service_remove.REMOVED == has_run.REMOVED == MARK
