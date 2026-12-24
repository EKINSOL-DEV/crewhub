"""Fictional post-change snapshots for legacy agent role compatibility."""

from dataclasses import replace

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.project_access import RoleRow
from crewhub_loops.domain.project_access_compat import AgentCompatPlan, plan_agent_compat
from crewhub_loops.domain.project_access_preview import Project, Standing, preview

AGENT = Principal("worker", "agent", "", "key", agent_role="lead")
MEMBER = Standing(AGENT, enabled=True, member=True, admin_right=False)
OUTSIDE = replace(MEMBER, member=False)
LEAD = replace(OUTSIDE, principal=replace(AGENT, id="designated"))
CONTRIBUTOR = RoleRow("worker", "contributor", "legacy", 1)
RIGHT = RoleRow("worker", "project_admin", "legacy", 2)
TEAM = Project("alpha", False, "designated", (LEAD, MEMBER), (CONTRIBUTOR,))


def _work(revision: int) -> tuple[RoleRow, ...]:
    """What a member agent or a router holds."""
    roles = ("contributor", "kept_agent_work")
    return tuple(RoleRow("worker", role, "legacy", revision) for role in roles)


def test_leaving_and_rejoining_replace_the_legacy_role_once_and_keep_other_sources() -> None:
    other = (
        RIGHT,
        RoleRow("worker", "contributor", "admin", 3),
        RoleRow("designated", "contributor", "legacy", 1),
        RoleRow("designated", "lead_triage", "auto", 2),
    )
    left = replace(
        TEAM, standings=(LEAD, replace(OUTSIDE, admin_right=True)), live_roles=(*other, CONTRIBUTOR)
    )
    loss = plan_agent_compat("seeded", left, revision=5, agent_id="worker")
    viewer = RoleRow("worker", "viewer", "legacy", 6)
    assert loss == AgentCompatPlan("alpha", "worker", 5, ending=(CONTRIBUTOR,), granting=(viewer,))
    assert loss.next_revision == 6 and left.live_roles == (*other, CONTRIBUTOR)
    settled = replace(left, live_roles=(*other, viewer))
    unchanged = plan_agent_compat("seeded", settled, revision=6, agent_id="worker")
    assert unchanged == AgentCompatPlan("alpha", "worker", 6)
    assert unchanged.next_revision is None
    # The independent explicit grant still contributes to the union.
    worker = preview("active", (settled,), owner_id=None)[0].principals[1]
    assert next(a.current for a in worker.actions if a.id == "ticket.create") == "allow"
    back = replace(settled, standings=(LEAD, replace(MEMBER, admin_right=True)))
    returned = plan_agent_compat("active", back, revision=8, agent_id="worker")
    assert returned == AgentCompatPlan("alpha", "worker", 8, ending=(viewer,), granting=_work(9))


def test_an_outsider_gets_no_work_and_an_independent_right_is_local_to_its_snapshot() -> None:
    left = replace(TEAM, standings=(LEAD, OUTSIDE), live_roles=(CONTRIBUTOR, RIGHT))
    other = replace(
        left, project_id="beta", standings=(LEAD, replace(OUTSIDE, admin_right=True)), live_roles=()
    )
    first = plan_agent_compat("seeded", left, revision=3, agent_id="worker")
    assert first.ending == (CONTRIBUTOR, RIGHT)
    assert first.granting == (RoleRow("worker", "viewer", "legacy", 4),)
    second = plan_agent_compat("seeded", other, revision=10, agent_id="worker")
    assert second == AgentCompatPlan(
        "beta",
        "worker",
        10,
        granting=(replace(RIGHT, from_rev=11), RoleRow("worker", "viewer", "legacy", 11)),
    )
    assert first == plan_agent_compat("seeded", left, revision=3, agent_id="worker")
    delegated = replace(
        other, standings=(LEAD, replace(OUTSIDE, admin_right=True, installation_lead=True))
    )
    assert plan_agent_compat("seeded", delegated, revision=10, agent_id="worker").granting == (
        RoleRow("worker", "viewer", "legacy", 11),
    )


