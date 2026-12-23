"""CL-853: the lead's triage role follows Intake, the lead and the agent, and nobody gives it."""

from pathlib import Path
from typing import Any

import pytest

import test_plugin_intake_host as host
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_admin,
    first_version,
    plugin_receipts,
    project_access_seed,
    projects,
    role_changes,
    tutorial,
)
from crewhub_loops.domain.held_roles import held_roles
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.plugin_permissions import AccessRequest
from test_intake_service import ADMIN

app = host.app
ROLE = "lead_triage"


@pytest.fixture
def on(app: AppState) -> AppState:
    """Intake switched on by its own road, and a second agent that can lead."""
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('mate','agent','x','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('mate','s','lead')"
        )
    assert _holders(app.db) == set()
    host.mount(app)
    return app


def _holders(db: Database) -> set[str]:
    """Who has the stored role, and it counts for exactly them."""
    rows = db.query(
        "SELECT principal_id FROM project_roles WHERE role=? AND to_rev IS NULL", (ROLE,)
    )
    stored = {str(r["principal_id"]) for r in rows}
    with db.reading() as window:
        counts = {
            who
            for who in ("leader", "mate")
            if ROLE in {role.id for role in held_roles(window, who, "pr_1")}
        }
    assert counts == stored
    return stored


def _missing(app: AppState) -> Any:
    with app.db.reading() as window:
        page = role_changes.overview(window, "alpha", actor=ADMIN, owner_user_id=ADMIN.id)
    return page["leadTriageMissing"]


def _lead(app: AppState, who: str) -> None:
    projects.update_project(app.db, None, "alpha", actor_id=ADMIN.id, lead_id=who)


def _agent(app: AppState, *, disabled: bool) -> None:
    row = app.db.query_one("SELECT revision FROM agents WHERE principal_id='leader'")
    assert row is not None
    agent_admin.patch_agent(
        app.db, None, actor_id=ADMIN.id, owner_user_id=ADMIN.id, name="leader",
        revision=int(row["revision"]), changes={"disabled": disabled}, authorization=ADMIN,
    )  # fmt: skip


def _intake(app: AppState, enabled: bool, revision: int) -> None:
    host._switch(app, "plugins", enabled, revision, ADMIN, plugin="intake")


def test_the_role_is_there_exactly_while_intake_is_on_for_the_lead_of_now(on: AppState) -> None:
    assert _holders(on.db) == {"leader"}
    _lead(on, "mate")
    assert _holders(on.db) == {"mate"}
    _lead(on, "leader")
    _agent(on, disabled=True)
    assert _holders(on.db) == set()
    _agent(on, disabled=False)
    assert _holders(on.db) == {"leader"}
    AgentKeys(on.db).update_agent("leader", disabled=True, herdr_session=None)  # the host's road
    assert _holders(on.db) == set()
    AgentKeys(on.db).update_agent("leader", disabled=False, herdr_session=None)
    _intake(on, False, 1)
    assert _holders(on.db) == set()
    _lead(on, "mate")
    assert _holders(on.db) == set()  # Intake is off: nothing to give
    _intake(on, True, 2)
    assert _holders(on.db) == {"mate"}
    told = on.db.query(
        "SELECT json_extract(payload,'$.agentId') AS who, json_extract(payload,'$.change') AS what"
        " FROM events WHERE type='project-access.lead_triage' ORDER BY seq"
    )
    assert [tuple(r) for r in told[:3]] == [
        ("leader", "granted"), ("mate", "granted"), ("leader", "granted")
    ]  # fmt: skip


def test_an_archived_project_has_no_triage_lead_until_it_is_restored(on: AppState) -> None:
    def revision() -> int:
        row = on.db.query_one("SELECT revision FROM projects WHERE id='pr_1'")
        assert row is not None
        return int(row["revision"])

    more: dict[str, Any] = {"actor_id": ADMIN.id, "authorization": ADMIN}
    projects.archive_project(on.db, None, "alpha", revision=revision(), **more)
    assert _holders(on.db) == set()
    projects.restore_project(on.db, None, "alpha", revision=revision(), **more)
    assert _holders(on.db) == {"leader"}


