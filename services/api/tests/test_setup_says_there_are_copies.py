"""CL-962: who lost their work finds the page that sets up crewhub anew. It says that there are
copies of an earlier database: the day of the newest, and only while there is no account."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.earlier_copies import newest_day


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
        "backup/state-20261118-023000-daily",
        "backup/crewhub-backup-2026.12.16-20261118T023000Z.tar",
    ],
)
def test_the_newest_copy_from_before_this_database(tmp_path: Path, db: Database, name: str) -> None:
    for folder in ("state/backup", "backup"):
        (tmp_path / folder).mkdir(parents=True)
    assert newest_day(db, tmp_path / "state") is None
    (tmp_path / name).touch()
    (tmp_path / name.replace("20261118", "20261001")).touch()  # an older one
    (tmp_path / name.replace("20261118", "20261121")).touch()  # of the database of now
    assert newest_day(db, tmp_path / "state") == "2026-11-18"


@pytest.mark.parametrize(
    "name",
    [
        "state/backup/kept-3-damaged-before-41-roles-20261118T023000Z.db",
        "backup/uploads-20261118-023000.tar",  # no database in it
        "backup/.crewhub-20261118T023000Z.db",
        "backup/last-daily.json",
    ],
)
def test_what_nobody_can_put_back_is_not_named(tmp_path: Path, db: Database, name: str) -> None:
    (tmp_path / name).parent.mkdir(parents=True)
    (tmp_path / name).touch()
    assert newest_day(db, tmp_path / "state") is None
