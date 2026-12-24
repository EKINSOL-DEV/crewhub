"""CL-853 S2: the stored project access cannot be rewritten by any key, the installation's state is a
stored fact, and only a human admin's session reads it. In memory: the migrated snapshot database
and the real router with a swapped caller. Rule 1 of the test rules: these rows are data that can
break, and their tables can only be widened by a rebuild."""

import sqlite3
from types import SimpleNamespace
from typing import Any, Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError, install_error_handlers
from crewhub_loops.api.routers import project_access as router
from crewhub_loops.api.state import get_state
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import project_access
from crewhub_loops.domain.tx import Tx

SEED = "INSERT {} INTO project_access_seed VALUES (1, 'seed1', 'ada', 't')"
REV = (
    "INSERT {} INTO project_access_revisions (project_id, revision, operation_id, plan_kind,"
    " saved_by, saved_at) VALUES ('pr_1', ?, ?, ?, 'ada', 't')"
)
ROLE = (
    "INSERT {} INTO project_roles (project_id, principal_id, role, source, from_rev)"
    " VALUES ('pr_1', 'ada', ?, 'standard', ?)"
)
EVENT = "INSERT {} INTO restriction_events VALUES (?, 'u-r', ?, 'op1', 'ada', 't')"
REV_UPSERT = " ON CONFLICT (project_id, revision) DO UPDATE SET note = 'x'"
LIVE_UPSERT = (
    " ON CONFLICT (project_id, principal_id, role, source) WHERE to_rev IS NULL"
    " DO UPDATE SET to_rev = excluded.from_rev"
)
EVENT_UPSERT = " ON CONFLICT (seq) DO UPDATE SET event = 'cleared'"
NEW_REV_3 = (REV.format(""), (3, "op3", "save"))

