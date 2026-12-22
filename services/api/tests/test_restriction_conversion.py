"""A conversion needs a complete access history for every project it makes visible."""

from typing import Any
from unittest.mock import patch

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, restriction
from crewhub_loops.domain import project_access as access

CHOSEN = (restriction.Grant("beta", "viewer"),)
REVISION = (
    "INSERT INTO project_access_revisions"
    " (project_id,revision,operation_id,plan_kind,saved_by,saved_at) VALUES (?,?,?,?,'ada','t')"
)


@pytest.fixture
def requester(project_db: Database) -> Database:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('pat','user','Pat','t')"
        )
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('pat','member','t')")
        conn.execute("INSERT INTO restriction_events VALUES (1,'pat','set','mark','ada','t')")
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
    return project_db


def _seed(db: Database, second: str | None = "new_project") -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(REVISION, ("pr_1", 1, "seed1", "seed"))
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','pat','intake','admin',1,NULL)")
        if second:
            conn.execute(REVISION, ("pr_2", 1, "next", second))


def _preview(db: Database, grants: tuple[restriction.Grant, ...]) -> dict[str, Any]:
    return restriction.preview_conversion(db, "pat", "ada", "ada", grants)


def _convert(
    db: Database, grants: tuple[restriction.Grant, ...], confirmation: str
) -> dict[str, Any]:
    return restriction.convert(
        db,
        None,
        "pat",
        actor_id="ada",
        owner_user_id="ada",
        grants=grants,
        expected_hash=confirmation,
    )


def _unchanged(db: Database) -> None:
    assert access.is_restricted(db, "pat") and access.restriction_seq(db, "pat") == 1
    assert access.live_roles(db, "pr_1") == [access.RoleRow("pat", "intake", "admin", 1)]
    assert not access.live_roles(db, "pr_2")
    assert not db.query("SELECT 1 FROM project_access_revisions WHERE revision > 1")
    assert not db.query("SELECT 1 FROM events")
    assert not db.query("SELECT 1 FROM audit_entries")


@pytest.mark.parametrize("second", [None, "conversion"])
@pytest.mark.parametrize("grants", [CHOSEN, ()])
def test_a_conversion_cannot_initialize_any_visible_project(
    requester: Database, second: str | None, grants: tuple[restriction.Grant, ...]
) -> None:
    _seed(requester, second)
    with pytest.raises(ApiError) as preview:
        _preview(requester, grants)
    assert (preview.value.status, preview.value.code) == (409, "conflict")
    with pytest.raises(ApiError) as refused:
        _convert(requester, grants, "obsolete")
    assert (refused.value.status, refused.value.code) == (409, "conflict")
    _unchanged(requester)
    assert len(access.revisions(requester, "pr_2")) == int(second is not None)


def test_conversion_ends_intake_and_grants_only_the_previewed_role(requester: Database) -> None:
    _seed(requester)
    preview = _preview(requester, CHOSEN)
    alpha, beta = preview["projects"]
    assert alpha["ending"] == [{"role": "intake", "source": "admin"}] and not alpha["granting"]
    assert beta["granting"] == ["viewer"] and not beta["ending"]
    _unchanged(requester)
    result = _convert(requester, CHOSEN, preview["hash"])
    assert result["revisions"] == {"alpha": 2, "beta": 2}
    assert not access.is_restricted(requester, "pat")
    assert not access.live_roles(requester, "pr_1")
    assert access.live_roles(requester, "pr_2") == [
        access.RoleRow("pat", "viewer", "conversion", 2)
    ]
    for project in ("pr_1", "pr_2"):
        revision = access.revisions(requester, project)[-1]
        assert (revision.plan_kind, revision.operation_id) == ("conversion", result["operationId"])


def test_a_revision_change_invalidates_confirmation(requester: Database) -> None:
    _seed(requester)
    preview = _preview(requester, CHOSEN)
    with requester.write() as conn:
        conn.execute(REVISION, ("pr_2", 2, "edit", "save"))
    with pytest.raises(ApiError) as stale:
        _convert(requester, CHOSEN, preview["hash"])
    assert (stale.value.status, stale.value.code) == (409, "stale")
    assert access.is_restricted(requester, "pat") and not access.live_roles(requester, "pr_2")
    assert access.live_roles(requester, "pr_1") == [access.RoleRow("pat", "intake", "admin", 1)]
    assert not requester.query("SELECT 1 FROM events")


def test_a_failed_audit_rolls_back_both_projects_and_the_clear(requester: Database) -> None:
    _seed(requester)
    preview = _preview(requester, CHOSEN)
    with (
        patch.object(audit, "record", side_effect=RuntimeError("audit failure")),
        pytest.raises(RuntimeError, match="audit failure"),
    ):
        _convert(requester, CHOSEN, preview["hash"])
    _unchanged(requester)


def test_unseeded_conversion_still_clears_only_the_restriction(requester: Database) -> None:
    with pytest.raises(ApiError) as refused:
        _preview(requester, CHOSEN)
    assert refused.value.code == "conflict"
    result = _convert(requester, (), _preview(requester, ())["hash"])
    assert not result["revisions"] and not access.is_restricted(requester, "pat")
    assert not requester.query("SELECT 1 FROM project_access_revisions")
    assert not requester.query("SELECT 1 FROM project_roles")
