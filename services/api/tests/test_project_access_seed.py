"""Initialize dormant role history only from the owner's unchanged, lossless mapping."""

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import cli_logins
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.events import ProjectAccessRevisedPayload
from crewhub_loops.contracts.owner_requests import AgentRemovePayload
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.domain import (
    agents,
    audit,
    automations,
    filling_open,
    owner_requests,
    project_access_seed,
    projects,
    restriction,
    setup_lead,
)
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.held_roles import held_roles
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.seed import config_loader, importer
from crewhub_loops.settings import Settings
from first_filling import REASON, SESSION, Copy, seed, sign_in

OWNER = Principal("ada", "user", "", "session", role="admin")
NOTE = f"First filling, given by the owner: {REASON}"


@pytest.fixture
def app(project_db: Database) -> AppState:
    return AppState(Settings.model_construct(owner_user_id=OWNER.id), project_db, Bus())


def _unchanged(db: Database) -> None:
    assert not access.is_seeded(db)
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
            access.Revision(1, operation, "seed", OWNER.id, marker["seeded_at"], NOTE)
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
    assert json.loads(entry["evidence"]) == {
        "projects": 2,
        "granted": 13,
        "reason": REASON,
        "copy": "before-roles.db",
    }


def test_a_conditional_agent_loss_on_a_later_page_blocks_the_whole_seed(app: AppState) -> None:
    with app.db.write() as conn:  # not a member: what its roles must be is not decided yet
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('out','agent','x','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('out','s','lead')"
        )
    page = preview_page(app, OWNER, PermissionPreviewRequest(limit=1))
    assert not page.items[0].changes and page.next_offset == 1
    last = preview_page(app, OWNER, PermissionPreviewRequest()).items[2]
    reopen = next(r for r in last.changes if r.id == "ticket.reopen")
    assert reopen.conditional and reopen.delta == "loss"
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
    assert [i.model_copy(update={"roles": []}) for i in before.items] == [
        i.model_copy(update={"roles": []}) for i in after.items
    ]
    assert before.items != after.items  # only the roles tell it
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
    assert json.loads(entry["evidence"]) == {
        "projects": 0,
        "granted": 0,
        "reason": REASON,
        "copy": "before-roles.db",
    }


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


def _fill(app: AppState, *, session: str = SESSION, reason: str = REASON, copy: Any = None) -> str:
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    return project_access_seed.seed(
        app,
        OWNER,
        session=session,
        reason=reason,
        expected_version=version,
        copy=copy or Copy(),
    )


@pytest.mark.parametrize("reason", ["", " \n\t ", "x" * 201, "a\x00b"])
def test_nothing_is_filled_in_without_a_reason(app: AppState, reason: str) -> None:
    sign_in(app, OWNER.id)
    with pytest.raises(ApiError, match="Give a reason") as refused:
        _fill(app, reason=reason)
    assert refused.value.status == 400
    _unchanged(app.db)


def test_the_longest_reason_fits_in_the_history(app: AppState) -> None:
    sign_in(app, OWNER.id)
    _fill(app, reason="x " * 99 + "xx")
    (first,) = access.revisions(app.db, "pr_1")
    assert first.note.endswith(": " + "x " * 99 + "xx")


def test_only_the_owners_live_session_fills_in_the_roles(app: AppState) -> None:
    _two_projects(app.db)
    later, before = "2999-01-01T00:00:00Z", "2000-01-01T00:00:00Z"
    for who, until in ((None, ""), ("pat", later), (OWNER.id, before)):
        if who:  # somebody else's, and one that ran out
            sign_in(app, who, until=until)
        with pytest.raises(ApiError) as refused:
            _fill(app)
        assert refused.value.code == "unauthenticated"
        _unchanged(app.db)