Statement = tuple[str, tuple[Any, ...]]
# (what is refused, the triggers dropped so that the key's OWN trigger alone can refuse it, the
# statements before it, the statement, the error). The base (in the test): the seed's row; revisions
# 1 (`seed`) and 2 (`save`) of `alpha`; ada's live `planner` row born in 2; u-r's `set` event, seq 1.
CASES: list[tuple[str, tuple[str, ...], list[Statement], Statement, str]] = [
    ("the seed twice", (), [], (SEED.format(""), ()), "access_seeded_already"),
    ("the seed REPLACEd", (), [], (SEED.format("OR REPLACE"), ()), "access_seeded_already"),
    (
        "the seed changed",
        (),
        [],
        ("UPDATE project_access_seed SET seeded_by = 'x'", ()),
        "access_seed_fixed",
    ),
    ("the seed removed", (), [], ("DELETE FROM project_access_seed", ()), "access_seed_fixed"),
    (
        "a revision before the seed",
        ("trg_project_access_seed_del",),
        [("DELETE FROM project_access_seed", ())],
        NEW_REV_3,
        "access_not_seeded",
    ),
    (
        "a seed revision in another operation",
        (),
        [],
        (REV.format(""), (3, "op3", "seed")),
        "access_not_seeded",
    ),
    (
        "another kind in the seed's operation",
        (),
        [],
        (REV.format(""), (3, "seed1", "save")),
        "access_not_seeded",
    ),
    (
        "a revision out of order",
        (),
        [],
        (REV.format(""), (4, "op4", "save")),
        "access_revision_not_next",
    ),
    (
        "a revision REPLACEd (its key)",
        ("trg_project_access_revisions_next",),
        [],
        (REV.format("OR REPLACE"), (2, "op2", "save")),
        "access_revision_exists",
    ),
    (
        "a revision upserted (its key)",
        ("trg_project_access_revisions_next",),
        [],
        (REV.format("") + REV_UPSERT, (2, "op2", "save")),
        "access_revision_exists",
    ),
    (
        "a revision changed",
        (),
        [],
        ("UPDATE project_access_revisions SET note = 'x'", ()),
        "access_revision_fixed",
    ),
    (
        "a revision removed",
        (),
        [],
        ("DELETE FROM project_access_revisions", ()),
        "access_revision_fixed",
    ),
    (
        "a role REPLACEd (its primary key)",
        ("trg_project_roles_ins_live",),
        [],
        (ROLE.format("OR REPLACE"), ("planner", 2)),
        "access_role_exists",
    ),
    (
        "a role REPLACEd under the live key, another from_rev",
        (),
        [NEW_REV_3],
        (ROLE.format("OR REPLACE"), ("planner", 3)),
        "access_role_live",
    ),
    (
        "a role upserted under the live key, another from_rev",
        (),
        [NEW_REV_3],
        (ROLE.format("") + LIVE_UPSERT, ("planner", 3)),
        "access_role_live",
    ),
    (
        "a role born in an old revision",
        (),
        [],
        (ROLE.format(""), ("viewer", 1)),
        "access_role_not_newest",
    ),
    (
        "an ended role revived",
        (),
        [NEW_REV_3, ("UPDATE project_roles SET to_rev = 3", ())],
        ("UPDATE project_roles SET to_rev = NULL", ()),
        "access_role_fixed",
    ),
    ("a role removed", (), [], ("DELETE FROM project_roles", ()), "access_role_fixed"),
    (
        "an event REPLACEd (its key)",
        ("trg_restriction_events_next",),
        [],
        (EVENT.format("OR REPLACE"), (1, "cleared")),
        "restriction_event_exists",
    ),
    (
        "an event upserted (its key)",
        ("trg_restriction_events_next",),
        [],
        (EVENT.format("") + EVENT_UPSERT, (1, "cleared")),
        "restriction_event_exists",
    ),
    (
        "an event out of order",
        (),
        [],
        (EVENT.format(""), (3, "cleared")),
        "restriction_event_not_next",
    ),
    (
        "an event that changes nothing",
        (),
        [],
        (EVENT.format(""), (2, "set")),
        "restriction_unchanged",
    ),
    (
        "an event changed",
        (),
        [],
        ("UPDATE restriction_events SET event = 'cleared'", ()),
        "restriction_event_fixed",
    ),
    (
        "an event removed",
        (),
        [],
        ("DELETE FROM restriction_events", ()),
        "restriction_event_fixed",
    ),
]
TABLES = ("project_access_seed", "project_access_revisions", "project_roles", "restriction_events")


def _error(conn: sqlite3.Connection, sql: str, args: tuple[Any, ...]) -> str:
    try:
        conn.execute(sql, args)
    except sqlite3.DatabaseError as exc:
        return str(exc)
    return "written"


