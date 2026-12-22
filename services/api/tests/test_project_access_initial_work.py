"""Offline, read-only owner comparisons of a dormant initial role history."""

from dataclasses import replace
from unittest.mock import patch

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.domain import project_access_standing as standing
from crewhub_loops.domain import projects
from crewhub_loops.domain.permission_preview import initial_work_page, preview_page
from crewhub_loops.domain.project_access_seed import seed
from crewhub_loops.settings import Settings

OWNER = Principal("ada", "user", "", "session", role="admin")
REQUEST = PermissionPreviewRequest(retain_agent_work=True)


@pytest.fixture
def app(project_db: Database) -> AppState:
    return AppState(Settings.model_construct(owner_user_id=OWNER.id), project_db, Bus())


def _initialize(app: AppState) -> None:
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    seed(app, OWNER, expected_version=version)


def test_dormant_comparison_survives_reactivation_and_keeps_every_refusal(app: AppState) -> None:
    db = app.db
    with db.write() as conn:
        for actor, role in (("router", "router"), ("worker", "lead")):
            conn.execute(
                "INSERT INTO principals(id,kind,display_name,created_at) VALUES (?,'agent',?,'t')",
                (actor, actor),
            )
            conn.execute(
                "INSERT INTO agents(principal_id,herdr_session,role) VALUES (?,'s',?)",
                (actor, role),
            )
        conn.execute("INSERT INTO agent_projects VALUES ('worker','pr_1','ada','t')")
    expected = preview_page(app, OWNER, REQUEST)
    with pytest.raises(ApiError, match="conflict"):
        initial_work_page(app, OWNER, REQUEST)
    with db.write() as conn:
        conn.execute("UPDATE agents SET disabled=1")
    _initialize(app)
    first = initial_work_page(app, OWNER, PermissionPreviewRequest(limit=1, retain_agent_work=True))
    assert first.next_offset == 1
    with db.write() as conn:
        conn.execute("UPDATE agents SET disabled=0")
    plain = preview_page(app, OWNER, PermissionPreviewRequest())
    before = db.query_one("SELECT total_changes()")
    with patch.object(db, "reading", wraps=db.reading) as reading:
        result = initial_work_page(app, OWNER, REQUEST)
    reading.assert_called_once_with()
    assert result.items == expected.items and result.basis == "stored"
    assert result.state == "seeded" and result.catalogue_ceilings_only and not result.verified
    assert result.version not in {expected.version, plain.version, first.version}
    assert [len(i.changes) for i in result.items] == [0, 9, 34, 37]
    assert all(
        r.delta == "loss" and r.remaining_delta == "same" for i in result.items for r in i.changes
    )
    for version in (first.version, expected.version, plain.version, result.version):
        next_page = PermissionPreviewRequest(offset=1, version=version, retain_agent_work=True)
        if version == result.version:
            assert initial_work_page(app, OWNER, next_page).items == result.items[1:]
        else:
            with pytest.raises(ApiError, match="stale"):
                initial_work_page(app, OWNER, next_page)
    with pytest.raises(ApiError, match="conflict"):
        preview_page(app, OWNER, REQUEST)
    with pytest.raises(ApiError, match="owner_only"):
        initial_work_page(app, replace(OWNER, via="key"), REQUEST)
    assert preview_page(app, OWNER, PermissionPreviewRequest()) == plain
    assert before == db.query_one("SELECT total_changes()")

    with db.write() as conn:
        conn.execute("DELETE FROM agent_projects WHERE agent_id='worker'")
    with pytest.raises(ApiError, match="conflict"):
        initial_work_page(app, OWNER, REQUEST)


def test_every_project_must_still_have_its_complete_first_revision(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute("DELETE FROM projects")
    _initialize(app)
    with pytest.raises(ApiError, match="conflict"):
        initial_work_page(app, OWNER, REQUEST)
    for slug in ("alpha", "beta"):
        projects.create_project(
            app.db,
            slug=slug,
            key=slug[:2].upper(),
            name=slug,
            lead_id="leader",
            actor_id=OWNER.id,
            strict_lead=True,
        )
    request = PermissionPreviewRequest(limit=1, retain_agent_work=True)
    page = initial_work_page(app, OWNER, request)
    assert page.total == 4 and page.next_offset == 1
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO project_access_revisions(project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " SELECT max(id),2,'edit','save','ada','t' FROM projects"
        )
    # The same live rows under a later revision are ineligible, even beyond the first page.
    with pytest.raises(ApiError, match="conflict"):
        initial_work_page(app, OWNER, request)


def test_exact_sources_all_principals_and_revision_are_required(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute("UPDATE agents SET disabled=1")
    _initialize(app)
    with app.db.reading() as reader:
        snapshot = standing.owner_snapshot(reader, OWNER, OWNER.id)
    (project,) = snapshot.projects
    assert project.live_roles
    first, *rest = project.live_roles
    extra = model.Standing(
        Principal("new", "agent", "", "key", agent_role="lead"), True, True, False
    )
    for roles in (
        None,
        (),
        tuple(rest),
        (replace(first, source="admin"), *rest),
        (replace(first, source="conversion"), *rest),
        (replace(first, role="viewer"), *rest),
        (replace(first, from_rev=2), *rest),
        (*project.live_roles, replace(first, source="auto")),
    ):
        with pytest.raises(ValueError):
            model.initial_work_preview(
                "seeded",
                (replace(project, live_roles=roles),),
                owner_id=OWNER.id,
                revisions={"pr_1": 1},
            )
    for invalid in (
        replace(project, proposal=()),
        replace(project, proposal=(model.Grant("leader", "viewer", "admin"),)),
        replace(project, standings=(*project.standings, extra)),
    ):
        with pytest.raises(ValueError):
            model.initial_work_preview(
                "seeded", (invalid,), owner_id=OWNER.id, revisions={"pr_1": 1}
            )
    for value in ("true", "1", "null"):
        with app.db.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO global_features(key,value,updated_at,updated_by)"
                " VALUES ('roles_enforced',?,'t','ada')",
                (value,),
            )
        with pytest.raises(ApiError, match="conflict"):
            initial_work_page(app, OWNER, REQUEST)
