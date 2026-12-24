"""A conversion needs a complete access history for every project it makes visible."""

from typing import Any
from unittest.mock import patch

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_roles as roles
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, restriction
from crewhub_loops.domain import project_access as access

CHOSEN = (restriction.Grant("beta", "viewer"),)
REVISION = (
    "INSERT INTO project_access_revisions"
    " (project_id,revision,operation_id,plan_kind,saved_by,saved_at) VALUES (?,?,?,?,'ada','t')"
)


@pytest.fixture
def member(project_db: Database) -> Database:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('pat','user','Pat','t')"
        )
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('pat','member','t')")
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
    return project_db


def _restrict(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO restriction_events VALUES (1,'pat','set','mark','ada','t')")


@pytest.fixture
def requester(member: Database) -> Database:
    _restrict(member)
    return member


def _seed(db: Database, second: str | None = "new_project") -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(REVISION, ("pr_1", 1, "seed1", "seed"))
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','pat','intake','admin',1,NULL)")
        if second == "half":  # its first version is gone: the database never lets this happen
            conn.execute("DROP TRIGGER trg_project_access_revisions_next")
            conn.execute(REVISION, ("pr_2", 2, "next", "save"))
        elif second:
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
    assert not db.query(
        "SELECT 1 FROM project_access_revisions WHERE plan_kind='conversion' AND revision > 1"
    )
    assert not db.query("SELECT 1 FROM events")
    assert not db.query("SELECT 1 FROM audit_entries")


@pytest.mark.parametrize(
    ("second", "grants"),
    [(None, CHOSEN), ("conversion", CHOSEN), ("conversion", ()), ("half", CHOSEN), ("half", ())],
)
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


def test_which_roles_a_person_can_get_after_a_restriction_is_written_out(
    requester: Database,
) -> None:
    """Red after a new role? Somebody decides first whether a person may get it here."""
    may = {"viewer", "contributor", "planner", "reviewer", "project_admin"}
    may_not = {
        "lead_agent", "kept_agent_work", "intake", "triager", "sensitive_reviewer", "lead_triage",
    }  # fmt: skip
    assert {role.id for role in roles.ROLES} == may | may_not
    _seed(requester)
    accepted = set()
    for role in roles.ROLES:
        try:
            _preview(requester, (restriction.Grant("beta", role.id),))
        except ApiError as refused:
            assert refused.code == "validation_error"
        else:
            accepted.add(role.id)
    assert accepted == may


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
    shown = _preview(requester, ())
    # nobody has roles yet, so the dialog says nothing about a project without them
    assert [p["firstVersion"] for p in shown["projects"]] == [None, None]
    result = _convert(requester, (), shown["hash"])
    assert not result["revisions"] and not access.is_restricted(requester, "pat")
    assert not requester.query("SELECT 1 FROM project_access_revisions")
    assert not requester.query("SELECT 1 FROM project_roles")


def _mark(db: Database, confirmation: str) -> dict[str, Any]:
    return restriction.mark(
        db, None, "pat", actor_id="ada", owner_user_id="ada", expected_hash=confirmation
    )


@pytest.mark.parametrize("change", ["disabled", "new_project", "revision"])
def test_marking_rechecks_member_and_projects_even_without_live_roles(
    member: Database, change: str
) -> None:
    if change == "revision":
        with member.write() as conn:
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
            for project in ("pr_1", "pr_2"):
                conn.execute(REVISION, (project, 1, "seed1", "seed"))
    before = restriction.preview_marking(member, "pat", "ada", "ada")
    assert not before["projects"]
    with member.write() as conn:
        if change == "disabled":
            conn.execute("UPDATE users SET disabled = 1 WHERE principal_id = 'pat'")
        elif change == "new_project":
            conn.execute(
                "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
                " VALUES ('pr_3','gamma','GA','Gamma','leader','t','t')"
            )
        else:
            conn.execute(REVISION, ("pr_2", 2, "edit", "save"))
    with pytest.raises(ApiError) as error:
        _mark(member, before["hash"])
    assert (error.value.status, error.value.code) == (409, "stale")
    assert not access.is_restricted(member, "pat")
    assert not member.query("SELECT 1 FROM restriction_events")
    assert not member.query("SELECT 1 FROM events")
    assert not member.query("SELECT 1 FROM audit_entries")
    after = restriction.preview_marking(member, "pat", "ada", "ada")
    assert not after["projects"] and _mark(member, after["hash"])["seq"] == 1


def test_disabling_the_requester_invalidates_conversion(requester: Database) -> None:
    _seed(requester)
    before = _preview(requester, CHOSEN)
    with requester.write() as conn:
        conn.execute("UPDATE users SET disabled = 1 WHERE principal_id = 'pat'")
    with pytest.raises(ApiError) as error:
        _convert(requester, CHOSEN, before["hash"])
    assert (error.value.status, error.value.code) == (409, "stale")
    _unchanged(requester)
    assert _convert(requester, CHOSEN, _preview(requester, CHOSEN)["hash"])["seq"] == 2


@pytest.mark.parametrize("ended", [False, True])
def test_conversion_never_restores_a_surviving_ordinary_grant(
    member: Database, ended: bool
) -> None:
    with member.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        for project in ("pr_1", "pr_2"):
            conn.execute(REVISION, (project, 1, "seed1", "seed"))
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','pat','viewer','admin',1,NULL)")
        if ended:
            conn.execute(REVISION, ("pr_1", 2, "mark", "marking"))
            conn.execute("UPDATE project_roles SET to_rev = 2 WHERE principal_id = 'pat'")
    _restrict(member)
    if ended:
        assert _convert(member, (), _preview(member, ())["hash"])["seq"] == 2
        assert not access.live_roles(member, "pr_1")
        return
    with pytest.raises(ApiError) as preview:
        _preview(member, ())
    assert (preview.value.status, preview.value.code) == (409, "conflict")
    with pytest.raises(ApiError) as confirmation:
        _convert(member, (), "obsolete")
    assert (confirmation.value.status, confirmation.value.code) == (409, "conflict")
    assert access.is_restricted(member, "pat") and access.restriction_seq(member, "pat") == 1
    assert access.live_roles(member, "pr_1") == [access.RoleRow("pat", "viewer", "admin", 1)]
    assert not member.query("SELECT 1 FROM project_access_revisions WHERE revision > 1")
    assert not member.query("SELECT 1 FROM events")
    assert not member.query("SELECT 1 FROM audit_entries")
