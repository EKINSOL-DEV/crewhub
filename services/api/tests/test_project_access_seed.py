"""Initialize dormant role history only from the owner's unchanged, lossless mapping."""

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.events import ProjectAccessRevisedPayload
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import projects, restriction, setup_lead
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.project_access_seed import seed
from crewhub_loops.seed import config_loader, importer
from crewhub_loops.settings import Settings

OWNER = Principal("ada", "user", "", "session", role="admin")


@pytest.fixture
def app(project_db: Database) -> AppState:
    return AppState(Settings.model_construct(owner_user_id=OWNER.id), project_db, Bus())


def _unchanged(db: Database) -> None:
    assert access.access_state(db) == "unseeded"
    assert not db.query("SELECT 1 FROM project_access_revisions")
    assert not db.query("SELECT 1 FROM project_roles")
    assert not db.query("SELECT 1 FROM events")
    assert not db.query("SELECT 1 FROM audit_entries")


def _two_projects(db: Database) -> None:
    with db.write() as conn:
        conn.execute("UPDATE agents SET disabled=1 WHERE principal_id='leader'")
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at,archived_at,archived_by)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t','t','ada')"
        )
        conn.execute(
            "INSERT INTO agent_rights VALUES ('p','leader','pr_2','project_admin','ada','t',NULL,NULL)"
        )
        _members(conn)


def _members(conn: sqlite3.Connection) -> None:
    for person in ("pat", "requester"):
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?,'user',?,'t')",
            (person, person),
        )
        conn.execute(
            "INSERT INTO users (principal_id,role,updated_at) VALUES (?,'member','t')",
            (person,),
        )
    conn.execute("INSERT INTO restriction_events VALUES (1,'requester','set','mark','ada','t')")


def _initial_roles(lead: str) -> set[access.RoleRow]:
    return {
        access.RoleRow(holder, role, source, 1)
        for holder, source, roles in (
            ("pat", "standard", ("contributor", "planner", "reviewer")),
            (lead, "legacy", ("contributor", "planner", "lead_agent")),
        )
        for role in roles
    }


def test_seed_writes_each_projects_exact_mapping_and_shared_history_once(app: AppState) -> None:
    db = app.db
    _two_projects(db)
    page = preview_page(app, OWNER, PermissionPreviewRequest(limit=1))
    operation = seed(app, OWNER, expected_version=page.version)
    assert access.access_state(db) == "seeded"
    assert access.restricted_ids(db) == ["requester"]
    (agent,) = db.query("SELECT disabled FROM agents WHERE principal_id='leader'")
    assert agent["disabled"] == 1
    (marker,) = db.query("SELECT * FROM project_access_seed")
    assert (marker["operation_id"], marker["seeded_by"]) == (operation, OWNER.id)
    expected = _initial_roles("leader")
    for pid in ("pr_1", "pr_2"):
        assert access.revisions(db, pid) == [
            access.Revision(1, operation, "seed", OWNER.id, marker["seeded_at"], "")
        ]
        if pid == "pr_2":
            expected.add(access.RoleRow("leader", "project_admin", "legacy", 1))
        assert set(access.live_roles(db, pid)) == expected
        (event,) = db.query("SELECT * FROM events WHERE project_id=?", (pid,))
        assert (event["actor_id"], event["type"]) == (OWNER.id, "project-access.revised")
        assert json.loads(event["payload"]) == {
            "projectId": pid,
            "operationId": operation,
            "planKind": "seed",
            "revision": 1,
        }
    with pytest.raises(ApiError, match="already initialized"):
        seed(app, OWNER, expected_version=page.version)
    (entry,) = db.query("SELECT * FROM audit_entries")
    assert (entry["actor_id"], entry["target_id"]) == (OWNER.id, operation)
    assert (entry["action"], entry["outcome"]) == ("project-access.seed", "seeded")
    assert json.loads(entry["evidence"]) == {"projects": 2, "granted": 13}


def test_a_conditional_agent_loss_on_a_later_page_blocks_the_whole_seed(app: AppState) -> None:
    page = preview_page(app, OWNER, PermissionPreviewRequest(limit=1))
    assert not page.items[0].changes and page.next_offset == 1
    retained = preview_page(app, OWNER, PermissionPreviewRequest(retain_agent_work=True))
    reopen = next(r for r in retained.items[1].changes if r.id == "ticket.reopen")
    assert reopen.conditional and reopen.delta == "loss" and reopen.remaining_delta == "same"
    with pytest.raises(ApiError, match="would change") as blocked:
        seed(app, OWNER, expected_version=page.version)
    assert blocked.value.status == 409
    _unchanged(app.db)


