"""CL-853: the comparison names everything that stands in the way of the first filling, the filling
refuses on the same list, and looking writes nothing. In memory."""

import json
import sqlite3
from typing import Any
from unittest.mock import Mock

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import (
    PermissionPreviewRequest,
    PermissionPreviewResponse,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import filling_obstacles, lead_triage, project_access_seed, write_journal
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.settings import Settings
from first_filling import REASON, SESSION, Copy, seed, sign_in

OWNER = Principal("ada", "user", "", "session", role="admin")
FREEZE = "INSERT INTO meta(key,value,updated_at) VALUES ('identity_freeze',?,'t')"
SWITCH = "INSERT INTO global_features(key,value,updated_at,updated_by) VALUES ('roles_enforced',?,'t','ada')"


@pytest.fixture
def app(project_db: Database) -> AppState:
    return AppState(Settings.model_construct(owner_user_id=OWNER.id), project_db, Bus())


def _run(app: AppState, *statements: tuple[str, tuple[Any, ...]]) -> None:
    with app.db.write() as conn:
        for sql, values in statements:
            conn.execute(sql, values)


def _look(app: AppState) -> PermissionPreviewResponse:
    return preview_page(app, OWNER, PermissionPreviewRequest())


def _kinds(app: AppState) -> list[tuple[str, bool]]:
    return [(o.kind, o.unreadable) for o in _look(app).filling_obstacles]


def _refused(app: AppState) -> str:
    with pytest.raises(ApiError) as refused:
        seed(app, OWNER, expected_version=_look(app).version)
    assert not app.db.query("SELECT 1 FROM project_access_seed")
    return str(refused.value)


def _outsider(app: AppState) -> None:
    """An agent that is no member, and a second project, archived."""
    _run(
        app,
        ("INSERT INTO principals (id,kind,display_name,created_at) VALUES ('out','agent','x','t')", ()),
        ("INSERT INTO agents (principal_id,herdr_session,role,disabled) VALUES ('out','s','lead',1)", ()),
        (
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at,archived_at,archived_by)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t','t','ada')",
            (),
        ),
    )  # fmt: skip


