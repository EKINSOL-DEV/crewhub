"""The project roles are on from the very first start of an empty database, and in no other."""

import json
import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops import has_run
from crewhub_loops.auth import users_cli
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, project_access, role_count_days, roles_switch
from crewhub_loops.seed import config_loader
from crewhub_loops.seed.config_loader import LEAD_PENDING_KEY, seed_all
from crewhub_loops.timeutil import now_iso
from roles_stand import FILES_FROM_BEFORE
from world_db import migrated

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
OWNER = "anna"
# every table that the first start writes in, and how many rows
WRITTEN = {
    "project_access_seed": 1, "global_features": 1, "audit_entries": 2, "principals": 4, "agents": 4,
    "projects": 1, "project_access_revisions": 1, "project_roles": 5, "events": 1, "meta": 3,
}  # fmt: skip


def empty() -> Database:
    db = Database(":memory:")
    migrated(db)
    return db


def start(db: Database, lead: str | None = "web-lead") -> str:
    return seed_all(db, GENERIC, lead_name=lead, lead_session=None if lead is None else "main").mode


def stand(db: Database) -> tuple[bool, str | None]:
    return project_access.is_seeded(db), project_access.position_or_none(db)


def rows(db: Database) -> dict[str, int]:
    return {t: db.query(f"SELECT count(*) AS n FROM {t}")[0]["n"] for t in WRITTEN}  # noqa: S608


def person(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'A', ?)",
            (OWNER, now_iso()),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
            (OWNER, now_iso()),
        )


@pytest.mark.parametrize("lead", ["web-lead", None])
def test_an_empty_database_starts_with_the_roles_on(
    lead: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    db = empty()
    with caplog.at_level(logging.INFO, "crewhub_loops.seed.config_loader"):
        assert start(db, lead) == "bootstrapped"
        first = rows(db)
        assert start(db, lead) == "marked"
    assert stand(db) == (True, "on")
    assert rows(db) == first  # the second start writes nothing about it
    assert [r.message for r in caplog.records if "project roles" in r.message] == [
        "The project roles are on: this is the first start of an empty database."
    ]
    assert not project_access.without_history(db)
    held = {(r["principal_id"], r["role"]) for r in db.query("SELECT * FROM project_roles")}
    assert (("web-lead", "lead_agent") in held) == (lead is not None)
    # the boundary holds because of the roles; its own setting is what it always was
    assert features.write_boundary_mode(db, owner_user_id=OWNER) == "on"
    own = features.get_global_feature(db, features.AGENT_WRITE_BOUNDARY)
    assert (own.value, own.revision) == ("log", 0)


def test_the_audit_log_says_that_crewhub_did_it_itself() -> None:
    db = empty()
    start(db)
    said = db.query(
        "SELECT actor_id, action, target_id, transition, evidence FROM audit_entries ORDER BY id"
    )
    marker = db.query("SELECT operation_id, seeded_by FROM project_access_seed")[0]
    assert marker["seeded_by"] == "system"
    assert [tuple(r)[:4] for r in said] == [
        ("system", "project-access.seed", marker["operation_id"], None),
        ("system", "feature.global.set", "roles_enforced", "off -> on"),
    ]
    assert [json.loads(r["evidence"]) for r in said] == [
        {"projects": 0, "granted": 0, "firstStart": True},
        {"revision": 1, "value": True, "firstStart": True},
    ]


def _an_agent(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES"
            " ('old-lead', 'agent', 'old-lead', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('old-lead', 'm', 'lead')"
        )


def _a_setting(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key, value, revision, updated_at, updated_by)"
            " VALUES ('consistency_comments', '\"on\"', 1, ?, 'system')",
            (now_iso(),),
        )


@pytest.mark.parametrize(
    ("before", "mode", "why"),
    [
        (person, "bootstrapped", "it holds people, tickets or messages"),
        (_an_agent, "adopted", "it holds projects or agents"),
        (_a_setting, "bootstrapped", "something stands in global_features"),
    ],
)
def test_a_database_that_holds_anything_keeps_them_off_and_the_log_says_why(
    before: Callable[[Database], None], mode: str, why: str, caplog: pytest.LogCaptureFixture
) -> None:
    db = empty()
    before(db)
    with caplog.at_level(logging.INFO, "crewhub_loops.seed.config_loader"):
        assert start(db) == mode
    assert stand(db) == (False, "off")
    assert config_loader._ROLES_OFF.format(why=why) in caplog.messages
    assert not db.query("SELECT 1 FROM audit_entries WHERE target_id = 'roles_enforced'")


