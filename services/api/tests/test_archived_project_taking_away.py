"""Taking away always succeeds, also when it is about an archived project."""

import json

import pytest
from crewhub import paused_said

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.owner_requests import AgentRemovePayload
from crewhub_loops.domain import agent_admin, owner_requests, project_access, projects, restriction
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
    with pytest.raises(ApiError, match="disable it instead; nothing was removed"):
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