def test_everything_in_the_way_is_named_at_once_and_each_one_stops_the_filling(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    _outsider(app)
    _run(app, (FREEZE, (json.dumps({"ids": ["ada"]}),)), (SWITCH, ("true",)))
    monkeypatch.setattr(lead_triage, "intake_is_on", lambda _, project: project == "pr_1")
    found = _look(app).filling_obstacles
    assert [(o.kind, o.unreadable, o.projects) for o in found] == [
        ("frozen", False, []),
        ("switch", False, []),
        ("intake", False, ["alpha"]),
        ("rights", False, ["alpha", "beta"]),
    ]
    assert (found[3].changed, found[3].disabled, found[3].archived) == (2, 2, 1)
    # one after the other away: the next one still stops it, and the list says the same
    assert "identity_frozen" in _refused(app)
    _run(app, ("DELETE FROM meta WHERE key='identity_freeze'", ()))
    assert "must be off" in _refused(app)
    _run(app, ("UPDATE global_features SET value='false' WHERE key='roles_enforced'", ()))
    assert "Switch Intake off first in: alpha" in _refused(app)
    monkeypatch.setattr(lead_triage, "intake_is_on", lambda *_: False)
    assert _kinds(app) == [("rights", False)] and "would change" in _refused(app)
    _run(
        app,
        *(
            ("INSERT INTO agent_projects VALUES ('out',?,'ada','t')", (p,))
            for p in ("pr_1", "pr_2")
        ),
    )
    assert _kinds(app) == []
    assert seed(app, OWNER, expected_version=_look(app).version)
    assert _kinds(app) == [("filled", False)]


def test_what_cannot_be_read_is_said_and_hides_nothing_else(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: Any, project: str) -> bool:
        raise ValueError(project)

    _outsider(app)
    _run(app, (FREEZE, ("{half",)), (SWITCH, ('"maybe"',)))
    monkeypatch.setattr(lead_triage, "intake_is_on", broken)
    assert _kinds(app) == [("frozen", True), ("switch", True), ("intake", True), ("rights", False)]
    assert "cannot be read" in _refused(app)
    _run(app, ("DELETE FROM meta WHERE key='identity_freeze'", ()))
    assert "cannot be read whether role enforcement is off" in _refused(app)
    _run(app, ("DELETE FROM global_features WHERE key='roles_enforced'", ()))
    assert "cannot be read whether Intake is on in: alpha" in _refused(app)


@pytest.mark.parametrize("stored", ["1", "0", "null", '"on"', '"off"', "{}"])
def test_a_switch_with_another_value_is_unreadable_and_never_off(
    app: AppState, stored: str
) -> None:
    _run(app, (SWITCH, (stored,)))
    assert _kinds(app) == [("switch", True)] and "cannot be read" in _refused(app)


def test_an_unexpected_role_is_named_too(app: AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(filling_obstacles, "_ORDINARY", frozenset())
    (found,) = _look(app).filling_obstacles
    assert (found.kind, found.projects) == ("mapping", ["alpha"])
    assert "Unexpected role" in _refused(app)


def test_a_switch_that_the_database_does_not_give_is_unreadable() -> None:
    reader = Mock()
    reader.query_one.side_effect = sqlite3.OperationalError("disk I/O error")
    found = filling_obstacles._switch(reader)
    assert found == filling_obstacles.Obstacle("switch", unreadable=True)


# Every table that the comparison or the filling touches, also through a trigger. `test_the_list_is_whole` asks the database itself.
TABLES = (
    "agent_actions agent_projects agent_rights agents audit_entries bundled_removals delegations"
    " events external_agent_limits global_features meta milestones principals project_access_revisions"
    " project_access_seed project_feature_state project_own_role_actions project_own_roles project_plugins"
    " project_roles project_status_rules projects restriction_events sessions tickets users"
).split()
# SQLite names these while it compiles a line of `events`: that table has a trigger, and then it also prepares to look at the tables that point
# at an event. It never reads them in the filling.
ONLY_NAMED = ("deliveries", "milestone_handoff_tickets")


def _strange_intake(app: AppState) -> None:
    """On, and not by our own Intake: that stands in the way of nothing, and to know it every table
    about Intake is asked."""
    _run(app, ("INSERT INTO project_plugins VALUES ('pr_1','intake',1,1,'t','ada')", ()))


@pytest.mark.parametrize("table", TABLES)
def test_a_table_that_is_gone_is_never_nothing_in_the_way(app: AppState, table: str) -> None:
    _strange_intake(app)
    sign_in(app, OWNER.id)
    version = _look(app).version
    assert _kinds(app) == []
    write_journal.sandbox(app.db)  # its own check at the end needs every table
    with app.db.exclusive("a test: a table is gone") as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(f"DROP TABLE {table}")
        before = conn.total_changes
    try:
        found = _look(app).filling_obstacles
    except ApiError as refused:  # the comparison cannot be made at all
        assert (refused.status, refused.code) == (409, "conflict")
    else:
        assert [o.kind for o in found if o.unreadable]
    with pytest.raises(ApiError) as stopped:
        project_access_seed.seed(
            app, OWNER, session=SESSION, reason=REASON, expected_version=version, copy=Copy()
        )
    assert stopped.value.status == 409
    with app.db.exclusive("a test: nothing is written") as conn:
        assert conn.total_changes == before and not conn.in_transaction


@pytest.mark.parametrize("table", ONLY_NAMED)
def test_a_table_that_is_only_named_stands_in_the_way_of_nothing(app: AppState, table: str) -> None:
    write_journal.sandbox(app.db)
    with app.db.exclusive("a test: a table is gone") as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(f"DROP TABLE {table}")
    assert _kinds(app) == [] and seed(app, OWNER, expected_version=_look(app).version)


def test_the_list_is_whole(app: AppState) -> None:
    """A table that the filling starts to need is missed here, and then gets its own case above."""
    _strange_intake(app)
    sign_in(app, OWNER.id)
    used: set[str] = set()

    def note(_: int, table: str | None, *__: Any) -> int:
        used.add(table or "")
        return sqlite3.SQLITE_OK

    with app.db.exclusive("a test: which tables are used") as conn:
        stored = {
            str(row[0])
            for row in conn.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")
        }
        conn.set_authorizer(note)
    seed(app, OWNER, expected_version=_look(app).version)
    with app.db.exclusive("a test: done") as conn:
        conn.set_authorizer(None)
    assert used & stored == {*TABLES, *ONLY_NAMED}


@pytest.mark.parametrize("half_read", [False, True])
def test_looking_writes_nothing(app: AppState, half_read: bool) -> None:
    _outsider(app)
    _run(app, (SWITCH, ('"maybe"' if half_read else "true",)))

    def state() -> tuple[int, bool, list[str]]:
        with app.db.exclusive("a test: everything that is stored") as conn:
            return conn.total_changes, conn.in_transaction, list(conn.iterdump())

    before = state()
    assert _look(app).filling_obstacles
    assert state() == before and app.bus.version == 0


def test_a_project_that_no_agent_leads_is_named_with_what_to_do(app: AppState) -> None:
    version = _look(app).version
    _run(app, ("UPDATE projects SET lead_id='ada' WHERE id='pr_1'", ()))
    for ask in (lambda: _look(app), lambda: seed(app, OWNER, expected_version=version)):
        with pytest.raises(ApiError) as refused:
            ask()
        assert "because no agent leads: alpha. Choose an agent as the lead" in refused.value.message
        assert refused.value.detail == {"reason": "lead_is_no_agent", "projects": ["alpha"]}
    assert not app.db.query("SELECT 1 FROM project_access_seed")
    _run(app, ("UPDATE projects SET lead_id='leader' WHERE id='pr_1'", ()))
    assert _look(app).version == version  # the road that it names works