def test_a_session_that_ends_during_the_filling_leaves_nothing(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_projects(app.db)
    sign_in(app, OWNER.id, until="2030-01-01T00:00:00Z")
    monkeypatch.setattr(cli_logins, "utcnow", lambda: datetime(2029, 12, 31, tzinfo=UTC))
    record = audit.record

    def last_line(*args: Any, **more: Any) -> int:
        monkeypatch.setattr(cli_logins, "utcnow", lambda: datetime(2030, 1, 1, tzinfo=UTC))
        return record(*args, **more)

    monkeypatch.setattr(audit, "record", last_line)
    with pytest.raises(ApiError) as refused:
        _fill(app)
    assert refused.value.code == "unauthenticated" and app.bus.version == 0
    _unchanged(app.db)


def test_the_copy_is_made_when_all_is_right_and_before_the_first_row(app: AppState) -> None:
    _two_projects(app.db)
    sign_in(app, OWNER.id)

    class Looks(Copy):
        def make(self) -> str:
            _unchanged(app.db)
            return super().make()

    kept = Looks()
    _fill(app, copy=kept)
    ((evidence,),) = app.db.query("SELECT evidence FROM audit_entries")
    assert json.loads(evidence)["copy"] == "before-roles.db" and kept.kept


def test_without_a_copy_nothing_is_written(app: AppState) -> None:
    sign_in(app, OWNER.id)

    class Full(Copy):
        def make(self) -> str:
            raise ApiError("unavailable", "no copy")

    with pytest.raises(ApiError, match="no copy"):
        _fill(app, copy=Full())
    _unchanged(app.db)


def test_a_refused_filling_makes_no_copy_and_leaves_none(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(app, OWNER.id)
    kept = Copy()
    with monkeypatch.context() as shut:
        shut.setattr(filling_open, "OPEN", (filling_open.Line("x", "This is not done."),))
        shut.setattr(kept, "make", lambda: pytest.fail("a copy for a filling that is refused"))
        with pytest.raises(ApiError, match="cannot be filled in yet. This is not done."):
            _fill(app, copy=kept)
    monkeypatch.setattr(audit, "record", Mock(side_effect=ApiError("conflict", "too late")))
    with pytest.raises(ApiError, match="too late"):
        _fill(app, copy=kept)
    assert not kept.kept
    monkeypatch.setattr(audit, "record", Mock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):  # it is not sure that nothing was saved: the copy stays
        _fill(app, copy=kept)
    assert kept.kept
    _unchanged(app.db)


def test_a_fault_after_the_filling_is_saved_leaves_its_copy(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The filling is final then, and this is its only copy."""
    sign_in(app, OWNER.id)
    kept = Copy()
    monkeypatch.setattr(app.bus, "notify", Mock(side_effect=ApiError("conflict", "too late")))
    with pytest.raises(ApiError, match="too late"):
        _fill(app, copy=kept)
    assert access.is_seeded(app.db)
    assert kept.kept


def test_two_fillings_at_once_give_one(app: AppState) -> None:
    _two_projects(app.db)
    sign_in(app, OWNER.id)
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    start = threading.Barrier(2)

    def one(_: int) -> str:
        start.wait(5)
        try:
            return project_access_seed.seed(
                app,
                OWNER,
                session=SESSION,
                reason=REASON,
                expected_version=version,
                copy=Copy(),
            )
        except ApiError as refused:
            return str(refused)

    with ThreadPoolExecutor(2) as pool:
        answers = sorted(pool.map(one, range(2)), key=lambda said: "already" in said)
    assert "already initialized" in answers[1]
    written = app.db.query("SELECT DISTINCT operation_id FROM project_access_revisions")
    assert [row["operation_id"] for row in written] == [answers[0]]
    assert len(app.db.query("SELECT 1 FROM audit_entries")) == 1


def _seed_empty(app: AppState) -> str:
    with app.db.write() as conn:
        conn.execute("DELETE FROM projects")
        _members(conn)
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    return seed(app, OWNER, expected_version=version)


def _switch(db: Database, state: str) -> None:
    if state == "active":
        with db.write() as conn:
            conn.execute(
                "INSERT INTO global_features(key,value,updated_at,updated_by)"
                " VALUES ('roles_enforced','true','t','ada')"
            )
    assert access.access_state(db) == state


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


@pytest.mark.parametrize("state", ["seeded", "active"])
def test_creation_after_an_empty_seed_preserves_preview_and_conversion(
    app: AppState, state: str
) -> None:
    operation = _seed_empty(app)
    db = app.db
    _switch(db, state)
    pid = _create(app)
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    assert (page.state, page.basis, page.verified) == (state, "stored", False)
    lead = next(i for i in page.items if i.principal_id == "leader")
    assert lead.project == "beta"
    assert not lead.changes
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


@pytest.mark.parametrize("state", ["seeded", "active"])
def test_a_project_made_by_an_older_version_does_not_keep_a_person_restricted(
    app: AppState, state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older version, back for a while, makes a project without the first revision. The person
    becomes an ordinary one, and nobody holds a role there by it: the project stays as it is."""
    _seed_empty(app)
    db = app.db
    with monkeypatch.context() as older:
        older.setattr(project_access_seed, "new_project", lambda *_, **__: None)
        pid = _create(app)
    _switch(db, state)
    chosen = (restriction.Grant("beta", "viewer"),)
    with pytest.raises(ApiError) as refused:  # no role can be chosen where none can be stored
        restriction.preview_conversion(db, "requester", OWNER.id, OWNER.id, chosen)
    assert refused.value.code == "conflict" and access.is_restricted(db, "requester")
    assert (refused.value.detail or {})["reason"] == "no_first_version"

    plan = restriction.preview_conversion(db, "requester", OWNER.id, OWNER.id, ())
    assert [p["slug"] for p in plan["projects"] if p["firstVersion"] is False] == ["beta"]
    result = restriction.convert(
        db, app.bus, "requester", actor_id=OWNER.id, owner_user_id=OWNER.id, grants=(),
        expected_hash=plan["hash"],
    )  # fmt: skip
    assert not access.is_restricted(db, "requester") and result["revisions"] == {}
    assert not access.revisions(db, pid) and not access.live_roles(db, pid)
    with db.reading() as reader:
        for who in ("requester", "leader", OWNER.id):
            assert held_roles(reader, who, pid) == ()


@pytest.mark.parametrize("state", ["seeded", "active"])
@pytest.mark.parametrize(
    ("table", "condition"),
    [
        ("project_access_revisions", "NEW.plan_kind='new_project'"),
        ("project_roles", "NEW.role='reviewer'"),
        ("events", "NEW.type='project-access.revised'"),
    ],
)
def test_incomplete_access_rolls_back_project_creation(
    app: AppState, table: str, condition: str, state: str
) -> None:
    _seed_empty(app)
    db = app.db
    _switch(db, state)
    before = app.bus.version
    with db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER skip_row BEFORE INSERT ON {table} WHEN {condition}"
            " BEGIN SELECT RAISE(IGNORE); END"
        )
    with pytest.raises(ApiError, match="Incomplete"):
        _create(app)
    assert app.bus.version == before and access.access_state(db) == state
    assert not db.query("SELECT 1 FROM projects")
    assert not db.query("SELECT 1 FROM project_features")
    assert not db.query("SELECT 1 FROM project_access_revisions")
    assert not db.query("SELECT 1 FROM project_roles")
    assert not db.query("SELECT 1 FROM events")


def _two_led_by_temp(app: AppState) -> list[str]:
    """`temp` leads two projects and loses them again: one to `leader`, one to the archive."""
    _seed_empty(app)
    with write_tx(app.db, app.bus) as tx:
        create_agent_rows(tx, actor_id="ada", name="temp", display_name="T", herdr_session="s")
    found = []
    for slug, key in (("beta", "BE"), ("gamma", "GA")):
        project = projects.create_project(
            app.db, slug=slug, key=key, name=slug, lead_id="temp", actor_id="ada", strict_lead=True
        )
        found.append(str(project["id"]))
        assert _held(app.db, found[-1]) == {"contributor", "planner", "lead_agent"}
    with app.db.write() as conn:
        conn.execute("UPDATE projects SET lead_id='leader' WHERE slug='beta'")
        conn.execute("UPDATE projects SET archived_at='t', archived_by='ada' WHERE slug='gamma'")
    return found


def _held(db: Database, pid: str) -> set[str]:
    return {r.role for r in access.live_roles(db, pid) if r.principal_id == "temp"}


@pytest.mark.parametrize("state", ["seeded", "active"])
def test_a_removed_agents_roles_never_reach_a_new_agent_with_its_name(
    app: AppState, state: str
) -> None:
    db = app.db
    found = _two_led_by_temp(app)
    if state == "active":
        with db.write() as conn:
            conn.execute(
                "INSERT INTO global_features(key,value,updated_at,updated_by)"
                " VALUES ('roles_enforced','true','t','ada')"
            )
    others = [[r for r in access.live_roles(db, pid) if r.principal_id != "temp"] for pid in found]
    agents.remove_agent(db, app.bus, actor=OWNER, name="temp")
    for pid, rest in zip(found, others, strict=True):
        assert access.live_roles(db, pid) == rest
        first, last = access.revisions(db, pid)
        assert (last.plan_kind, last.saved_by) == ("compat", "ada")
    assert len({access.revisions(db, pid)[1].operation_id for pid in found}) == 1
    # The archived project keeps the name, so only a free name can be made again.
    with db.write() as conn:
        conn.execute("UPDATE projects SET lead_id='leader'")
        conn.execute("DELETE FROM principals WHERE id='temp'")
    with write_tx(db, app.bus) as tx:
        create_agent_rows(tx, actor_id="ada", name="temp", display_name="T", herdr_session="s")
    assert [_held(db, pid) for pid in found] == [{"viewer"}, {"viewer"}]  # as any new agent


def test_switched_off_keeps_the_roles_and_removed_ends_them_for_the_next_with_that_name(
    app: AppState,
) -> None:
    db = app.db

    def new_agent() -> None:
        with write_tx(db, app.bus) as tx:
            create_agent_rows(tx, actor_id="ada", name="temp", display_name="T", herdr_session="s")

    def member(yes: bool) -> None:
        agents.set_membership(
            db, None, "temp", "alpha", member=yes, actor_id="ada", owner_user_id="ada"
        )

    def by_hand() -> None:
        with db.write() as conn:
            conn.execute(
                "INSERT INTO project_roles SELECT 'pr_1', 'temp', 'project_admin', 'admin',"
                " max(revision), NULL FROM project_access_revisions WHERE project_id = 'pr_1'"
            )

    def counts() -> set[str]:
        with db.reading() as reader:
            return {role.id for role in held_roles(reader, "temp", "pr_1")}

    new_agent()
    member(True)
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    seed(app, OWNER, expected_version=page.version)
    normal = counts()
    by_hand()
    before, history = access.live_roles(db, "pr_1"), access.revisions(db, "pr_1")
    assert counts() == normal | {"project_admin"}

    keys = AgentKeys(db)
    assert keys.update_agent("temp", disabled=True, herdr_session=None)
    assert counts() == set()  # off: they do not count, and they are all still there
    assert (access.live_roles(db, "pr_1"), access.revisions(db, "pr_1")) == (before, history)
    assert keys.update_agent("temp", disabled=False, herdr_session=None)
    assert counts() == normal | {"project_admin"}

    member(False)  # a member cannot be removed
    if "project_admin" not in _held(db, "pr_1"):
        by_hand()  # the worst case: such a row is still live when the agent goes
    assert "principal" in agents.remove_agent(db, app.bus, actor=OWNER, name="temp")["removed"]
    assert _held(db, "pr_1") == set()
    assert access.revisions(db, "pr_1")[-1].note == "The agent was removed"
    new_agent()
    member(True)
    assert _held(db, "pr_1") == counts() == normal  # as any new member


def test_roles_that_cannot_be_ended_never_stop_a_removal_and_keep_the_name_taken(
    app: AppState,
) -> None:
    db = app.db
    found = _two_led_by_temp(app)
    with db.write() as conn:  # the event is the last write of a revision: half of it must go too
        conn.execute(
            "CREATE TRIGGER no_event BEFORE INSERT ON events WHEN NEW.type ="
            f" 'project-access.revised' AND NEW.project_id = '{found[0]}'"
            " BEGIN SELECT RAISE(ABORT, 'full'); END"
        )
        conn.execute("UPDATE projects SET lead_id='leader'")  # nothing points at the name
    done = agents.remove_agent(db, app.bus, actor=OWNER, name="temp")
    assert done["removed"] == ["agent"]
    assert db.query_one("SELECT 1 FROM agents WHERE principal_id='temp'") is None
    assert [len(access.revisions(db, pid)) for pid in found] == [1, 2]
    assert [len(_held(db, pid)) for pid in found] == [3, 0]
    with pytest.raises(ApiError, match="already exists"), write_tx(db, app.bus) as tx:
        create_agent_rows(tx, actor_id="ada", name="temp", display_name="T", herdr_session="s")
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    assert "temp" not in {i.principal_id for i in page.items}


def test_a_removal_that_left_roles_is_done_again_and_finishes(app: AppState) -> None:
    """CL-945."""
    db = app.db

    def remove(who: Principal = OWNER, name: str = "temp") -> dict[str, Any]:
        return agents.remove_agent(db, app.bus, actor=who, name=name)

    found = _two_led_by_temp(app)
    with db.write() as conn:
        conn.execute("UPDATE projects SET lead_id='leader'")
        conn.execute(
            "CREATE TRIGGER stuck BEFORE UPDATE OF to_rev ON project_roles WHEN"
            f" NEW.project_id = '{found[0]}' BEGIN SELECT RAISE(ABORT, 'stuck'); END"
        )
    first = remove()
    assert (first["removed"], first["unfinished"]) == (["agent"], ["roles"])
    for name in ("temp", "never-was"):  # a login is told no more about the one than the other
        assert owner_requests.agent_context(db, name) == {"name": name, "exists": False}
    with pytest.raises(ApiError, match="still could not be ended; nothing was changed"):
        remove()
    assert [len(_held(db, pid)) for pid in found] == [3, 0]

    with db.write() as conn:
        conn.execute("DROP TRIGGER stuck")
    other = Principal("leader", "agent", "", "key", agent_role="lead", key_scope="admin")
    with pytest.raises(ApiError, match="only who removed this agent"):
        remove(other)
    with write_tx(db) as tx:
        wanted = AgentRemovePayload(name="temp")
        target, expect, card = owner_requests._agent_remove_prepare(tx, wanted)
        assert expect["finish"] and "its name is free again" in card["warnings"][0]
        row: Any = {"target": target, "expect": json.dumps(expect)}
        assert not owner_requests._agent_stale(tx, row)
        with tx.savepoint():
            done = owner_requests._agent_remove_run(tx, row, "ada")
        assert owner_requests._agent_stale(tx, row)
    assert done == {
        "removed": ["roles", "principal"], "removedBefore": ["agent"], "revokedKeys": 0,
        "pausedTasks": [], "pausedAutomations": [],
    }  # fmt: skip
    assert [_held(db, pid) for pid in found] == [set(), set()]
    assert db.query_one("SELECT 1 FROM principals WHERE id='temp'") is None
    for name in ("temp", "never-was"):
        with pytest.raises(ApiError, match="agent not found"), write_tx(db) as tx:
            owner_requests._agent_remove_prepare(tx, AgentRemovePayload(name=name))
        with pytest.raises(ApiError, match="agent not found"):
            remove(name=name)


def _removed_with_roles_left(app: AppState) -> None:
    db = app.db
    _two_led_by_temp(app)
    with db.write() as conn:
        conn.execute("UPDATE projects SET lead_id='leader'")
        conn.execute(
            "CREATE TRIGGER stuck BEFORE UPDATE OF to_rev ON project_roles"
            " BEGIN SELECT RAISE(ABORT, 'stuck'); END"
        )
    assert agents.remove_agent(db, app.bus, actor=OWNER, name="temp")["unfinished"] == ["roles"]
    with db.write() as conn:
        conn.execute("DROP TRIGGER stuck")


def _on_for_temp(app: AppState) -> None:
    raw = {
        "name": "Made by",
        "state": "on",
        "when": {"type": "created"},
        "filters": {"madeBy": {"id": "temp"}},
        "actions": [{"type": "add_checklist", "title": "Look", "items": ["Look at it"]}],
    }
    automations.create_automation(
        app.db, app.bus, principal=OWNER, slug="beta", raw=raw, skills_dir=Path()
    )


def test_an_admin_who_finishes_a_removal_also_switches_off_what_names_the_agent(
    app: AppState,
) -> None:
    """CL-945: the name is free then, and nothing may listen to a new agent that gets it."""
    _removed_with_roles_left(app)
    _on_for_temp(app)
    done = agents.remove_agent(app.db, app.bus, actor=OWNER, name="temp")
    assert done["removed"] == ["roles", "principal"]
    states = [r["state"] for r in app.db.query("SELECT state FROM automations")]
    assert states == ["off"]
    assert done["pausedAutomations"] == ["Made by (beta)"]


def test_an_automation_that_still_asks_for_the_name_does_not_hold_up_the_owners_card(
    app: AppState,
) -> None:
    """CL-945: the name stays taken, so an automation can filter on it and be on. The owner's card
    is still good then, and is void when that changed after the card was made."""
    db = app.db
    _removed_with_roles_left(app)

    def asked(tx: Any) -> Any:
        wanted = AgentRemovePayload(name="temp")
        target, expect, card = owner_requests._agent_remove_prepare(tx, wanted)
        return {"target": target, "expect": json.dumps(expect), "said": card["warnings"][1:]}

    with write_tx(db) as tx:
        before = asked(tx)
        assert not owner_requests._agent_stale(tx, before)
    _on_for_temp(app)
    with write_tx(db) as tx:
        assert owner_requests._agent_stale(tx, before)  # switched on after that card
        row = asked(tx)
        assert not owner_requests._agent_stale(tx, row)
        with tx.savepoint():
            done = owner_requests._agent_remove_run(tx, row, "ada")
        assert done["removed"] == ["roles", "principal"]
    # The name is free now, so nothing may still listen to it
    assert row["said"] == [
        "Goes off, until somebody chooses who takes it over: 1 automation, in beta."
    ]
    assert done["pausedAutomations"] == ["Made by (beta)"]
    assert db.query_one("SELECT 1 FROM automations WHERE state = 'on'") is None
    with write_tx(db) as tx:
        again = {"target": "temp", "expect": row["expect"]}
        assert owner_requests._agent_stale(tx, again)  # and it is done only once


def test_a_finished_removal_keeps_a_name_that_is_history(app: AppState) -> None:
    db = app.db
    found = _two_led_by_temp(app)  # the archived project still names it
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER stuck BEFORE UPDATE OF to_rev ON project_roles"
            " BEGIN SELECT RAISE(ABORT, 'stuck'); END"
        )
    assert agents.remove_agent(db, app.bus, actor=OWNER, name="temp")["unfinished"] == ["roles"]
    with db.write() as conn:
        conn.execute("DROP TRIGGER stuck")
    done = agents.remove_agent(db, app.bus, actor=OWNER, name="temp")
    assert (done["removed"], done["removedBefore"]) == (["roles"], ["agent"])
    assert [_held(db, pid) for pid in found] == [set(), set()]
    with pytest.raises(ApiError, match="agent not found"):
        agents.remove_agent(db, app.bus, actor=OWNER, name="temp")


def test_a_role_that_only_seems_ended_keeps_the_name_taken(app: AppState) -> None:
    db = app.db
    found = _two_led_by_temp(app)
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER skipped BEFORE UPDATE ON project_roles WHEN OLD.role = 'planner'"
            " BEGIN SELECT RAISE(IGNORE); END"
        )
        conn.execute("UPDATE projects SET lead_id='leader'")
    assert agents.remove_agent(db, app.bus, actor=OWNER, name="temp")["removed"] == ["agent"]
    assert [_held(db, pid) for pid in found] == [{"planner"}, {"planner"}]


