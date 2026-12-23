"""CL-917 F1: another lead and a membership write their roles in the same transaction."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agents, delegations, project_access_seed, projects
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.held_roles import held_roles
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings

LEAD = {"contributor", "planner", "lead_agent"}
MEMBER = {"contributor", "kept_agent_work"}
SEED = "INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')"


@pytest.fixture
def db(project_db: Database) -> Database:
    """`pr_1`, led by `leader`; `mate` is an agent outside it."""
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('mate','agent','x','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('mate','s','lead')"
        )
    return project_db


def _seed(db: Database) -> None:
    with db.write() as conn:
        conn.execute(SEED)
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',1,'seed1','seed','ada','t')"
        )
        for who, roles in (("leader", LEAD), ("mate", {"viewer"})):
            for role in roles:
                conn.execute(
                    "INSERT INTO project_roles VALUES ('pr_1',?,?,'legacy',1,NULL)", (who, role)
                )


def _by_hand(db: Database, who: str) -> None:
    """A role from an admin's own save, which is a revision too."""
    revision = len(access.revisions(db, "pr_1")) + 1
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',?,'hand','save','ada','t')",
            (revision,),
        )
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1',?,'triager','admin',?,NULL)", (who, revision)
        )


def _lead(db: Database, who: str) -> None:
    slug = db.query_one("SELECT slug FROM projects WHERE id='pr_1'")
    assert slug is not None
    projects.update_project(db, Bus(), slug["slug"], actor_id="ada", lead_id=who)


def _member(db: Database, who: str, member: bool) -> None:
    slug = db.query_one("SELECT slug FROM projects WHERE id='pr_1'")
    assert slug is not None
    agents.set_membership(
        db, Bus(), who, slug["slug"], member=member, actor_id="ada", owner_user_id="ada"
    )


def _stored(db: Database, who: str) -> set[str]:
    return {r.role for r in access.live_roles(db, "pr_1") if r.principal_id == who}


def _counts(db: Database, who: str) -> set[str]:
    with db.reading() as window:
        return {role.id for role in held_roles(window, who, "pr_1")}


def _same(db: Database, who: str, roles: set[str]) -> None:
    """What is stored is what counts, so nothing is left over and nothing is missing."""
    assert _stored(db, who) == _counts(db, who) == roles


def _break(db: Database, when: str) -> None:
    with db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER broken BEFORE {when} BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )


def test_the_roles_follow_the_lead_and_the_membership(db: Database) -> None:
    _seed(db)
    _by_hand(db, "leader")
    _member(db, "mate", True)
    _same(db, "mate", MEMBER)
    _member(db, "leader", True)
    _lead(db, "mate")
    _same(db, "mate", LEAD)
    _same(db, "leader", MEMBER | {"triager"})  # still a member: the hand-given role stays
    _lead(db, "leader")
    _member(db, "leader", False)
    _same(db, "leader", LEAD | {"triager"})  # still the lead: it stays
    _same(db, "mate", MEMBER)
    _lead(db, "mate")
    _same(db, "leader", {"viewer"})  # neither: it ends
    before = len(access.revisions(db, "pr_1"))
    _member(db, "mate", False)  # the lead's own roles do not depend on it
    _lead(db, "mate")
    assert len(access.revisions(db, "pr_1")) == before


@pytest.mark.parametrize("seed", ["", SEED])
def test_a_project_without_a_first_revision_changes_as_before(db: Database, seed: str) -> None:
    if seed:
        with db.write() as conn:
            conn.execute(seed)
    _member(db, "mate", True)
    _lead(db, "mate")
    _member(db, "mate", False)
    assert not access.revisions(db, "pr_1") and not access.live_roles(db, "pr_1")
    assert not db.query("SELECT 1 FROM events WHERE type='project-access.revised'")


def test_giving_access_without_its_roles_does_not_go_through(db: Database) -> None:
    _seed(db)
    _break(db, "INSERT ON project_roles WHEN NEW.principal_id='mate'")
    for change in (lambda: _member(db, "mate", True), lambda: _lead(db, "mate")):
        with pytest.raises((sqlite3.Error, ApiError)):
            change()
    assert not db.query("SELECT 1 FROM agent_projects")
    _same(db, "leader", LEAD)
    _same(db, "mate", {"viewer"})
    assert len(access.revisions(db, "pr_1")) == 1


@pytest.mark.parametrize("even_ending_fails", [False, True])
def test_a_fault_in_the_roles_never_stops_taking_access_away(
    db: Database, even_ending_fails: bool
) -> None:
    _seed(db)
    _member(db, "mate", True)
    _member(db, "leader", True)
    _by_hand(db, "mate")
    # Ending works by an UPDATE, giving back `viewer` or `contributor` by an INSERT.
    _break(
        db,
        "UPDATE ON project_roles WHEN OLD.principal_id IN ('mate','leader')"
        if even_ending_fails
        else "INSERT ON project_roles WHEN NEW.principal_id='mate' AND NEW.role='viewer'",
    )
    _member(db, "mate", False)
    assert db.query("SELECT agent_id FROM agent_projects WHERE agent_id='mate'") == []
    assert _stored(db, "mate") == (MEMBER | {"triager"} if even_ending_fails else set())
    assert not _counts(db, "mate")  # what is left gives nothing
    # Seed, member and by hand; then the ending, whole or not at all.
    assert len(access.revisions(db, "pr_1")) == (3 if even_ending_fails else 4)


