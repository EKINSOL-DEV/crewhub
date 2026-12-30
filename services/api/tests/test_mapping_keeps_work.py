"""CL-853: nobody loses or gains anything when the first project roles are written.

One world with every kind of account the code tells apart. The one group that would lose something,
an agent that is neither a member nor the lead, is named here and nowhere hidden. With the write
boundary on it loses nothing by the roles: the boundary refuses it already (`domain/let_in.py`)."""

import json
from contextlib import closing
from dataclasses import replace

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_roles import KEPT_AGENT_WORK
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access, rights
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.project_access_preview import _WORK
from crewhub_loops.domain.project_access_standing import Report, owner_snapshot
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from first_filling import seed

OWNER = Principal("ada", "user", "", "session", role="admin")
# name -> (columns of `agents`, leads a project of its own, member of `pr_1`, right to administer)
AGENTS: dict[str, tuple[dict[str, object], bool, bool, bool]] = {
    "main-lead": ({"is_crewhub_lead": 1}, True, False, True),
    "lead-right": ({}, True, False, True),
    "lead-member": ({}, True, True, False),
    "lead-off": ({"disabled": 1}, True, False, False),
    "lead-operator": ({"is_operator": 1}, True, False, False),
    "lead-router": ({"role": "router"}, True, False, False),
    "member": ({}, False, True, False),
    "member-right": ({}, False, True, True),
    "member-off": ({"disabled": 1}, False, True, False),
    "member-external": ({"external": 1}, False, True, False),
    "member-router": ({"role": "router"}, False, True, False),
    "operator": ({"is_operator": 1}, False, False, False),
    "operator-right": ({"is_operator": 1}, False, False, True),
    "router": ({"role": "router"}, False, False, False),
    "reads": ({"external": 1, "reader": 1}, False, False, False),
    "probe": ({"role": "probe"}, False, False, False),
    "outside": ({}, False, False, False),
    "outside-right": ({}, False, False, True),
    "outside-external": ({"external": 1}, False, False, False),
}
PEOPLE = {
    "person": ("member", 0),
    "admin": ("admin", 0),
    "person-off": ("member", 1),
    "restricted": ("member", 0),
}


@pytest.fixture
def app(project_db: Database) -> AppState:
    with project_db.write() as conn:

        def principal(name: str, kind: str) -> None:
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?,?,'x','t')",
                (name, kind),
            )

        for name, (role, off) in PEOPLE.items():
            principal(name, "user")
            conn.execute(
                "INSERT INTO users (principal_id,role,updated_at,disabled) VALUES (?,?,'t',?)",
                (name, role, off),
            )
        conn.execute(
            "INSERT INTO restriction_events VALUES (1,'restricted','set','mark','ada','t')"
        )
        for at, (name, (columns, leads, member, right)) in enumerate(AGENTS.items()):
            principal(name, "agent")
            row = {"principal_id": name, "herdr_session": "s", "role": "lead", **columns}
            marks = ",".join("?" * len(row))
            conn.execute(
                f"INSERT INTO agents ({','.join(row)}) VALUES ({marks})", tuple(row.values())
            )
            if leads:
                conn.execute(
                    "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
                    " VALUES (?,?,?,'x',?,'t','t')",
                    (f"of-{name}", f"of-{name}", "P" + chr(65 + at), name),
                )
            if member:
                conn.execute("INSERT INTO agent_projects VALUES (?,'pr_1','ada','t')", (name,))
            if right:
                conn.execute(
                    'INSERT INTO agent_rights (id,agent_id,project_id,"right",granted_by,'
                    "granted_at) VALUES (?,?,NULL,'project_admin','ada','t')",
                    (f"right-{name}", name),
                )
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at,archived_at,"
            "archived_by) VALUES ('old','old','OL','x','leader','t','t','t','ada')"
        )
    return AppState(Settings.model_construct(owner_user_id="ada"), project_db, Bus())


def _report(app: AppState, boundary: str) -> Report:
    with app.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO global_features (key,value,updated_at,updated_by)"
            " VALUES ('agent_write_boundary',?,'t','ada')",
            (json.dumps(boundary),),
        )
    with write_tx(app.db) as tx:
        report = owner_snapshot(tx, OWNER, "ada").report(retain_agent_work=False)
    assert report.boundary_mode == boundary
    return report


