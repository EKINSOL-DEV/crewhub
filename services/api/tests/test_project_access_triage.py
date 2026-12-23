"""Lead triage plans are computed from fictional facts without changing project access."""

from dataclasses import replace

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.project_access import RoleRow
from crewhub_loops.domain.project_access_preview import Project, Standing, preview
from crewhub_loops.domain.project_access_triage import LeadTriagePlan, plan_lead_triage

LEAD = Principal("one", "agent", "", "key", agent_role="lead")
HERE = Standing(LEAD, enabled=True, member=False, admin_right=False)
OTHER = replace(HERE, principal=replace(LEAD, id="two", operator=True))
TEAM = Project("alpha", False, "one", (HERE, OTHER), ())
AUTO = RoleRow("one", "lead_triage", "auto", 2)


def test_only_the_designated_agent_gets_a_conditional_triage_role_without_membership() -> None:
    assert plan_lead_triage(
        "unseeded", TEAM, revision=None, intake_effective=True
    ) == LeadTriagePlan("alpha", None)
    mapped = preview("unseeded", (TEAM,), owner_id=None)[0]
    assert all(g.role != "lead_triage" for p in mapped.principals for g in p.proposed)

    plan = plan_lead_triage("seeded", TEAM, revision=1, intake_effective=True)
    assert plan == LeadTriagePlan("alpha", 1, granting=(AUTO,))
    assert plan.next_revision == 2
    assert TEAM.live_roles == ()
    seeded = replace(TEAM, live_roles=plan.granting)
    unchanged = plan_lead_triage("seeded", seeded, revision=2, intake_effective=True)
    assert unchanged == LeadTriagePlan("alpha", 2)
    assert unchanged.next_revision is None
    lead, operator = preview("active", (seeded,), owner_id=None)[0].principals
    assert {r.id for r in lead.actions if r.new and r.current == "conditional"} == {
        "intake.ask",
        "intake.classify",
        "intake.escalate",
        "intake.lead_delivery",
    }
    assert all(r.current == "deny" for r in operator.actions if r.planned or r.new)


def test_lead_swap_replaces_only_the_automatic_source_in_one_revision() -> None:
    independent = (
        RoleRow("one", "lead_agent", "legacy", 1),
        RoleRow("two", "lead_triage", "admin", 3),
        RoleRow("two", "contributor", "legacy", 1),
    )
    team = replace(TEAM, lead_id="two", live_roles=(*independent, AUTO))
    plan = plan_lead_triage("seeded", team, revision=5, intake_effective=True)
    new = RoleRow("two", "lead_triage", "auto", 6)
    assert plan == LeadTriagePlan("alpha", 5, ending=(AUTO,), granting=(new,))
    assert plan.next_revision == new.from_rev
    assert team.live_roles == (*independent, AUTO)
    # A stale former lead can be retired even if the current lead already has the role.
    both = replace(team, live_roles=(*independent, AUTO, new))
    assert plan_lead_triage("active", both, revision=6, intake_effective=True) == LeadTriagePlan(
        "alpha", 6, ending=(AUTO,)
    )


@pytest.mark.parametrize(("archived", "effective"), [(True, True), (False, False), (True, False)])
def test_stop_and_restore_preserve_other_sources_and_never_revive_a_grant(
    archived: bool, effective: bool
) -> None:
    manual = replace(AUTO, source="admin")
    team = replace(TEAM, archived=archived, live_roles=(manual, AUTO))
    plan = plan_lead_triage("seeded", team, revision=4, intake_effective=effective)
    assert plan == LeadTriagePlan("alpha", 4, ending=(AUTO,))
    assert plan.next_revision == 5
    stopped = replace(team, live_roles=(manual,))
    assert plan_lead_triage(
        "seeded", stopped, revision=5, intake_effective=effective
    ) == LeadTriagePlan("alpha", 5)
    restored = replace(stopped, archived=False)
    assert plan_lead_triage(
        "seeded", restored, revision=5, intake_effective=True
    ) == LeadTriagePlan("alpha", 5, granting=(replace(AUTO, from_rev=6),))


def test_a_retired_archived_lead_needs_no_current_account_to_end_the_old_row() -> None:
    retired = replace(TEAM, archived=True, lead_id=None, standings=(), live_roles=(AUTO,))
    assert plan_lead_triage("seeded", retired, revision=3, intake_effective=True) == LeadTriagePlan(
        "alpha", 3, ending=(AUTO,)
    )


@pytest.mark.parametrize(
    "actor",
    [
        replace(HERE, enabled=False),
        replace(HERE, external=True),
        replace(HERE, principal=replace(LEAD, reader=True)),
        replace(HERE, principal=replace(LEAD, viewer=True)),
        replace(HERE, principal=replace(LEAD, builder_reader=True)),
        replace(HERE, principal=replace(LEAD, agent_role="router")),
        replace(HERE, principal=replace(LEAD, agent_role="probe")),
        replace(HERE, principal=replace(LEAD, key_scope="admin")),
        replace(HERE, principal=Principal("one", "user", "", "session", role="admin")),
        replace(
            HERE, principal=Principal("one", "user", "", "session", role="member", restricted=True)
        ),
    ],
)
def test_ineligible_holder_ends_without_falling_back_to_an_operator(actor: Standing) -> None:
    team = replace(TEAM, standings=(actor, OTHER), live_roles=(AUTO,))
    assert plan_lead_triage("seeded", team, revision=2, intake_effective=True) == LeadTriagePlan(
        "alpha", 2, ending=(AUTO,)
    )


@pytest.mark.parametrize(
    "team",
    [
        replace(TEAM, live_roles=None),
        replace(TEAM, live_roles=(AUTO, AUTO)),
        replace(TEAM, live_roles=(replace(AUTO, from_rev=0),)),
        replace(TEAM, live_roles=(replace(AUTO, from_rev=4),)),
        replace(TEAM, live_roles=(replace(AUTO, source="admin", from_rev=4),)),
        replace(TEAM, lead_id=None),
        replace(TEAM, proposal=()),
        replace(TEAM, standings=(OTHER,)),
        replace(TEAM, standings=(HERE, HERE)),
    ],
)
def test_missing_or_inconsistent_facts_do_not_plan_an_ending_or_grant(team: Project) -> None:
    with pytest.raises(ValueError):
        plan_lead_triage("seeded", team, revision=3, intake_effective=True)


def test_requires_an_explicit_effective_state_and_a_matching_seed_state() -> None:
    with pytest.raises(ValueError):
        plan_lead_triage("seeded", TEAM, revision=2, intake_effective=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        plan_lead_triage("seeded", TEAM, revision=None, intake_effective=True)
    with pytest.raises(ValueError):
        plan_lead_triage("unseeded", TEAM, revision=2, intake_effective=True)
    with pytest.raises(ValueError):
        plan_lead_triage(
            "unseeded", replace(TEAM, live_roles=(AUTO,)), revision=None, intake_effective=True
        )