def test_unchanged_denials_do_not_hide_a_different_mapping(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute("UPDATE agents SET disabled=1 WHERE principal_id='leader'")
    before = preview_page(app, OWNER, PermissionPreviewRequest())
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO agent_rights VALUES ('p','leader','pr_1','project_admin','ada','t',NULL,NULL)"
        )
    after = preview_page(app, OWNER, PermissionPreviewRequest())
    assert before.items == after.items
    assert before.version != after.version
    with pytest.raises(ApiError, match="stale"):
        seed(app, OWNER, expected_version=before.version)
    _unchanged(app.db)


def test_retention_or_an_obsolete_project_list_cannot_confirm_a_seed(app: AppState) -> None:
    old = preview_page(app, OWNER, PermissionPreviewRequest())
    _two_projects(app.db)
    other = preview_page(app, OWNER, PermissionPreviewRequest(retain_agent_work=True))
    for version in (old.version, other.version):
        with pytest.raises(ApiError, match="stale"):
            seed(app, OWNER, expected_version=version)
    _unchanged(app.db)


def test_only_the_enabled_owners_own_session_can_initialize(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('other','user','Other','t')"
        )
        conn.execute(
            "INSERT INTO users (principal_id,role,updated_at) VALUES ('other','admin','t')"
        )
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    for caller in (
        replace(OWNER, via="key"),
        replace(OWNER, bound_user="ada"),
        replace(OWNER, id="other"),
        replace(OWNER, restricted=True),
    ):
        with pytest.raises(ApiError) as denied:
            seed(app, caller, expected_version=version)
        assert denied.value.status == 403
    with app.db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='ada'")
    with pytest.raises(ApiError) as disabled:
        seed(app, OWNER, expected_version=version)
    assert disabled.value.status == 403
    _unchanged(app.db)


def test_a_preexisting_switch_must_never_make_initialization_an_activation(app: AppState) -> None:
    _two_projects(app.db)
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO global_features(key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced','true','t','ada')"
        )
    with pytest.raises(ApiError, match="enforcement must be off"):
        seed(app, OWNER, expected_version=version)
    _unchanged(app.db)


def test_empty_installation_keeps_the_freeze_and_writes_only_the_marker_and_audit(
    app: AppState,
) -> None:
    with app.db.write() as conn:
        conn.execute("DELETE FROM projects")
        conn.execute(
            "INSERT INTO meta(key,value,updated_at) VALUES ('identity_freeze',?,'t')",
            (json.dumps({"ids": ["ada"]}),),
        )
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    with pytest.raises(ApiError, match="identity_frozen"):
        seed(app, OWNER, expected_version=version)
    _unchanged(app.db)
    with app.db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key='identity_freeze'")
    seed(app, OWNER, expected_version=version)
    assert access.access_state(app.db) == "seeded"
    assert not app.db.query("SELECT 1 FROM project_access_revisions")
    assert not app.db.query("SELECT 1 FROM project_roles")
    assert not app.db.query("SELECT 1 FROM events")
    (entry,) = app.db.query("SELECT evidence FROM audit_entries")
    assert json.loads(entry["evidence"]) == {"projects": 0, "granted": 0}


@pytest.mark.parametrize(
    "table",
    ["project_access_seed", "project_access_revisions", "project_roles", "events", "audit_entries"],
)
def test_silently_skipping_any_required_row_aborts_the_whole_seed(
    app: AppState, table: str
) -> None:
    with app.db.write() as conn:
        if table == "project_access_seed":
            conn.execute("DELETE FROM projects")
        else:
            conn.execute("UPDATE projects SET archived_at='t', archived_by='ada'")
            if table == "project_access_revisions":
                # The last lead is retired. No role insert would reveal the missing revision.
                conn.execute("DELETE FROM agents WHERE principal_id='leader'")
        conn.execute(
            f"CREATE TRIGGER skip_row BEFORE INSERT ON {table} BEGIN SELECT RAISE(IGNORE); END"
        )
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    with pytest.raises(ApiError, match="Incomplete"):
        seed(app, OWNER, expected_version=version)
    _unchanged(app.db)