def _different(report: Report) -> set[tuple[str, str]]:
    """(project, account) with any loss or gain on an action or a status change that exists."""
    return {
        (p.comparison.project_id, who.principal_id)
        for p in report.projects
        for who in p.comparison.principals
        if any(
            not (r.planned or r.new) and r.delta != "same" for r in (*who.actions, *who.transitions)
        )
    }


def _outside(app: AppState) -> set[tuple[str, str]]:
    """Agents that write, and are neither a member nor the lead of a project. One that is off and
    an archived project count too: it would miss its work the day it comes back."""
    return {
        (r["project_id"], r["agent_id"])
        for r in app.db.query(
            "SELECT p.id AS project_id, a.principal_id AS agent_id FROM projects p, agents a"
            " WHERE a.role='lead' AND a.reader=0"
            " AND a.is_operator=0 AND p.lead_id<>a.principal_id AND NOT EXISTS (SELECT 1 FROM"
            " agent_projects m WHERE m.agent_id=a.principal_id AND m.project_id=p.id)"
        )
    }


@pytest.mark.parametrize("boundary", ["off", "log", "on"])
def test_no_kind_of_account_loses_or_gains_anything(app: AppState, boundary: str) -> None:
    report = _report(app, boundary)
    seen = {who.principal_id for p in report.projects for who in p.comparison.principals}
    assert seen == {*AGENTS, *PEOPLE, "ada", "leader"}
    outside = _outside(app)
    assert {"outside", "outside-right", "outside-external"} <= {name for _, name in outside}
    # everybody else keeps exactly today's, in every mode
    assert _different(report) == (set() if boundary == "on" else outside)


def test_the_seed_goes_through_when_every_agent_that_writes_is_a_member(app: AppState) -> None:
    """First only those that work today: the seed still refuses, and says how many come later."""
    outside = _outside(app)
    later = {(project, name) for project, name in outside if project == "old" or "-off" in name}
    archived = sum(project == "old" for project, _ in later)
    for rows in (outside - later, later):
        with app.db.write() as conn:
            conn.executemany(
                "INSERT INTO agent_projects VALUES (?,?,'ada','t')",
                [(name, project) for project, name in rows],
            )
        if rows is not later:
            version = preview_page(app, OWNER, PermissionPreviewRequest()).version
            with pytest.raises(ApiError) as refused:
                seed(app, OWNER, expected_version=version)
            detail = refused.value.detail
            assert detail["changed"] == len(later)  # type: ignore[index]
            assert detail["archivedProject"] == archived  # type: ignore[index]
            assert detail["disabled"] == sum("-off" in name for _, name in later)  # type: ignore[index]
    version = preview_page(app, OWNER, PermissionPreviewRequest()).version
    seed(app, OWNER, expected_version=version)
    assert project_access.access_state(app.db) == "seeded"
    held: dict[str, set[str]] = {}
    for row in project_access.live_roles(app.db, "pr_1"):
        held.setdefault(row.principal_id, set()).add(row.role)
    assert held["member"] == held["router"] == {"contributor", "kept_agent_work"}
    assert held["leader"] == held["operator"] == {"contributor", "planner", "lead_agent"}
    assert "restricted" not in held and "project_admin" not in held["main-lead"]


def test_the_kept_work_is_the_same_eight_actions_in_the_role_and_in_the_comparison() -> None:
    assert KEPT_AGENT_WORK.actions == _WORK and len(_WORK) == 8


WRITES = (
    "features.set",
    "labels.create",
    "labels.delete",
    "labels.patch",
    "milestones.archive",
    "milestones.create",
    "milestones.patch",
    "projects.patch",
    "repos.create",
    "repos.patch",
    "repos.retire",
)


@pytest.mark.parametrize("action", WRITES)
def test_the_ordinary_key_of_the_installation_lead_is_refused_with_a_right_too(action: str) -> None:
    """The comparison says "nothing to lose" for it. These are the real functions."""
    with closing(asked.world()) as db:
        given = asked.RECIPES[action](db)
        asked.as_owner(
            db, rights.grant_right, agent_id="ops-lead", project_id=None, right="project_admin"
        )
        key = replace(asked.ASK, key_scope="agent")
        write = asked.LISTED[action]
        with pytest.raises(ApiError) as refused:
            asked.delegations_wrapped(write)(
                **asked.standard(write.function, db, key, key.id, **given)
            )
        assert refused.value.code == "admin_scope_required"
