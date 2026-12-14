"""Chat (the global feature `bubbles`) is on in a new installation; an install that already has people keeps what is stored."""

import shutil
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import MIGRATIONS_DIR, migrate
from crewhub_loops.domain import features
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


def test_a_fresh_database_has_chat_on(tmp_path: Path) -> None:
    db = Database(":memory:")
    migrate(db.conn)
    assert features.get_global_feature(db, features.BUBBLES).value is True


def test_an_install_with_people_keeps_its_stored_value(tmp_path: Path) -> None:
    before = tmp_path / "before"
    before.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("0[0-5][0-9]_*.sql")):
        if int(path.name[:3]) <= 58:
            shutil.copy(path, before / path.name)
    db = Database(":memory:")
    migrate(db.conn, before)  # an install as it was before this migration: the seeded 'false'
    with db.write() as conn:
        now = now_iso()
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
    migrate(db.conn)  # the new migration: it finds a person and changes nothing
    assert features.get_global_feature(db, features.BUBBLES).value is False


def _before(tmp_path: Path, last: int) -> Path:
    folder = tmp_path / f"before{last}"
    folder.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql")):
        if int(path.name[:3]) <= last:
            shutil.copy(path, folder / path.name)
    return folder


def _a_person(db: Database) -> None:
    with db.write() as conn:
        now = now_iso()
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )


def test_keep_your_leads_going_is_on_in_a_new_install_and_never_switched_in_an_old_one(
    tmp_path: Path,
) -> None:
    """CL-455: lane wakes (mode nudge) is seeded for a fresh database only; an install with people and no stored value keeps the code default (off), a stored value stays."""
    fresh = Database(":memory:")
    migrate(fresh.conn)
    assert features.get_global_feature(fresh, features.LANE_WAKES).value == "nudge"
    assert (
        features.GLOBAL_REGISTRY[features.LANE_WAKES].default == "off"
    )  # the code default is untouched
    old = Database(":memory:")
    before = _before(tmp_path, 82)
    migrate(old.conn, before)
    _a_person(old)
    migrate(old.conn)  # the new migration finds a person
    assert features.get_global_feature(old, features.LANE_WAKES).value == "off"
    assert features.get_global_feature(old, features.LANE_WAKES).revision == 0  # nothing was stored
    kept = Database(":memory:")
    migrate(kept.conn, before)
    with (
        kept.write() as conn
    ):  # a stored choice on a database without people (as a test or a restored copy could have)
        conn.execute(
            "INSERT INTO global_features (key, value, revision, updated_at, updated_by)"
            " VALUES ('lane_wakes', '\"observe\"', 3, ?, 'system')",
            (now_iso(),),
        )
    migrate(kept.conn)
    assert features.get_global_feature(kept, features.LANE_WAKES).value == "observe"