def test_every_key_refuses_a_rewrite_and_the_state_is_the_seed_fact(project_db: Any) -> None:
    """Each key's own trigger refuses on its own (a trigger that would refuse the same statement
    first is dropped for that case, inside a savepoint); the state follows the seed's row."""
    assert project_access.access_state(project_db) == "unseeded"
    assert not project_access.writes_access_rows(project_db)
    with pytest.raises(ApiError) as refused:
        project_access.require_seeded(project_db)
    assert (refused.value.code, refused.value.status) == ("conflict", 409)
    with project_db.write() as conn:
        for person in ("u-r", "u-s"):  # members: only a member person is marked (migration 117)
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', ?, 't')",
                (person, person),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'member', 't')",
                (person,),
            )
        assert _error(conn, REV.format(""), (1, "seed1", "seed")) == "access_not_seeded"
        # a person's first event is never `cleared`
        assert _error(conn, EVENT.format(""), (1, "cleared")) == "restriction_unchanged"
        for table in TABLES:  # no hidden rowid to reuse or alias
            assert _error(conn, f"SELECT rowid FROM {table}", ()) == "no such column: rowid"
        reader = Tx(conn)  # the domain reads inside a writer's transaction too
        # the seed's row ALONE is the fact: seeded before any revision (an installation without a project)
        assert _error(conn, SEED.format(""), ()) == "written"
        assert project_access.access_state(reader) == "seeded"
        assert project_access.require_seeded(reader) == "seeded"
        assert project_access.writes_access_rows(reader) is True
        for sql, args in (
            (REV.format(""), (1, "seed1", "seed")),
            (REV.format(""), (2, "op2", "save")),
            (ROLE.format(""), ("planner", 2)),
            (EVENT.format(""), (1, "set")),
        ):
            assert _error(conn, sql, args) == "written", sql
        got = {}
        for name, dropped, before, (sql, args), _ in CASES:
            conn.execute("SAVEPOINT k")
            for trigger in dropped:
                conn.execute(f"DROP TRIGGER {trigger}")
            for setup, setup_args in before:
                assert _error(conn, setup, setup_args) == "written", (name, setup)
            got[name] = _error(conn, sql, args)
            conn.execute("ROLLBACK TO k")
            conn.execute("RELEASE k")
        assert got == {name: error for name, *_, error in CASES}
        states = {}
        for value in ("1", "true"):  # only exactly JSON `true` switches enforcement on
            conn.execute(
                "INSERT OR REPLACE INTO global_features (key, value, updated_at, updated_by)"
                " VALUES ('roles_enforced', ?, 't', 'ada')",
                (value,),
            )
            try:
                states[value] = project_access.access_state(reader)
            except project_access.SwitchUnreadableError:
                states[value] = None
        assert states == {"1": None, "true": "active"}
        assert project_access.require_seeded(reader) == "active"
        assert project_access.writes_access_rows(reader)
        assert project_access.is_restricted(reader, "u-r")
        assert not project_access.is_restricted(reader, "ada")
        assert project_access.restricted_ids(reader) == ["u-r"]
        assert _error(conn, EVENT.format(""), (2, "cleared")) == "written"
        assert not project_access.is_restricted(reader, "u-r")
        # the alternation is per person: a second person's first `cleared` is refused, a `set` written
        other = EVENT.replace("'u-r'", "'u-s'").format("")
        assert _error(conn, other, (3, "cleared")) == "restriction_unchanged"
        assert _error(conn, other, (3, "set")) == "written"
        assert (
            project_access.is_restricted(reader, "u-s"),
            project_access.is_restricted(reader, "u-r"),
        ) == (True, False)
        assert project_access.restricted_ids(reader) == ["u-s"]
        assert project_access.last_restriction_seq(reader) == 3


def _client(project_db: Any, who: dict[str, Principal]) -> TestClient:
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(router.router)
    state = SimpleNamespace(db=project_db, settings=SimpleNamespace(owner_user_id="ada"))
    app.dependency_overrides[current_principal] = lambda: who["now"]
    app.dependency_overrides[get_state] = lambda: state
    return TestClient(app)


def test_only_a_human_admin_session_reads_the_access(project_db: Any) -> None:
    who: dict[str, Principal] = {}
    client = _client(project_db, who)
    admin: Final = "admin"
    agent: Final = "agent"
    callers = {
        "session": Principal(id="ada", kind="user", display_name="A", via="session", role=admin),
        "admin by key": Principal(id="ada", kind="user", display_name="A", via="key", role=admin),
        "member": Principal(id="m", kind="user", display_name="M", via="session", role="member"),
        "agent": Principal(id="leader", kind=agent, display_name="L", via="key", agent_role="lead"),
        "admin-scope key": Principal(
            id="leader", kind=agent, display_name="L", via="key", agent_role="lead", key_scope=admin
        ),
    }
    paths = ("/api/access/state", "/api/projects/alpha/access")
    answers = {}
    for name, principal in callers.items():
        who["now"] = principal
        answers[name] = tuple(client.get(path).status_code for path in paths)
    refused = (403, 403)
    assert answers == {
        "session": (200, 200),
        "admin by key": refused,
        "member": refused,
        "agent": refused,
        "admin-scope key": refused,
    }
    who["now"] = callers["session"]
    assert client.get(paths[1]).json() == {"state": "unseeded", "revisions": [], "roles": []}
    assert client.get(paths[0]).json() == {
        "state": "unseeded",
        "position": "off",
        "restricted": [],
        "lastRestrictionSeq": 0,
    }


