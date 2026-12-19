"""CL-312 step 7 (c): migration 073 REBUILDS `automations` (the CHECK on `when_type` gains 'assigned'): a database WITH rows
(an automation, its revision and a run) keeps all of them, the foreign keys of the two children still name `automations`, and
`PRAGMA foreign_key_check` finds nothing. Also the proof why the old table is not renamed first."""

import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.db.migrate import MIGRATIONS_DIR, migrate
from owner_id import OWNER_ID
from world_db import on_conn

LATEST = max(int(path.name.split("_")[0]) for path in MIGRATIONS_DIR.glob("*.sql"))
_templates: dict[int, sqlite3.Connection] = {}


def _template(version: int) -> sqlite3.Connection:
    with tempfile.TemporaryDirectory() as tmp:
        old = Path(tmp)
        for path in MIGRATIONS_DIR.glob("*.sql"):
            if int(path.name.split("_")[0]) <= version:
                shutil.copy(path, old / path.name)
        template = sqlite3.connect(":memory:", isolation_level=None)
        template.execute("PRAGMA foreign_keys = ON")
        assert migrate(template, old) == version
        return template


# CL-466: the real migration runner builds the database as it was at each version the tests start from ONCE, when this module is collected (70 ms per version: it was charged to the
# first test of each); every test gets its own copy (sqlite backup).
_templates.update({v: _template(v) for v in (50, 72, 73, LATEST)})