def test_a_removal_is_whole_or_nothing_when_sqlite_ends_the_transaction(app: AppState) -> None:
    db = app.db
    found = _two_led_by_temp(app)
    with db.write() as conn:  # as at a full disk
        conn.execute(
            "CREATE TRIGGER full_disk BEFORE INSERT ON project_access_revisions"
            " BEGIN SELECT RAISE(ROLLBACK, 'full'); END"
        )
    with pytest.raises(sqlite3.Error):
        agents.remove_agent(db, app.bus, actor=OWNER, name="temp")
    assert db.query_one("SELECT 1 FROM agents WHERE principal_id='temp'") is not None
    assert [len(_held(db, pid)) for pid in found] == [3, 3]
    assert not db.query("SELECT 1 FROM audit_entries WHERE action='agents.remove'")


def test_other_principals_never_block_a_new_project_or_the_preview_after_a_seed(
    app: AppState,
) -> None:
    db = app.db
    with db.write() as conn:
        for name in ("gone", "both"):
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?,'agent','x','t')",
                (name,),
            )
            conn.execute(
                "INSERT INTO agents (principal_id,herdr_session,role) VALUES (?,?,'lead')",
                (name, name),
            )
    _seed_empty(app)
    pid = _create(app)
    assert any(r.principal_id == "gone" for r in access.live_roles(db, pid))
    with write_tx(db, app.bus) as tx:
        removed, _keys = agents._delete_agent_rows(tx, "gone", None)
    assert "principal" in removed
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    assert {i.principal_id for i in page.items} == {"ada", "both", "leader", "pat", "requester"}
    # Somebody with two records gets no role, and only the owner's comparison waits for a repair.
    with db.write() as conn:
        conn.execute(
            "INSERT INTO users (principal_id,role,updated_at) VALUES ('both','member','t')"
        )
    second = projects.create_project(
        db,
        bus=app.bus,
        slug="gamma",
        key="GA",
        name="Gamma",
        lead_id="leader",
        actor_id=OWNER.id,
        strict_lead=True,
    )
    assert set(access.live_roles(db, str(second["id"]))) == _initial_roles("leader")
    with pytest.raises(ApiError, match="unavailable"):
        preview_page(app, OWNER, PermissionPreviewRequest())


def test_unseeded_creation_writes_only_the_normal_project_event(app: AppState) -> None:
    pid = _create(app)
    assert not access.revisions(app.db, pid) and not access.live_roles(app.db, pid)
    (event,) = app.db.query("SELECT type FROM events")
    assert event["type"] == "project.created"


def test_on_without_a_seed_is_unreadable_so_no_project_is_made(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO global_features(key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced','true','t','ada')"
        )
    before = len(app.db.query("SELECT 1 FROM projects"))
    with pytest.raises(access.SwitchUnreadableError):
        _create(app)
    assert len(app.db.query("SELECT 1 FROM projects")) == before
    _unchanged(app.db)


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
        conn.execute("INSERT INTO agent_projects SELECT 'global', id, 'ada', 't' FROM projects")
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
    for existing, rows in old.items():  # only what any new agent gets, in a revision of its own
        new = access.RoleRow("third", "viewer", "legacy", 2)
        assert set(access.live_roles(db, existing)) == {*rows, new}
        assert [r.plan_kind for r in access.revisions(db, existing)] == ["seed", "compat"]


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
