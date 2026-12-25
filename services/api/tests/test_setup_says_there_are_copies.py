"""CL-962: who lost their work finds the page that sets up crewhub anew. It says that there are
copies of an earlier database: the day of the newest, and only while there is no account."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.earlier_copies import newest_day


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def put(file: Path, content: str = "work") -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(":memory:")
    with db.exclusive("test") as conn:
        conn.execute("CREATE TABLE principals (id TEXT, created_at TEXT)")
        conn.execute("INSERT INTO principals VALUES ('system', '2026-11-20T09:30:00.000Z')")
    yield db
    db.close()


@pytest.mark.parametrize(
    "name",
    [
        "state/backup/crewhub-20261118T023000Z.db",
        "state/backup/kept-3-before-41-roles-20261118T023000Z.db",
        "state/backup/before-41-plugins-at-41-20261118T023000Z.db",
        "backup/state-20261118-023000-daily/crewhub.db",
        "backup/crewhub-backup-2026.12.16-20261118T023000Z.tar",
        "backup/crewhub-backup-2026.12.16-20261118T023000Z-1.tar",  # two in one second
        "state/crewhub-rescued-20261118-023000/crewhub.db",
        "home/crewhub-rescued-20261118-023000/crewhub.db",  # the other disk was full
    ],
)
def test_the_newest_copy_from_before_this_database(tmp_path: Path, db: Database, name: str) -> None:
    assert newest_day(db, tmp_path / "state") is None
    put(tmp_path / name)
    put(tmp_path / name.replace("20261118", "20261001"))  # an older one
    put(tmp_path / name.replace("20261118", "20261121"))  # of the database of now
    assert newest_day(db, tmp_path / "state") == "2026-11-18"


@pytest.mark.parametrize(
    "name",
    [
        "state/backup/kept-3-damaged-before-41-roles-20261118T023000Z.db",
        "backup/uploads-20261118-023000.tar",  # no database in it
        "backup/.crewhub-20261118T023000Z.db",
        "backup/last-daily.json",
        "backup/state-20261118-023000-daily/service.json",  # no database in it
        "state/crewhub-rescued-20261118-023000/damaged.db",
    ],
)
def test_what_nobody_can_put_back_is_not_named(tmp_path: Path, db: Database, name: str) -> None:
    put(tmp_path / name)
    assert newest_day(db, tmp_path / "state") is None


@pytest.mark.parametrize(
    "name",
    [
        "state/backup/crewhub-20261118T023000Z.db",
        "backup/state-20261118-023000-daily/crewhub.db",
        "backup/crewhub-backup-2026.12.16-20261118T023000Z.tar",
        "state/crewhub-rescued-20261118-023000/crewhub.db",
    ],
)
def test_an_empty_file_is_no_copy(tmp_path: Path, db: Database, name: str) -> None:
    put(tmp_path / name, "")
    assert newest_day(db, tmp_path / "state") is None


@pytest.mark.parametrize(
    "name",
    ["state/backup/crewhub-20261119T023000Z.db", "backup/state-20261119-023000-daily/crewhub.db"],
)
def test_a_copy_of_an_empty_database_is_not_the_newest(
    tmp_path: Path, db: Database, name: str
) -> None:
    """Who began empty twice: the night between them made a copy too, and it holds no work."""
    put(tmp_path / name.replace("20261119", "20261118"))
    put(tmp_path / name, "")
    copy = sqlite3.connect(tmp_path / name)
    copy.execute("PRAGMA synchronous = OFF")
    copy.execute("CREATE TABLE users (principal_id TEXT)")
    copy.commit()
    assert newest_day(db, tmp_path / "state") == "2026-11-18"
    copy.execute("INSERT INTO users VALUES ('owner')")
    copy.commit()
    copy.close()
    assert newest_day(db, tmp_path / "state") == "2026-11-19"