def database_at(version: int, tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _templates[version].backup(conn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def test_the_rebuild_keeps_every_row_and_the_children_point_at_the_new_table(
    tmp_path: Path,
) -> None:
    conn = database_at(72, tmp_path)
    now = "2026-01-01T00:00:00.000Z"
    conn.execute(
        f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'N', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
        f" VALUES ('pr_1', 'p', 'P', 'P', '{OWNER_ID}', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at, status_changed_at)"
        f" VALUES ('tk_1', 'P-1', 'pr_1', 1, 'T', 'task', 'backlog', '{OWNER_ID}', ?, ?, ?)",
        (now, now, now),
    )
    for ident, change_of in (
        ("au_1", None),
        ("au_2", "au_1"),
    ):  # the second one uses the self reference
        conn.execute(
            "INSERT INTO automations (id, project_id, name, state, when_type, actions_json, change_of,"
            f" created_by, created_at, updated_by, updated_at) VALUES (?, 'pr_1', ?, 'on', 'created', '[]', ?, '{OWNER_ID}', ?, '{OWNER_ID}', ?)",
            (ident, ident, change_of, now, now),
        )
    conn.execute(
        "INSERT INTO automation_revisions (automation_id, version, actor_id, ts, before_json, after_json)"
        f" VALUES ('au_1', 1, '{OWNER_ID}', ?, NULL, '{{}}')",
        (now,),
    )
    conn.execute(
        "INSERT INTO automation_runs (id, automation_id, project_id, ticket_id, event_seq, ts, outcome)"
        " VALUES ('ur_1', 'au_1', 'pr_1', 'tk_1', 1, ?, 'ok')",
        (now,),
    )
    before = [tuple(r) for r in conn.execute("SELECT * FROM automations ORDER BY rowid")]
    with pytest.raises(sqlite3.IntegrityError):  # the old CHECK refuses the new value
        conn.execute(
            "INSERT INTO automations (id, project_id, name, state, when_type, actions_json, created_by, created_at,"
            f" updated_by, updated_at) VALUES ('au_x', 'pr_1', 'x', 'on', 'assigned', '[]', '{OWNER_ID}', ?, '{OWNER_ID}', ?)",
            (now, now),
        )
    migrate(conn)  # the real chain: 073 (and whatever follows)
    assert [tuple(r) for r in conn.execute("SELECT * FROM automations ORDER BY rowid")] == before
    assert conn.execute("SELECT COUNT(*) FROM automation_revisions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM automation_runs").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    for child in (
        "automation_revisions",
        "automation_runs",
        "automations",
    ):  # still the NAME `automations`
        assert {
            r["table"]
            for r in conn.execute(f"PRAGMA foreign_key_list({child})")
            if r["from"] in ("automation_id", "change_of")
        } == {"automations"}
    conn.execute(
        "INSERT INTO automations (id, project_id, name, state, when_type, actions_json, created_by, created_at,"
        f" updated_by, updated_at) VALUES ('au_3', 'pr_1', 'x', 'on', 'assigned', '[]', '{OWNER_ID}', ?, '{OWNER_ID}', ?)",
        (now, now),
    )  # the new value is stored now
    assert {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='automations'"
        )
    } >= {"idx_automations_project"}
    with pytest.raises(sqlite3.IntegrityError):  # the revision table is still append-only
        conn.execute("DELETE FROM automation_revisions")


def test_renaming_the_old_table_first_would_have_rewritten_the_childrens_keys() -> None:
    """Why 073 does not rename first (SQLite's default rename rewrites the foreign keys that point at the table)."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE p (id TEXT PRIMARY KEY); CREATE TABLE child (id TEXT PRIMARY KEY, p_id TEXT REFERENCES p(id));"
        "ALTER TABLE p RENAME TO p_old;"
    )
    assert conn.execute("PRAGMA foreign_key_list(child)").fetchone()[2] == "p_old"


def test_a_migration_that_leaves_a_dangling_foreign_key_is_rolled_back_whole(
    tmp_path: Path,
) -> None:
    """The runner checks `PRAGMA foreign_key_check` INSIDE the batch, before COMMIT. On a bare connection (SQLite's default
    `foreign_keys = OFF`) a deferred key enforces nothing at COMMIT, so only this check catches a rebuild that left a child dangling."""
    old = tmp_path / "chain"
    old.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        if int(path.name.split("_")[0]) <= 72:
            shutil.copy(path, old / path.name)
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _templates[72].backup(
        conn
    )  # the database at 72, built once (the files above are what the next runs read)
    (old / "073_dangling.sql").write_text(
        "CREATE TABLE brand_new (id INTEGER PRIMARY KEY);\n"
        "INSERT INTO automation_revisions (automation_id, version, actor_id, ts) VALUES ('au_gone', 1, 'system', 'now');\n"
    )
    assert (
        conn.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    )  # the runner works with the connection it is given
    with pytest.raises(
        RuntimeError, match=r"dangling foreign key.*automation_revisions row \d+ -> automations"
    ):
        migrate(conn, old)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 72  # nothing applied
    assert (
        conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'brand_new'").fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM automation_revisions").fetchone()[0] == 0
    assert not conn.in_transaction


def test_a_dangling_row_that_was_already_there_does_not_block_the_batch(tmp_path: Path) -> None:
    """An old (desktop) database may hold a dangling key from before: it is the BASELINE, not this batch's doing."""
    old = tmp_path / "chain"
    old.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        if int(path.name.split("_")[0]) <= 72:
            shutil.copy(path, old / path.name)
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _templates[72].backup(
        conn
    )  # the database at 72, built once (the files above are what the next runs read)
    conn.execute(  # a row whose parent never existed (foreign_keys is OFF here), from before
        "INSERT INTO automation_revisions (automation_id, version, actor_id, ts) VALUES ('au_old', 1, 'system', 'then')"
    )
    (old / "073_fine.sql").write_text("CREATE TABLE brand_new (id INTEGER PRIMARY KEY);\n")
    assert migrate(conn, old) == 73  # still migrates
    assert (
        conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'brand_new'").fetchone()[0]
        == 1
    )
    (old / "074_worse.sql").write_text(
        "INSERT INTO automation_revisions (automation_id, version, actor_id, ts) VALUES ('au_new', 1, 'system', 'now');\n"
    )
    with pytest.raises(
        RuntimeError, match=r"1 new dangling foreign key"
    ):  # only the NEW one is refused
        migrate(conn, old)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 73


def test_075_turns_the_when_type_check_into_a_lookup_table_and_keeps_every_row(
    tmp_path: Path,
) -> None:
    """CL-312 step 7 (a), migration 075 (the LAST rebuild): `automations.when_type` is a foreign key to `automation_when_types`;
    a new trigger is an INSERT there, never a rebuild. Rows survive, the children still name `automations`, fk_check is empty."""
    conn = database_at(73, tmp_path)
    now = "2026-01-01T00:00:00.000Z"
    conn.execute(
        f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'N', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
        f" VALUES ('pr_1', 'p', 'P', 'P', '{OWNER_ID}', ?, ?)",
        (now, now),
    )
    for ident, when in (("au_1", "created"), ("au_2", "assigned")):
        conn.execute(
            "INSERT INTO automations (id, project_id, name, state, when_type, actions_json, created_by, created_at,"
            f" updated_by, updated_at) VALUES (?, 'pr_1', ?, 'on', ?, '[]', '{OWNER_ID}', ?, '{OWNER_ID}', ?)",
            (ident, ident, when, now, now),
        )
    conn.execute(
        "INSERT INTO automation_revisions (automation_id, version, actor_id, ts, before_json, after_json)"
        f" VALUES ('au_1', 1, '{OWNER_ID}', ?, NULL, '{{}}')",
        (now,),
    )
    before = [tuple(r) for r in conn.execute("SELECT * FROM automations ORDER BY rowid")]
    migrate(conn)
    assert [tuple(r) for r in conn.execute("SELECT * FROM automations ORDER BY rowid")] == before
    assert conn.execute("SELECT COUNT(*) FROM automation_revisions").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert {r[0] for r in conn.execute("SELECT id FROM automation_when_types")} == {
        "created",
        "assigned",
        "moved",
        "archived",
        "release_published",
        "quiet",
    }
    keys = {r["from"]: r["table"] for r in conn.execute("PRAGMA foreign_key_list(automations)")}
    assert keys["when_type"] == "automation_when_types" and keys["change_of"] == "automations"
    assert (
        "CHECK"
        not in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'automations'")
        .fetchone()[0]
        .split("when_type")[1]
        .split(",")[0]
    )
    insert = (
        "INSERT INTO automations (id, project_id, name, state, when_type, actions_json, created_by, created_at,"
        f" updated_by, updated_at) VALUES ('au_x', 'pr_1', 'x', 'on', ?, '[]', '{OWNER_ID}', ?, '{OWNER_ID}', ?)"
    )
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(insert, ("quiet", now, now))  # seeded
    with pytest.raises(sqlite3.IntegrityError):  # not in the lookup table yet
        conn.execute(insert.replace("'au_x'", "'au_y'"), ("later", now, now))
    conn.execute(
        "INSERT INTO automation_when_types (id) VALUES ('later')"
    )  # a later type: an INSERT
    conn.execute(insert.replace("'au_x'", "'au_y'"), ("later", now, now))


def _settings(tmp_path: Path, db_path: Path) -> Any:
    from crewhub_loops.settings import Settings

    return Settings(
        state_dir=tmp_path,
        db_path=db_path,
        uploads_dir=tmp_path / "uploads",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )


def _seeded_rows(db: sqlite3.Connection) -> int:
    """How many rows hold the id migration 024 seeds (CL-491 review: by id, not by a folder's prefix, so the assertion
    still means "the seeded row is gone" whatever folder 024 writes)."""
    from crewhub_loops.db.migrate import SEEDED_ACCOUNT

    return int(
        db.execute(
            "SELECT COUNT(*) FROM claude_accounts WHERE id = ?", (SEEDED_ACCOUNT[0],)
        ).fetchone()[0]
    )


# CL-444 (split in CL-466: one case per test, each under 50 ms)
def test_a_fresh_database_through_the_servers_own_start_keeps_no_path_of_the_machine(
    tmp_path: Path,
) -> None:
    """CL-444: migration 024 seeds `Account 2 (flowz)` with a folder (`SEEDED_ACCOUNT`). The server removes that row from a FRESH
    database only (schema version 0 before the migrations), never because of what the disk shows (the prod container cannot see the
    folder); a database that existed before the start keeps it. In memory / a temp file; no real folder is looked at."""
    from crewhub_loops.api.main import build_state

    fresh = build_state(_settings(tmp_path, tmp_path / "fresh.db"))
    assert on_conn(fresh.db, _seeded_rows) == 0
    assert (
        fresh.db.conn.execute("SELECT id FROM claude_accounts").fetchall()[0][0] == 1
    )  # the standard account stays
    fresh.db.close()


def test_a_database_made_by_an_admin_tool_first_keeps_no_path_and_the_server_later_settles_nothing(
    tmp_path: Path,
) -> None:
    # the admin tools open the database too, and on an install where one runs before the server it is created THERE
    from crewhub_loops.api.main import build_state
    from crewhub_loops.auth.cli_common import open_db

    by_cli = open_db(_settings(tmp_path, tmp_path / "by_cli.db"))
    assert (
        on_conn(by_cli, _seeded_rows) == 0
        and by_cli.conn.execute("SELECT COUNT(*) FROM claude_accounts").fetchone()[0] == 1
    )
    by_cli.close()
    started = build_state(
        _settings(tmp_path, tmp_path / "by_cli.db")
    )  # the server later: version > 0, nothing to settle, still none
    assert on_conn(started.db, _seeded_rows) == 0
    started.db.close()


@pytest.mark.parametrize(("name", "version"), [("latest.db", LATEST), ("older.db", 50)])
def test_an_existing_database_keeps_the_seeded_row_unchanged(
    tmp_path: Path, name: str, version: int
) -> None:
    """The case of prod, whose container cannot see the folder: a schema version > 0 before the start keeps the seeded row, with nothing referring to it. Once at the latest
    version, once at an older one that the start migrates. The file is a copy of the database as it was at `version` (built once per run)."""
    from crewhub_loops.api.main import build_state
    from crewhub_loops.db.migrate import SEEDED_ACCOUNT

    path = tmp_path / name
    source = database_at(version, tmp_path)
    assert (
        tuple(
            source.execute(
                "SELECT id, label, config_dir FROM claude_accounts WHERE id = 2"
            ).fetchone()
        )
        == SEEDED_ACCOUNT
    )  # the database exists, with the row migration 024 seeded
    target = sqlite3.connect(path, isolation_level=None)
    source.backup(target)
    target.close()
    kept = build_state(_settings(tmp_path, path))
    row = kept.db.conn.execute(
        "SELECT id, label, config_dir FROM claude_accounts WHERE id = 2"
    ).fetchone()
    assert tuple(row) == SEEDED_ACCOUNT, name  # id, label and folder, unchanged
    assert kept.db.conn.execute("SELECT COUNT(*) FROM claude_accounts").fetchone()[0] == 2
    kept.db.close()


def test_the_seeded_account_is_settled_only_when_it_is_exactly_the_seeded_row_and_nothing_refers_to_it() -> (
    None
):
    from crewhub_loops.db.migrate import SEEDED_ACCOUNT, settle_seeded_account

    def fresh_memory() -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        migrate(conn)
        return conn

    memory = fresh_memory()
    assert (
        tuple(
            memory.execute(
                "SELECT id, label, config_dir FROM claude_accounts WHERE id = 2"
            ).fetchone()
        )
        == SEEDED_ACCOUNT
    )
    renamed = fresh_memory()
    renamed.execute("UPDATE claude_accounts SET label = 'Mine' WHERE id = 2")
    assert settle_seeded_account(renamed) is False  # not exactly the seeded row any more
    used = fresh_memory()
    used.execute(
        "INSERT INTO policy_overrides (id, scope, scope_ref, account_id, reason, until, set_by, created_at)"
        " VALUES ('p', 'account', '2', 2, 'x', '2099-01-01T00:00:00Z', 'system', '2026-01-01T00:00:00Z')"
    )
    assert settle_seeded_account(used) is False  # something refers to the account
    assert settle_seeded_account(memory) is True and _seeded_rows(memory) == 0
    assert settle_seeded_account(memory) is False  # idempotent
