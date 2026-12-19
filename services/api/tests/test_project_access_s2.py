"""CL-853 S2: the stored project access cannot be rewritten, and only a human admin's session reads it.
In memory: the migrated snapshot database and the real router with a swapped caller."""

import sqlite3
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.api.routers import project_access as router
from crewhub_loops.api.state import get_state
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import project_access

REV = (
    "INSERT {} INTO project_access_revisions (project_id, revision, operation_id, plan_kind,"
    " saved_by, saved_at) VALUES ('pr_1', ?, 'op1', 'seed', 'ada', 't')"
)
ROLE = (
    "INSERT {} INTO project_roles (project_id, principal_id, role, source, from_rev, to_rev)"
    " VALUES ('pr_1', 'ada', 'planner', 'standard', ?, ?)"
)
EVENT = "INSERT {} INTO restriction_events VALUES (?, 'u_r', ?, 'op1', 'ada', 't')"


def refused(conn: sqlite3.Connection, sql: str, args: tuple[Any, ...] = ()) -> str:
    try:
        conn.execute(sql, args)
    except sqlite3.DatabaseError as exc:
        return str(exc)
    return "written"


def test_the_access_rows_are_append_only_by_every_key(project_db: Any) -> None:
    """A REPLACE under any key would delete the row it collides with: every key refuses it."""
    with project_db.write() as conn:
        assert project_access.access_state(project_db) == "unseeded"
        assert refused(conn, REV.format(""), (2,)) == "access_revision_not_next"
        assert refused(conn, REV.format(""), (1,)) == "written"
        assert refused(conn, REV.format("OR REPLACE"), (1,)) != "written"  # the primary key
        assert refused(conn, ROLE.format(""), (1, None)) == "written"
        assert refused(conn, ROLE.format("OR REPLACE"), (1, None)) != "written"  # both keys
        assert refused(conn, REV.format(""), (2,)) == "written"
        assert refused(conn, ROLE.format(""), (2, None)) == "access_role_live"  # the live key
        assert refused(conn, "UPDATE project_roles SET to_rev = 2") == "written"  # ended once
        assert refused(conn, "UPDATE project_roles SET to_rev = NULL") == "access_role_fixed"
        assert refused(conn, "DELETE FROM project_access_revisions") == "access_revision_fixed"
        assert refused(conn, EVENT.format(""), (1, "cleared")) == "restriction_unchanged"
        assert refused(conn, EVENT.format(""), (1, "set")) == "written"
        assert refused(conn, EVENT.format("OR REPLACE"), (1, "cleared")) != "written"  # the key
        assert refused(conn, "DELETE FROM restriction_events") == "restriction_event_fixed"
    assert project_access.access_state(project_db) == "seeded"
    assert project_access.restricted_ids(project_db) == ["u_r"]
    assert project_access.last_restriction_seq(project_db) == 1


def test_only_a_human_admin_session_reads_the_access(project_db: Any) -> None:
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(router.router)
    who: dict[str, Principal] = {}
    app.dependency_overrides[current_principal] = lambda: who["now"]
    app.dependency_overrides[get_state] = lambda: SimpleNamespace(db=project_db)
    client = TestClient(app)
    callers = {
        "session": Principal(id="ada", kind="user", display_name="A", via="session", role="admin"),
        "admin by key": Principal(id="ada", kind="user", display_name="A", via="key", role="admin"),
        "member": Principal(id="m", kind="user", display_name="M", via="session", role="member"),
        "agent": Principal(
            id="leader", kind="agent", display_name="L", via="key", agent_role="lead"
        ),
    }
    answers = {}
    for name, principal in callers.items():
        who["now"] = principal
        answers[name] = client.get("/api/projects/alpha/access").status_code
    assert answers == {"session": 200, "admin by key": 403, "member": 403, "agent": 403}
    who["now"] = callers["session"]
    assert client.get("/api/projects/alpha/access").json() == {
        "state": "unseeded",
        "revisions": [],
        "roles": [],
    }
    assert client.get("/api/access/state").json() == {
        "state": "unseeded",
        "restricted": [],
        "lastRestrictionSeq": 0,
    }