def test_whoever_makes_the_first_account_by_command_reads_why_they_stay_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The command sets up no log, so Python itself prints what is a warning or worse."""
    db = empty()
    _a_setting(db)
    monkeypatch.setenv("CHL_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("CHL_CONFIG_DIR", str(GENERIC))
    monkeypatch.setattr(has_run, "open_database", lambda _: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(logging.root, "handlers", [])
    assert users_cli.main(["create", OWNER, "--role", "admin"]) == 0
    said = capsys.readouterr()
    why = "something stands in global_features"
    assert config_loader._ROLES_OFF.format(why=why) in said.err.splitlines()
    assert said.out == f"created {OWNER} (admin)\n"
    assert stand(db) == (False, "off")


@pytest.mark.parametrize("lead", ["web-lead", None])
def test_a_doubt_whether_it_is_empty_keeps_them_off_and_without_a_name_stops_the_start(
    lead: str | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db = empty()
    none = rows(db)

    def unreadable(conn: Any) -> list[str]:
        conn.execute("SELECT 1 FROM not_there")
        return []

    monkeypatch.setattr(config_loader, "installation_data", unreadable)
    with caplog.at_level(logging.INFO, "crewhub_loops.seed.config_loader"):
        if lead is None:  # going on would give the lead its default name for good
            with pytest.raises(sqlite3.OperationalError):
                start(db, lead)
            assert rows(db) == none
            monkeypatch.undo()
            start(db, lead)
            assert stand(db) == (True, "on")
            assert db.query("SELECT 1 FROM meta WHERE key = ?", (LEAD_PENDING_KEY,))
            return
        start(db, lead)
    assert stand(db) == (False, "off")
    assert "whether it is empty could not be read: OperationalError" in caplog.text


def test_the_breaks_below_are_every_row_that_a_first_start_writes() -> None:
    db = empty()
    none = rows(db)
    start(db)
    assert {t: n - none[t] for t, n in rows(db).items()} == WRITTEN
    tables = db.query(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE '%fts%'"
    )
    new = empty()
    changed = {
        r["name"]
        for r in tables
        if [tuple(x) for x in db.query(f"SELECT * FROM {r['name']}")]  # noqa: S608
        != [tuple(x) for x in new.query(f"SELECT * FROM {r['name']}")]  # noqa: S608
    }
    assert changed - {"sqlite_sequence"} == set(WRITTEN)


@pytest.mark.parametrize(
    ("table", "nth"), [(table, n) for table, written in WRITTEN.items() for n in range(written)]
)
def test_a_first_start_that_breaks_at_any_row_leaves_nothing_and_the_next_one_is_whole(
    table: str, nth: int
) -> None:
    db = empty()
    none = rows(db)
    with db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER cut BEFORE INSERT ON {table}"  # noqa: S608
            f" WHEN (SELECT count(*) FROM {table}) = {none[table] + nth}"
            " BEGIN SELECT RAISE(ABORT, 'cut'); END"
        )
    with pytest.raises(Exception, match="cut"):
        start(db)
    assert (rows(db), stand(db)) == (none, (False, "off"))
    with db.write() as conn:
        conn.execute("DROP TRIGGER cut")
    start(db)
    assert {t: n - none[t] for t, n in rows(db).items()} == WRITTEN
    assert stand(db) == (True, "on")


def test_no_day_on_log_counts_from_the_first_start() -> None:
    """Nobody put them on Log. Back on Log, the days begin with that click and not before it."""
    db = empty()
    start(db)
    person(db)
    assert role_count_days.on_log_since(db) is None
    turned = roles_switch.turn(db, None, "log", expected=1, actor_id=OWNER, owner_user_id=OWNER)
    click = db.query("SELECT ts FROM audit_entries ORDER BY id DESC LIMIT 1")[0]["ts"]
    since = role_count_days.on_log_since(db)
    assert turned == 2 and since is not None
    assert since.isoformat()[:19] == str(click)[:19]
    assert {m.id for m in roles_switch.missing(db)} >= {"log_days", "boundary"}


def test_the_owner_turns_them_off_and_the_boundary_follows_its_own_setting() -> None:
    db = empty()
    start(db)
    person(db)
    roles_switch.turn_off(db, None, actor_id=OWNER, owner_user_id=OWNER)
    assert stand(db) == (True, "off")
    assert features.write_boundary_mode(db, owner_user_id=OWNER) == "log"


def test_every_file_about_an_older_installation_stands_in_the_list() -> None:
    """A new one is seen here: such a file does not start as a new installation does."""
    say = {
        p.stem
        for p in Path(__file__).parent.glob("*.py")
        if "\nBEFORE_THE_ROLES = " in p.read_text()
    }
    assert say == set(FILES_FROM_BEFORE)
