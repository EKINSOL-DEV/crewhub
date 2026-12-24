"""Taking away always succeeds, also when it is about an archived project."""

import json
from collections.abc import Callable

import pytest
from crewhub import paused_said

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.owner_requests import AgentRemovePayload
from crewhub_loops.domain import (
    agent_admin,
    agents,
    owner_requests,
    project_access,
    projects,
    restriction,
)
from crewhub_loops.domain.agents import remove_agent
from crewhub_loops.domain.tx import write_tx
from test_standing_roles import OWNER, World
from test_standing_roles import world as world


@pytest.fixture(params=["before the roles", "with roles"])
def archived(world: World, request: pytest.FixtureRequest) -> World:
    """`plain`, a member, `trusted`, with a right, and `pat`, a person: then alpha is archived."""
    if request.param == "with roles":
        world.seed()
    world.agent("plain")
    world.member("plain", True)
    world.agent("trusted")
    world.right("trusted", "pr_1")
    world.person("pat")
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't' WHERE id = 'pr_1'")
    return world


def test_a_right_is_revoked(archived: World) -> None:
    archived.no_right("trusted")
    assert not archived.db.query("SELECT 1 FROM agent_rights WHERE revoked_at IS NULL")


def test_a_membership_is_ended_and_does_not_come_back(archived: World) -> None:
    with archived.db.write() as conn:
        conn.execute("UPDATE projects SET lead_id = 'trusted' WHERE id = 'pr_1'")
        conn.execute(
            "INSERT INTO tickets (id, project_id, number, key, title, kind, status, assignee_id,"
            " created_by, created_at, updated_at, status_changed_at) VALUES ('t_1', 'pr_1', 1, 'ALP-1', 'T', 'task',"
            " 'in_progress', 'plain', 'ada', 't', 't', 't')"
        )
    archived.member("plain", False)
    ticket = archived.db.query_one("SELECT assignee_id FROM tickets WHERE id = 't_1'")
    assert ticket is not None and ticket["assignee_id"] == "trusted"
    assert not archived.db.query("SELECT 1 FROM deliveries")  # an archived project wakes nobody
    row = archived.db.query_one(
        "SELECT actor_id, target_id, evidence FROM audit_entries WHERE action='membership.remove'"
    )
    assert row is not None and (row["actor_id"], row["target_id"]) == ("ada", "plain")
    assert json.loads(row["evidence"])["projectSlug"] == "alpha"
    _open_again(archived)
    assert _belongs(archived, "plain")[:2] == (False, False)
    roles = project_access.live_roles(archived.db, "pr_1")  # with roles on, everybody may read
    assert {role.role for role in roles if role.principal_id == "plain"} <= {"viewer"}


def test_an_admin_sees_the_membership_that_is_left(archived: World) -> None:
    seen = agents.agent_extras(archived.db, with_rights=True)["plain"]
    assert [p.slug for p in seen.member_archived or []] == ["alpha"] and not seen.member
    assert agents.agent_extras(archived.db, with_rights=False)["plain"].member_archived is None


def test_nothing_is_given_in_an_archived_project(archived: World) -> None:
    """A membership, a right, a lead."""
    archived.agent("other")
    before = _belongs(archived, "other")  # with roles on, every new agent may read
    row = archived.db.query_one("SELECT revision, lead_id FROM projects WHERE id = 'pr_1'")
    assert row is not None
    gives: list[Callable[[], object]] = [
        lambda: archived.member("other", True),
        lambda: archived.right("other", "pr_1"),
        lambda: projects.update_project(
            archived.db, None, "alpha", actor_id="ada", owner_user_id="ada",
            revision=row["revision"], lead_id="other", authorization=OWNER,
        ),
    ]  # fmt: skip
    for give in gives:
        with pytest.raises(ApiError) as refused:
            give()
        assert refused.value.code == "project_archived"
    assert _belongs(archived, "other") == before
    assert before[:2] == (False, False)


def test_an_account_is_restricted(archived: World) -> None:
    db, ada = archived.db, OWNER.id
    shown = restriction.preview_marking(db, "pat", ada, ada)
    restriction.mark(db, None, "pat", actor_id=ada, owner_user_id=ada, expected_hash=shown["hash"])
    assert project_access.is_restricted(db, "pat")


def test_an_agent_is_switched_off(archived: World) -> None:
    agent_admin.patch_agent(
        archived.db,
        None,
        actor_id="ada",
        owner_user_id="ada",
        name="plain",
        changes={"disabled": True},
        revision=archived.revision("plain"),
        authorization=OWNER,
    )
    row = archived.db.query_one("SELECT disabled FROM agents WHERE principal_id = 'plain'")
    assert row is not None and row["disabled"] == 1