def test_the_database_holds_a_restricted_person_in_place(project_db: Any) -> None:
    """Migration 117, below the API: only a member is marked, a restricted person is never made an
    admin, and gets no project role but `intake`."""
    who = "INSERT INTO restriction_events VALUES (?, ?, 'set', 'op1', 'ada', 't')"
    role = (
        "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
        " VALUES ('pr_1', 'm-1', ?, 'conversion', 1)"
    )
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('m-1', 'user', 'm', 't')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('m-1', 'member', 't')"
        )
        for sql, args in ((SEED.format(""), ()), (REV.format(""), (1, "seed1", "seed"))):
            assert _error(conn, sql, args) == "written", sql
        got = {
            "an admin marked": _error(conn, who, (1, "ada")),
            "an agent marked": _error(conn, who, (1, "leader")),
            "an unknown id marked": _error(conn, who, (1, "nobody")),
            "a member marked": _error(conn, who, (1, "m-1")),
            "promoted": _error(
                conn, "UPDATE users SET role = 'admin' WHERE principal_id = 'm-1'", ()
            ),
            "an ordinary role": _error(conn, role, ("contributor",)),
            "the intake role": _error(conn, role, ("intake",)),
        }
    assert got == {
        "an admin marked": "restriction_not_a_member",
        "an agent marked": "restriction_not_a_member",
        "an unknown id marked": "restriction_not_a_member",
        "a member marked": "written",
        "promoted": "convert_first",
        "an ordinary role": "restricted_intake_only",
        "the intake role": "written",
    }


@pytest.mark.parametrize(
    ("path", "last_read"),
    [
        ("/api/access/state", "last_restriction_seq"),
        ("/api/projects/alpha/access", "live_roles"),
        ("/api/users/u-r/restriction/preview", "restriction_seq"),
        ("/api/users/u-r/conversion/preview", "restriction_seq"),
    ],
)
def test_one_access_response_never_mixes_two_commits(
    project_db: Any, monkeypatch: pytest.MonkeyPatch, path: str, last_read: str
) -> None:
    """Let another admin change access just before the last read if the lock is free."""
    restricted = "/conversion/" in path
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('u-r', 'user', 'R', 't')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('u-r', 'member', 't')"
        )
        conn.execute(SEED.format(""))
        conn.execute(REV.format(""), (1, "seed1", "seed"))
        if restricted:
            conn.execute(EVENT.format(""), (1, "set"))
        else:
            conn.execute(
                "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
                " VALUES ('pr_1', 'u-r', 'planner', 'standard', 1)"
            )

    admin = Principal(id="ada", kind="user", display_name="A", via="session", role="admin")
    client = _client(project_db, {"now": admin})

    def read() -> Any:
        return client.post(path, json={}) if path.endswith("/preview") else client.get(path)

    before = read()
    assert before.status_code == 200
    changed = False

    def change_if_free() -> None:
        nonlocal changed
        if changed or project_db.lock_held():
            return
        with project_db.write() as conn:
            if restricted:
                conn.execute(EVENT.format(""), (2, "cleared"))
            else:
                conn.execute(EVENT.format(""), (1, "set"))
                conn.execute(REV.format(""), (2, "op1", "marking"))
                conn.execute("UPDATE project_roles SET to_rev = 2 WHERE principal_id = 'u-r'")
        changed = True

    original = getattr(project_access, last_read)

    def interleave(*args: Any) -> Any:
        change_if_free()
        return original(*args)

    monkeypatch.setattr(project_access, last_read, interleave)
    during = read()
    change_if_free()  # a blocked writer commits as soon as the response has its data
    after = read()
    assert during.json() == before.json()
    if path.endswith("/preview"):
        assert after.status_code == 409  # the operation no longer applies
    elif path.endswith("/state"):
        assert after.json() == {
            "state": "seeded",
            "position": "off",
            "restricted": ["u-r"],
            "lastRestrictionSeq": 1,
        }
    else:
        assert after.json()["revisions"][-1]["revision"] == 2 and after.json()["roles"] == []