def test_lead_and_operator_support_the_same_rows_until_both_facts_end() -> None:
    operator = replace(OUTSIDE, principal=replace(AGENT, operator=True))
    both = replace(TEAM, lead_id="worker", standings=(LEAD, operator))
    plan = plan_agent_compat("seeded", both, revision=1, agent_id="worker")
    assert not plan.ending
    assert plan.granting == (
        RoleRow("worker", "lead_agent", "legacy", 2),
        RoleRow("worker", "planner", "legacy", 2),
    )
    live = (CONTRIBUTOR, *plan.granting)
    for lead, actor in (("designated", operator), ("worker", OUTSIDE)):
        one = replace(TEAM, standings=(LEAD, actor), lead_id=lead, live_roles=live)
        assert plan_agent_compat("seeded", one, revision=2, agent_id="worker").next_revision is None
    neither = replace(TEAM, live_roles=live)
    loss = plan_agent_compat("seeded", neither, revision=2, agent_id="worker")
    assert loss.ending == plan.granting and loss.granting == _work(3)[1:]


@pytest.mark.parametrize(("archived", "enabled"), [(True, True), (False, False)])
def test_stored_mapping_never_reactivates_a_disabled_agent_or_an_archived_project(
    archived: bool, enabled: bool
) -> None:
    actor = replace(MEMBER, enabled=enabled)
    team = replace(TEAM, standings=(LEAD, actor), archived=archived, live_roles=())
    plan = plan_agent_compat("seeded", team, revision=2, agent_id="worker")
    assert plan.granting == _work(3)
    after = replace(team, live_roles=plan.granting)
    worker = preview("active", (after,), owner_id=None)[0].principals[1]
    assert next(a.current for a in worker.actions if a.id == "ticket.create") == "deny"
    if not actor.enabled:
        assert all(a.current == "deny" for a in worker.actions)


@pytest.mark.parametrize(
    "principal",
    [
        replace(AGENT, agent_role="probe"),
        replace(AGENT, viewer=True),
        replace(AGENT, reader=True),
        replace(AGENT, builder_reader=True),
    ],
)
def test_read_only_and_service_kinds_cannot_keep_legacy_work(principal: Principal) -> None:
    team = replace(TEAM, standings=(LEAD, replace(MEMBER, principal=principal, admin_right=True)))
    assert plan_agent_compat("seeded", team, revision=1, agent_id="worker") == AgentCompatPlan(
        "alpha", "worker", 1, ending=(CONTRIBUTOR,)
    )


def test_router_mapping_works_even_without_a_membership_but_no_seed_means_no_plan() -> None:
    router = replace(OUTSIDE, principal=replace(AGENT, agent_role="router"))
    team = replace(TEAM, standings=(LEAD, router), live_roles=())
    assert plan_agent_compat("unseeded", team, revision=None, agent_id="worker") == AgentCompatPlan(
        "alpha", "worker", None
    )
    plan = plan_agent_compat("seeded", team, revision=4, agent_id="worker")
    assert plan.granting == _work(5)


@pytest.mark.parametrize(
    "team",
    [
        replace(TEAM, live_roles=None),
        replace(TEAM, live_roles=(CONTRIBUTOR, replace(CONTRIBUTOR, from_rev=2))),
        replace(TEAM, live_roles=(replace(CONTRIBUTOR, role="lead_triage"),)),
        replace(TEAM, live_roles=(replace(CONTRIBUTOR, from_rev=3),)),
        replace(TEAM, live_roles=(replace(CONTRIBUTOR, from_rev=0),)),
        replace(TEAM, standings=(LEAD,)),
        replace(TEAM, standings=(MEMBER,)),
        replace(TEAM, lead_id=None),
        replace(TEAM, standings=(LEAD, MEMBER, MEMBER)),
        replace(
            TEAM, standings=(LEAD, replace(MEMBER, principal=replace(AGENT, key_scope="admin")))
        ),
        replace(
            TEAM,
            standings=(
                LEAD,
                replace(
                    MEMBER, principal=Principal("worker", "user", "", "session", role="member")
                ),
            ),
        ),
        replace(TEAM, proposal=()),
    ],
)
def test_incomplete_or_inconsistent_facts_must_not_erase_roles(team: Project) -> None:
    with pytest.raises(ValueError):
        plan_agent_compat("seeded", team, revision=2, agent_id="worker")


def test_revision_must_match_seed_state() -> None:
    with pytest.raises(ValueError):
        plan_agent_compat("seeded", TEAM, revision=None, agent_id="worker")
    with pytest.raises(ValueError):
        plan_agent_compat("unseeded", TEAM, revision=None, agent_id="worker")
    with pytest.raises(ValueError):
        plan_agent_compat("unseeded", replace(TEAM, live_roles=()), revision=1, agent_id="worker")
