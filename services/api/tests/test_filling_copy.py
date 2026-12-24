"""CL-853: the copy from just before the first filling: whole, private, and the one from before."""

import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops import backup, checked_copy, filling_copy, migration_copy
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.settings import Settings
from first_filling import seed, sign_in

OWNER = Principal("ada", "user", "", "session", role="admin")


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "crewhub.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            "PRAGMA journal_mode=WAL; CREATE TABLE t (x); INSERT INTO t VALUES ('before');"
        )
    return path


def test_the_copy_is_from_before_the_write_that_holds_the_lock(database: Path) -> None:
    folder, db = database.parent / "backup", Database(database)
    copy = filling_copy.CopyBefore(database, folder)
    try:
        with db.write() as conn:
            name = copy.make()
            conn.execute("UPDATE t SET x = 'after'")
    finally:
        db.close()
    made = folder / name
    assert [p.name for p in folder.iterdir()] == [name] and made.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(made)) as conn:
        assert conn.execute("SELECT x FROM t").fetchall() == [("before",)]
    # no clean-up takes it: neither of the two that work in this folder knows the name
    assert not backup._births(folder) and not migration_copy._named(folder)
    copy.take_back()
    copy.take_back()
    assert not list(folder.iterdir())


@pytest.mark.parametrize("why", ["no room", "a bad copy", "a damaged database", "a file there"])
def test_without_a_good_copy_it_refuses_and_leaves_nothing(
    database: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    folder = database.parent / "backup"
    if why == "no room":
        monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=1 << 20))
    elif why == "a bad copy":
        whole = iter((False, True))
        monkeypatch.setattr(checked_copy, "is_whole", lambda _: next(whole))
    elif why == "a damaged database":
        monkeypatch.setattr(checked_copy, "is_whole", lambda _: False)
    else:
        folder.write_text("in the place of the folder")
    copy = filling_copy.CopyBefore(database, folder)
    with pytest.raises(ApiError) as refused:
        copy.make()
    assert (refused.value.code, refused.value.message) == ("unavailable", filling_copy.NO_COPY)
    assert copy.made is None and (why == "a file there" or not list(folder.iterdir()))


def test_half_a_copy_of_an_earlier_try_does_not_take_the_room(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = database.parent / "backup"
    folder.mkdir()
    half = folder / checked_copy.TMP
    half.write_text("half")
    room = shutil.disk_usage(folder)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: SimpleNamespace(free=0) if half.exists() else room
    )
    name = filling_copy.CopyBefore(database, folder).make()
    assert [p.name for p in folder.iterdir()] == [name]


@pytest.fixture
def app(project_db: Database, tmp_path: Path) -> Iterator[AppState]:
    """The usual small world, in a file."""
    path = tmp_path / "crewhub.db"
    with (
        project_db.exclusive("a test world in a file") as conn,
        closing(sqlite3.connect(path)) as target,
    ):
        conn.backup(target)
    state = AppState(Settings.model_construct(owner_user_id=OWNER.id), Database(path), Bus())
    sign_in(state, OWNER.id)
    yield state
    state.db.close()


def _rows(reader: Any) -> list[int]:
    tables = ("project_access_seed", "project_access_revisions", "project_roles", "audit_entries")
    return [reader.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables]  # noqa: S608


def _fill(app: AppState, copy: filling_copy.CopyBefore) -> None:
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    seed(app, OWNER, expected_version=version, copy=copy)


def test_the_filling_keeps_the_database_from_before_its_first_row(app: AppState) -> None:
    folder = Path(app.db.path).parent / "backup"
    copy = filling_copy.CopyBefore(Path(app.db.path), folder)
    _fill(app, copy)
    assert copy.made is not None
    with closing(sqlite3.connect(copy.made)) as before:
        assert _rows(before) == [0, 0, 0, 0]
        assert before.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
    with app.db.exclusive("a test looks") as now:
        assert 0 not in _rows(now)
    # a second one is refused before anything is copied
    again = filling_copy.CopyBefore(Path(app.db.path), folder)
    with pytest.raises(ApiError, match="already initialized"):
        _fill(app, again)
    assert again.made is None and list(folder.iterdir()) == [copy.made]


@pytest.mark.parametrize("why", ["no room", "a bad copy"])
def test_without_a_copy_not_one_row_is_written(
    app: AppState, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "no room":
        monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=1 << 20))
    else:
        whole = iter((False, True))
        monkeypatch.setattr(checked_copy, "is_whole", lambda _: next(whole))
    folder = Path(app.db.path).parent / "backup"
    with pytest.raises(ApiError, match="No good copy"):
        _fill(app, filling_copy.CopyBefore(Path(app.db.path), folder))
    with app.db.exclusive("a test looks") as now:
        assert _rows(now) == [0, 0, 0, 0]
    assert not list(folder.iterdir())