def test_a_final_audit_failure_rolls_back_both_projects_and_the_marker(app: AppState) -> None:
    _two_projects(app.db)
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    with app.db.write() as conn:
        conn.execute(
            "CREATE TRIGGER fail_seed BEFORE INSERT ON audit_entries"
            " WHEN NEW.action='project-access.seed'"
            " BEGIN SELECT RAISE(ABORT,'audit failed'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="audit failed"):
        seed(app, OWNER, expected_version=version)
    _unchanged(app.db)


def test_a_silent_commit_guard_rollback_must_not_return_an_operation_id(app: AppState) -> None:
    _two_projects(app.db)
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version

    def drop(conn: sqlite3.Connection) -> None:
        assert conn.execute("SELECT COUNT(*) FROM project_access_revisions").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM audit_entries").fetchone()[0] == 1
        raise WriteDropped

    guard = commit_guard.set(drop)
    try:
        with pytest.raises(ApiError, match="not committed") as refused:
            seed(app, OWNER, expected_version=version)
    finally:
        commit_guard.reset(guard)
    assert refused.value.status == 409 and app.bus.version == 0
    _unchanged(app.db)


def _seed_empty(app: AppState) -> str:
    with app.db.write() as conn:
        conn.execute("DELETE FROM projects")
        _members(conn)
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    return seed(app, OWNER, expected_version=version)


def _create(app: AppState) -> str:
    project = projects.create_project(
        app.db,
        bus=app.bus,
        slug="beta",
        key="BE",
        name="Beta",
        lead_id="leader",
        actor_id=OWNER.id,
        strict_lead=True,
    )
    return str(project["id"])


def _direct_revision_event(db: Database, pid: str, first: access.Revision) -> None:
    (event,) = db.query(
        "SELECT * FROM events WHERE type='project-access.revised' AND project_id=?", (pid,)
    )
    assert event["actor_id"] == first.saved_by
    payload = json.loads(event["payload"])
    assert payload == {
        "projectId": pid,
        "operationId": first.operation_id,
        "planKind": "new_project",
        "revision": 1,
    }
    assert ProjectAccessRevisedPayload.model_validate(payload).dump() == payload


def test_creation_after_an_empty_seed_preserves_preview_and_conversion(app: AppState) -> None:
    operation = _seed_empty(app)
    db = app.db
    pid = _create(app)
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    assert (page.state, page.basis, page.verified) == ("seeded", "stored", False)
    lead = next(i for i in page.items if i.principal_id == "leader")
    assert lead.project == "beta"
    assert any(r.id == "ticket.reopen" and r.delta == "loss" for r in lead.changes)
    (first,) = access.revisions(db, pid)
    assert (first.revision, first.plan_kind, first.saved_by) == (1, "new_project", OWNER.id)
    assert first.operation_id != operation
    _direct_revision_event(db, pid, first)
    expected = _initial_roles("leader")
    assert set(access.live_roles(db, pid)) == expected
    chosen = (restriction.Grant("beta", "viewer"),)
    plan = restriction.preview_conversion(db, "requester", OWNER.id, OWNER.id, chosen)
    result = restriction.convert(
        db,
        app.bus,
        "requester",
        actor_id=OWNER.id,
        owner_user_id=OWNER.id,
        grants=chosen,
        expected_hash=plan["hash"],
    )
    assert result["revisions"] == {"beta": 2}
    assert not access.is_restricted(db, "requester")
    assert set(access.live_roles(db, pid)) == expected | {
        access.RoleRow("requester", "viewer", "conversion", 2)
    }


@pytest.mark.parametrize(
    ("table", "condition"),
    [
        ("project_access_revisions", "NEW.plan_kind='new_project'"),
        ("project_roles", "NEW.role='reviewer'"),
        ("events", "NEW.type='project-access.revised'"),
    ],
)
def test_incomplete_access_rolls_back_project_creation(
    app: AppState, table: str, condition: str
) -> None:
    _seed_empty(app)
    db = app.db
    before = app.bus.version
    with db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER skip_row BEFORE INSERT ON {table} WHEN {condition}"
            " BEGIN SELECT RAISE(IGNORE); END"
        )
    with pytest.raises(ApiError, match="Incomplete"):
        _create(app)
    assert app.bus.version == before and access.access_state(db) == "seeded"
    assert not db.query("SELECT 1 FROM projects")
    assert not db.query("SELECT 1 FROM project_features")
    assert not db.query("SELECT 1 FROM project_access_revisions")
    assert not db.query("SELECT 1 FROM project_roles")
    assert not db.query("SELECT 1 FROM events")


