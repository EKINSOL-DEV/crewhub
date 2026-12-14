"""CL-491.2 PR-2d (the coordinator's requirement 1): the repository's root config/ no longer holds agents.yaml, projects.yaml or
users.yaml, and a start on such a seed folder (the image's /app/config, which production names) must not depend on them. Proven on a
COPY of the real config/ (a copy: the tests' own reader serves the fixture world for the root folder itself, conftest.py), in memory:
  * an existing, marked database: the start seeds, opens neither register, and every user and agent is still there;
  * an existing database from before the marker: it is adopted unchanged, the report of the missing files is a warning, not a stop;
  * a FRESH empty database is refused before anything is written (the coordinator's requirement 2: production never bootstraps from
    files; a fresh production database is a restore)."""

import shutil
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.seed.config_loader import ADOPTED_KEY, ConfigError, seed_all
from crewhub_loops.timeutil import now_iso

CONFIG = Path(__file__).resolve().parents[3] / "config"
GENERIC = CONFIG / "generic"
REGISTERS = ("agents.yaml", "projects.yaml", "users.yaml")


@pytest.fixture(scope="module")
def root_copy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("seed") / "config"
    shutil.copytree(CONFIG, folder, ignore=shutil.ignore_patterns("generic"))
    return folder


def _counts(db: Database) -> tuple[int, int, int]:
    row = db.query_one(
        "SELECT (SELECT count(*) FROM users) AS u, (SELECT count(*) FROM agents) AS a,"
        " (SELECT count(*) FROM projects) AS p"
    )
    return int(row["u"]), int(row["a"]), int(row["p"])


def _existing() -> Database:
    """A database that is already in use: seeded once (generic), plus a person the owner made."""
    db = Database(":memory:")
    migrate(db.conn)
    seed_all(db, GENERIC, lead_name="atlas", lead_session="main")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ada', 'user', 'Ada', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', ?)",
            (now_iso(),),
        )
    return db


def test_the_root_config_holds_no_register(root_copy: Path) -> None:
    assert [name for name in REGISTERS if (CONFIG / name).exists()] == []
    assert [name for name in REGISTERS if (root_copy / name).exists()] == []


def test_a_marked_database_starts_on_it_and_keeps_every_user_and_agent(root_copy: Path) -> None:
    db = _existing()
    before = _counts(db)
    assert before[0] >= 1 and before[1] >= 1
    assert seed_all(db, root_copy, lead_name="atlas", lead_session="main").mode == "marked"
    assert _counts(db) == before


def test_a_database_from_before_the_marker_is_adopted_unchanged(root_copy: Path) -> None:
    db = _existing()
    with db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (ADOPTED_KEY,))
    before = _counts(db)
    assert seed_all(db, root_copy, lead_name="atlas", lead_session="main").mode == "adopted"
    assert _counts(db) == before
    assert db.query_one("SELECT 1 FROM meta WHERE key = ?", (ADOPTED_KEY,)) is not None


def test_a_fresh_database_is_not_bootstrapped_from_it(root_copy: Path) -> None:
    db = Database(":memory:")
    migrate(db.conn)
    with pytest.raises(ConfigError, match="agents.yaml: not in the seed folder"):
        seed_all(db, root_copy, lead_name="atlas", lead_session="main")
    assert _counts(db) == (0, 0, 0)
    assert db.query_one("SELECT 1 FROM meta WHERE key = ?", (ADOPTED_KEY,)) is None
