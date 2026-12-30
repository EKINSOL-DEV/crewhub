"""Chat (the global feature `bubbles`) is on in a new installation; an install that already has people keeps what is stored."""

from contextlib import closing

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features
from crewhub_loops.timeutil import now_iso
from migration_snapshot import restore_prefix
from owner_id import OWNER_ID
from world_db import migrated


def _before(version: int) -> Database:
    db = Database(":memory:")
    with db.exclusive("Restore the clean migration prefix into a private test database") as conn:
        restore_prefix(conn, version)
    return db


def test_a_fresh_database_has_chat_on() -> None:
    with closing(Database(":memory:")) as db:
        migrated(db)
        assert features.get_global_feature(db, features.BUBBLES).value is True


def test_an_install_with_people_keeps_its_stored_value() -> None:
    with closing(_before(58)) as db:
        _a_person(db)
        migrated(db)
        assert features.get_global_feature(db, features.BUBBLES).value is False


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


def test_keep_your_leads_going_is_on_in_a_new_install_and_never_switched_in_an_old_one() -> None:
    """CL-455: fresh installs start with nudge. Existing people and stored choices are preserved."""
    with closing(Database(":memory:")) as fresh:
        migrated(fresh)
        assert features.get_global_feature(fresh, features.LANE_WAKES).value == "nudge"
        assert features.GLOBAL_REGISTRY[features.LANE_WAKES].default == "off"

    with closing(_before(82)) as old:
        _a_person(old)
        migrated(old)
        assert features.get_global_feature(old, features.LANE_WAKES).value == "off"
        assert features.get_global_feature(old, features.LANE_WAKES).revision == 0

    with closing(_before(82)) as kept:
        # A restored copy can contain a stored choice even without any people.
        with kept.write() as conn:
            conn.execute(
                "INSERT INTO global_features (key, value, revision, updated_at, updated_by)"
                " VALUES ('lane_wakes', '\"observe\"', 3, ?, 'system')",
                (now_iso(),),
            )
        migrated(kept)
        assert features.get_global_feature(kept, features.LANE_WAKES).value == "observe"