@pytest.mark.parametrize("even_ending_fails", [False, True])
def test_a_fault_in_the_old_leads_roles_never_stops_another_lead(
    db: Database, even_ending_fails: bool
) -> None:
    _seed(db)
    _break(
        db,
        "UPDATE ON project_roles WHEN OLD.principal_id='leader'"
        if even_ending_fails
        else "INSERT ON project_roles WHEN NEW.principal_id='leader'",
    )
    _lead(db, "mate")
    _same(db, "mate", LEAD)
    assert _stored(db, "leader") == (LEAD if even_ending_fails else set())
    assert not _counts(db, "leader")


@pytest.mark.parametrize("back_as", ["member", "lead"])
def test_a_role_given_by_hand_that_could_not_be_ended_does_not_come_back(
    db: Database, back_as: str
) -> None:
    _seed(db)
    _member(db, "mate", True)
    _by_hand(db, "mate")
    _break(db, "UPDATE ON project_roles WHEN OLD.principal_id='mate'")
    _member(db, "mate", False)
    assert "triager" in _stored(db, "mate")
    give = _member if back_as == "member" else lambda db, who, _: _lead(db, who)
    with pytest.raises((sqlite3.Error, ApiError)):  # not given while it still cannot be ended
        give(db, "mate", True)
    with db.write() as conn:
        conn.execute("DROP TRIGGER broken")
    give(db, "mate", True)
    _same(db, "mate", MEMBER if back_as == "member" else LEAD)


def test_an_operator_keeps_a_role_given_by_hand_without_a_membership(db: Database) -> None:
    _seed(db)
    with db.write() as conn:
        conn.execute("UPDATE agents SET is_operator=1 WHERE principal_id='mate'")
    _member(db, "mate", True)
    _by_hand(db, "mate")
    _member(db, "mate", False)
    _same(db, "mate", LEAD | {"triager"})


@pytest.mark.parametrize("change", ["member", "no member", "lead"])
def test_a_confirmed_request_leaves_the_same_audit_after_a_seed(change: str) -> None:
    """The revision's event carries the confirmation and never takes the place of the audit row."""
    plain, seeded = confirmed(change, seed=False), confirmed(change, seed=True)
    assert plain.audit == seeded.audit and len(plain.audit) == 2
    assert not plain.revised
    assert seeded.revised and set(seeded.revised) == {(asked.OWNER, True)}
    wanted = {"member": MEMBER, "no member": {"viewer"}, "lead": LEAD}[change]
    assert seeded.mate == wanted


def through(db: Database, function: Callable[..., Any], **more: Any) -> tuple[str, list[Any]]:
    """The lead asks, the owner confirms, the lead's call goes through: the id of the confirmation
    and its audit rows, without what differs between two installations."""

    def call() -> None:
        function(**asked.standard(function, db, asked.ASK, asked.ASK.id, **more))

    with pytest.raises(ApiError) as waiting:
        call()
    assert waiting.value.code == "confirmation_required"
    ident = waiting.value.detail["delegationId"]  # type: ignore[index]
    with write_tx(db) as tx:
        delegations.confirm(tx, ident, asked.OWNER_P, asked.OWNER)
    call()
    audit = []
    for row in db.query("SELECT * FROM audit_entries WHERE delegation_id=? ORDER BY id", (ident,)):
        said = json.loads(row["evidence"])
        audit.append((row["action"], row["outcome"], sorted(said), said.get("changed")))
    return ident, audit


@dataclass
class Confirmed:
    audit: list[Any]
    revised: list[tuple[str, bool]]
    mate: set[str]


def confirmed(change: str, *, seed: bool) -> Confirmed:
    with closing(asked.world()) as db:
        if seed:
            app = AppState(Settings.model_construct(owner_user_id=asked.OWNER), db, Bus())
            page = preview_page(app, asked.OWNER_P, PermissionPreviewRequest())
            project_access_seed.seed(app, asked.OWNER_P, expected_version=page.version)
        pid = asked.project(db)["id"]
        with write_tx(db) as tx:
            create_agent_rows(
                tx, actor_id=asked.OWNER, name="mate", display_name="M", herdr_session="s"
            )
        member = {"name": "mate", "slug": "alpha"}
        if change == "no member":
            asked.as_owner(db, agents.set_membership, **member, member=True)
        function, more = {
            "member": (agents.set_membership, {**member, "member": True}),
            "no member": (agents.set_membership, {**member, "member": False}),
            "lead": (
                projects.update_project,
                {"slug": "alpha", "lead_id": "mate", "name": "Alpha 2", "revision": 1},
            ),
        }[change]

        ident, audit = through(db, function, **more)
        payloads = [
            json.loads(r["payload"])
            for r in db.query("SELECT payload FROM events WHERE type='project-access.revised'")
        ]
        revised = [
            (p["onBehalfOf"], p["delegationId"] == ident) for p in payloads if "onBehalfOf" in p
        ]
        roles = {r.role for r in access.live_roles(db, pid) if r.principal_id == "mate"}
        return Confirmed(audit, revised, roles)
