"""Initialize dormant role history only from the owner's unchanged, lossless mapping."""

import json
import sqlite3
from dataclasses import replace

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.project_access_seed import seed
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


def test_seed_writes_each_projects_exact_mapping_and_shared_history_once(app: AppState) -> None:
    db = app.db
    _two_projects(db)
    page = preview_page(app, OWNER, PermissionPreviewRequest(limit=1))
    operation = seed(app, OWNER, expected_version=page.version)
    assert access.access_state(db) == "seeded"
    assert access.restricted_ids(db) == ["requester"]
    assert db.query_one("SELECT disabled FROM agents WHERE principal_id='leader'")[0] == 1
    (marker,) = db.query("SELECT * FROM project_access_seed")
    assert (marker["operation_id"], marker["seeded_by"]) == (operation, OWNER.id)
    expected = {
        access.RoleRow(holder, role, source, 1)
        for holder, source, roles in (
            ("pat", "standard", ("contributor", "planner", "reviewer")),
            ("leader", "legacy", ("contributor", "planner", "lead_agent")),
        )
        for role in roles
    }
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