def test_an_agent_is_removed(archived: World) -> None:
    remove_agent(archived.db, None, actor=OWNER, name="plain")
    assert not archived.db.query("SELECT 1 FROM agents WHERE principal_id = 'plain'")


def _open_again(world: World) -> None:
    row = world.db.query_one("SELECT revision FROM projects WHERE slug = 'alpha'")
    assert row is not None
    projects.restore_project(
        world.db, None, "alpha", actor_id="ada", revision=row["revision"], authorization=OWNER
    )


def _belongs(world: World, name: str) -> tuple[bool, bool, bool]:
    """Its membership, a live right, and a live role in alpha."""
    member = "SELECT 1 FROM agent_projects WHERE agent_id = ?"
    right = "SELECT 1 FROM agent_rights WHERE agent_id = ? AND revoked_at IS NULL"
    roles = project_access.live_roles(world.db, "pr_1")
    return (
        bool(world.db.query(member, (name,))),
        bool(world.db.query(right, (name,))),
        name in {role.principal_id for role in roles},
    )


def test_a_removed_agent_is_nothing_when_the_project_is_opened_again(archived: World) -> None:
    remove_agent(archived.db, None, actor=OWNER, name="plain")
    row = archived.db.query_one("SELECT evidence FROM audit_entries WHERE action = 'agents.remove'")
    assert row is not None and json.loads(row["evidence"])["endedMemberships"] == ["alpha"]
    _open_again(archived)
    assert _belongs(archived, "plain") == (False, False, False)
    archived.agent("plain")  # also not a member when a new agent takes the name
    assert _belongs(archived, "plain")[:2] == (False, False)


def test_an_agent_with_a_right_keeps_everything_until_it_is_taken(archived: World) -> None:
    """A right is never deleted, so its agent is switched off and not removed. The refusal leaves
    nothing half; a right that is revoked does not come back with the project."""
    with archived.db.write() as conn:
        conn.execute("INSERT INTO agent_projects VALUES ('trusted', 'pr_1', 'ada', 't')")
    before = _belongs(archived, "trusted")
    assert before[:2] == (True, True)
    with pytest.raises(ApiError, match="switch it off instead; nothing was removed"):
        remove_agent(archived.db, None, actor=OWNER, name="trusted")
    assert _belongs(archived, "trusted") == before
    archived.no_right("trusted")
    _open_again(archived)
    assert _belongs(archived, "trusted")[:2] == (True, False)


def test_the_owners_card_names_the_archived_projects_and_holds_for_them_only(
    world: World,
) -> None:
    world.agent("plain")
    world.member("plain", True)
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't' WHERE id = 'pr_1'")
    with write_tx(world.db) as tx:
        wanted = AgentRemovePayload(name="plain")
        target, expect, card = owner_requests._agent_remove_prepare(tx, wanted)
        ends = "Its membership of the project alpha ends too"
        assert any(line.startswith(ends) for line in card["warnings"])
        row = {"target": target, "expect": json.dumps(expect)}
        assert not owner_requests._agent_stale(tx, row)  # type: ignore[arg-type]
        tx.execute("UPDATE projects SET archived_at = NULL WHERE id = 'pr_1'")
        assert owner_requests._agent_stale(tx, row)  # type: ignore[arg-type]
        with pytest.raises(ApiError, match="member of alpha"):
            owner_requests._agent_remove_run(tx, row, "ada")  # type: ignore[arg-type]


def test_a_card_that_does_not_name_an_ending_membership_lapses(archived: World) -> None:
    """A card of before it was named. A request for a key or a lane never names one: it stays."""
    with write_tx(archived.db) as tx:
        _, expect, _ = owner_requests._agent_remove_prepare(tx, AgentRemovePayload(name="plain"))
        del expect["memberships"]
        row = {"target": "plain", "expect": json.dumps(expect)}
        assert owner_requests._agent_stale(tx, row)  # type: ignore[arg-type]
        row["expect"] = json.dumps({"agentStamp": expect["agentStamp"]})
        assert not owner_requests._agent_stale(tx, row)  # type: ignore[arg-type]


def test_the_command_says_where_a_membership_ended() -> None:
    said = paused_said({"endedMemberships": ["alpha", "beta"]})
    assert said == "its membership ended in: alpha, beta; "
    assert paused_said({}) == ""


def test_a_member_of_a_live_project_is_not_removed(world: World) -> None:
    world.agent("plain")
    world.member("plain", True)
    with pytest.raises(ApiError, match="member of alpha: remove it from the project first"):
        remove_agent(world.db, None, actor=OWNER, name="plain")
    assert world.db.query("SELECT 1 FROM agent_projects WHERE agent_id = 'plain'")