def test_a_removed_tutorial_has_no_triage_lead(
    on: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = tutorial.SampleTicket(title="Example", seedId="demo")
    monkeypatch.setattr(tutorial, "load_sample", lambda path: [sample])
    monkeypatch.setattr(tutorial, "_lead_id", lambda tx: "leader")
    tutorial.start(on.db, None, actor_id=ADMIN.id, config_dir=Path("unused"))
    row = on.db.query_one("SELECT id FROM projects WHERE slug='tutorial'")
    assert row is not None
    reviewed = on.services["plugins"].get("intake").current_review()
    asked = AccessRequest.declared(str(row["id"]), reviewed)
    for revision, decision in enumerate(("approve", "opt_in")):
        plugin_receipts.record(
            on,
            ADMIN,
            asked,
            decision=decision,
            expected_revision=revision,
        )
    host._switch(on, "plugins", True, 0, ADMIN, slug="tutorial", plugin="intake")

    def holders() -> list[str]:
        rows = on.db.query(
            "SELECT r.principal_id FROM project_roles r JOIN projects p ON p.id = r.project_id"
            " WHERE p.slug='tutorial' AND r.role=? AND r.to_rev IS NULL",
            (ROLE,),
        )
        return [str(row["principal_id"]) for row in rows]

    assert holders() == ["leader"]
    tutorial.remove(on.db, None, actor_id=ADMIN.id)
    assert holders() == []
    assert _holders(on.db) == {"leader"}  # the other project keeps its own
    told = on.db.query(
        "SELECT json_extract(payload,'$.change') || ' ' || json_extract(payload,'$.trigger') AS t"
        " FROM events WHERE type='project-access.lead_triage' ORDER BY seq"
    )
    assert [row["t"] for row in told][-2:] == ["granted intake", "ended archive"]


@pytest.mark.parametrize("fault", ["INSERT", "UPDATE"])
def test_a_fault_never_stops_the_change_and_is_logged(
    on: AppState, caplog: pytest.LogCaptureFixture, fault: str
) -> None:
    """Giving works by an INSERT, ending by an UPDATE."""
    row = "NEW" if fault == "INSERT" else "OLD"
    with on.db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER broken BEFORE {fault} ON project_roles WHEN {row}.role='{ROLE}'"
            " BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )
    if fault == "INSERT":
        _lead(on, "mate")
        lead = on.db.query_one("SELECT lead_id FROM projects")
        assert lead is not None and lead["lead_id"] == "mate"
        assert _holders(on.db) == set()
        assert "Switch Intake off and on again" in str(_missing(on))  # the owner sees it
        with on.db.write() as conn:
            conn.execute("DROP TRIGGER broken")
        _intake(on, False, 1)
        assert _missing(on) is None  # Intake is off: nothing is missing
        _intake(on, True, 2)
        assert _holders(on.db) == {"mate"}  # what the sentence says, works
    else:
        _agent(on, disabled=True)
        with on.db.reading() as window:  # the row is left, and it gives nothing
            assert held_roles(window, "leader", "pr_1") == ()
    assert "triage role" in caplog.text and _missing(on) is None


def test_a_switch_that_our_own_intake_did_not_set_gives_nothing(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute("INSERT INTO project_plugins VALUES ('pr_1','intake',1,1,'t','ada')")
    AgentKeys(app.db).update_agent("leader", disabled=False, herdr_session=None)
    assert _holders(app.db) == set()


def _not_filled_yet(app: AppState) -> None:
    """Intake is on, and the roles were never filled in. Today Intake goes on only with the roles in
    force, so the roles are taken away again."""
    host.mount(app)
    with app.db.write() as conn:
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            if row["name"].startswith("trg_project_"):
                conn.execute(f"DROP TRIGGER {row['name']}")
        for table in ("project_roles", "project_access_revisions", "project_access_seed"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM global_features WHERE key='roles_enforced'")


def _fill(app: AppState) -> str:
    page = preview_page(app, ADMIN, PermissionPreviewRequest())
    return project_access_seed.seed(app, ADMIN, expected_version=page.version)


def test_the_first_filling_refuses_while_a_project_has_intake_on(app: AppState) -> None:
    """The filling writes no triage role, so the lead would be without it while Intake is on."""
    _not_filled_yet(app)
    with pytest.raises(ApiError, match="Switch Intake off first in: alpha") as refused:
        _fill(app)
    assert (refused.value.detail or {})["projects"] == ["alpha"]
    assert not app.db.query("SELECT 1 FROM project_access_seed")
    _intake(app, False, 1)
    assert _fill(app)


def test_an_archived_project_with_intake_on_does_not_stop_the_first_filling(app: AppState) -> None:
    _not_filled_yet(app)
    with app.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at='t', archived_by='ada' WHERE id='pr_1'")
    assert _fill(app)
    triage = "SELECT principal_id FROM project_roles WHERE role='lead_triage' AND to_rev IS NULL"
    assert not app.db.query(triage)
    row = app.db.query_one("SELECT revision FROM projects WHERE id='pr_1'")
    assert row is not None
    projects.restore_project(
        app.db, None, "alpha", revision=int(row["revision"]), actor_id=ADMIN.id, authorization=ADMIN
    )
    assert [r["principal_id"] for r in app.db.query(triage)] == ["leader"]


def test_a_project_that_gets_its_first_version_with_intake_on_has_its_triage_lead(
    app: AppState,
) -> None:
    host.mount(app)
    with app.db.write() as conn:  # as an older version leaves a project: nothing at all
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            if row["name"].startswith("trg_project_"):
                conn.execute(f"DROP TRIGGER {row['name']}")
        conn.execute("DELETE FROM project_roles")
        conn.execute("DELETE FROM project_access_revisions")
        conn.execute(
            "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
            " VALUES ('here',?,'t','t','2999-01-01T00:00:00Z')",
            (ADMIN.id,),
        )
    with app.db.reading() as reader:
        shown = first_version.preview(reader, "alpha", caller=ADMIN, owner_user_id=ADMIN.id)
    first_version.apply(
        app, "alpha", caller=ADMIN, session="here", reason="x", expected_hash=shown.body["hash"]
    )
    assert _holders(app.db) == {"leader"}