def test_unseeded_creation_writes_only_the_normal_project_event(app: AppState) -> None:
    pid = _create(app)
    assert not access.revisions(app.db, pid) and not access.live_roles(app.db, pid)
    (event,) = app.db.query("SELECT type FROM events")
    assert event["type"] == "project.created"


def _config() -> config_loader.SeedConfig:
    return config_loader.SeedConfig(
        users=[],
        agents=[config_loader.AgentSeed(name="third", role="lead", session="s")],
        projects=[config_loader.ProjectSeed(slug="gamma", key="GA", name="Gamma", lead="third")],
    )


def test_import_before_seed_writes_no_access_history(app: AppState) -> None:
    with patch.object(importer, "load_config", return_value=_config()):
        importer.import_missing(app.db, Path("fixture"))
    assert projects.get_project(app.db, "gamma")["lead_id"] == "third"
    _unchanged(app.db)


def test_import_maps_only_current_project_facts_and_keeps_old_history(app: AppState) -> None:
    db = app.db
    _two_projects(db)
    with db.write() as conn:
        conn.execute("INSERT INTO agent_projects VALUES ('leader','pr_1','ada','t')")
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('global','agent','Global','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role,disabled) VALUES ('global','s','lead',1)"
        )
        conn.execute(
            "INSERT INTO agent_rights VALUES ('g','global',NULL,'project_admin','ada','t',NULL,NULL)"
        )
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    seed(app, OWNER, expected_version=version)
    old = {p: access.live_roles(db, p) for p in ("pr_1", "pr_2")}
    with patch.object(importer, "load_config", return_value=_config()):
        changes = db.query_one("SELECT total_changes()")
        planned = importer.import_missing(db, Path("fixture"), dry_run=True)
        assert len(planned.projects) == 1
        assert db.query_one("SELECT total_changes()") == changes
        importer.import_missing(db, Path("fixture"))
    pid = projects.get_project(db, "gamma")["id"]
    (first,) = access.revisions(db, pid)
    assert (first.plan_kind, first.saved_by) == ("new_project", "system")
    _direct_revision_event(db, pid, first)
    assert set(access.live_roles(db, pid)) == _initial_roles("third") | {
        access.RoleRow("leader", "viewer", "legacy", 1),
        access.RoleRow("global", "viewer", "legacy", 1),
        access.RoleRow("global", "project_admin", "legacy", 1),
    }
    for existing, rows in old.items():
        assert access.live_roles(db, existing) == rows and len(access.revisions(db, existing)) == 1


def test_missing_role_rolls_back_import_including_its_new_lead(app: AppState) -> None:
    _seed_empty(app)
    with app.db.write() as conn:
        conn.execute(
            "CREATE TRIGGER skip_role BEFORE INSERT ON project_roles WHEN NEW.role='reviewer'"
            " BEGIN SELECT RAISE(IGNORE); END"
        )
    with (
        patch.object(importer, "load_config", return_value=_config()),
        pytest.raises(ApiError, match="Incomplete"),
    ):
        importer.import_missing(app.db, Path("fixture"))
    assert not app.db.query("SELECT 1 FROM principals WHERE id='third'")
    assert not app.db.query("SELECT 1 FROM projects")
    assert not app.db.query("SELECT 1 FROM project_access_revisions")
    assert not app.db.query("SELECT 1 FROM project_roles")


def test_deferred_project_records_the_owner_and_final_lead(app: AppState) -> None:
    _seed_empty(app)
    with app.db.write() as conn:
        conn.execute("INSERT INTO meta VALUES ('lead_pending','1','t')")
    config = _config()
    config.agents[0].crewhub_lead = True
    with patch.object(config_loader, "load_config", return_value=config):
        setup_lead.choose_lead(
            app.db,
            app.bus,
            actor_id=OWNER.id,
            owner_user_id=OWNER.id,
            name="chosen",
            session="main",
            config_dir=Path("fixture"),
        )
    pid = projects.get_project(app.db, "gamma")["id"]
    (first,) = access.revisions(app.db, pid)
    assert (first.plan_kind, first.saved_by) == ("new_project", OWNER.id)
    _direct_revision_event(app.db, pid, first)
    assert access.RoleRow("chosen", "lead_agent", "legacy", 1) in access.live_roles(app.db, pid)
