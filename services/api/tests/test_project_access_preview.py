"""Role previews use fictional standings and never apply the changes they describe."""

from dataclasses import replace

import pytest

from crewhub_loops.auth import permission_catalogue, permission_roles, permission_transitions
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.project_access import RoleRow
from crewhub_loops.domain.project_access_preview import (
    Comparison,
    Grant,
    PrincipalPreview,
    Project,
    Standing,
    preview,
)

PERSON = Principal("person", "user", "", "session", role="member")
AGENT = Principal("worker", "agent", "", "key", agent_role="lead")
ADMIN = replace(PERSON, id="admin", role="admin")


def standing(p: Principal, *, member: bool = False, right: bool = False) -> Standing:
    return Standing(p, enabled=True, member=member, admin_right=right)


def project(*actors: Standing) -> Project:
    return Project("sample", False, None, actors, None)


def rows(p: PrincipalPreview) -> dict[str, Comparison]:
    return {r.id: r for r in (*p.actions, *p.transitions)}


def test_hello_follows_comment_access_for_people_only_in_each_project() -> None:
    hello = "plugin.hello.say_hello"
    comment = "comment.create"
    assert permission_catalogue.action(hello).scope == permission_catalogue.PROJECT
    for role in permission_roles.ROLES:
        assert (hello in role.actions) == (comment in role.actions), role.id
    team = project(
        standing(PERSON),
        standing(ADMIN),
        standing(AGENT, member=True),
        standing(replace(PERSON, id="restricted", restricted=True)),
        replace(standing(replace(PERSON, id="disabled")), enabled=False),
    )
    archived = replace(team, project_id="archived", archived=True)
    closed, active = preview("unseeded", (team, archived), owner_id=None, retain_agent_work=True)
    for actor in (*closed.principals, *active.principals):
        result, direct = rows(actor)[hello], rows(actor)[comment]
        # Before the first roles exist, who is off and an archived project count as if on.
        may = actor.principal_id in {"admin", "person", "disabled"}
        expected = "allow" if may else "deny"
        assert result.current == result.proposed == expected
        assert hello not in actor.retained_actions
        if actor.principal_id == AGENT.id:
            assert direct.current == direct.proposed == "allow"
        else:
            assert direct.current == direct.proposed == expected

    # When stored project roles replace the mapping, the two routes still move together.
    viewer = replace(
        project(standing(PERSON)),
        live_roles=(RoleRow("person", "viewer", "admin", 1),),
    )
    seeded = rows(preview("seeded", (viewer,), owner_id=None)[0].principals[0])
    assert seeded[hello].delta == seeded[comment].delta == "loss"
    proposal = replace(viewer, proposal=(Grant("person", "planner", "admin"),))
    changed = rows(preview("active", (proposal,), owner_id=None)[0].principals[0])
    assert changed[hello].delta == changed[comment].delta == "gain"


def test_default_mapping_keeps_each_projects_standing_and_all_transition_variants() -> None:
    worker = standing(AGENT)
    outside = replace(project(worker), project_id="other")
    inside = project(standing(PERSON), replace(worker, member=True))
    other, sample = preview("unseeded", (inside, outside), owner_id=None)
    assert (other.project_id, sample.project_id) == ("other", "sample")
    (outsider,) = other.principals
    person, member = sample.principals
    assert {g.role for g in person.proposed} == {"contributor", "planner", "reviewer"}
    assert rows(person)["ticket.quick_ask"].delta == "same"
    assert rows(member)["ticket.create"].proposed == "allow"
    assert rows(outsider)["ticket.create"].delta == "loss"
    assert rows(outsider)["project.reports_export"].current == "deny"
    assert rows(member)["project.reports_export"].proposed == "conditional"
    assert [r.id for r in person.actions] == [a.id for a in permission_catalogue.ACTIONS]
    assert [
        (r.id, r.rule_key) for r in person.transitions if r.id.startswith(("move:", "create:"))
    ] == [
        *((e.id, e.rule_key) for e in permission_transitions.EDGE_TABLE if e.id != "create:done"),
        ("create:done", "create:done"),
    ]
    assert rows(member)["create:done"].current == rows(member)["create:done"].proposed == "deny"
    assert rows(person)["ready"].actions == ("ticket.mark_ready",)
    assert rows(person)["intake:admit_planned"].new
    assert rows(person)["project.manage_access"].proposed == "deny"
    # The general reopen ceiling is conditional, but a rejected ticket always needs a person.
    assert rows(member)["ticket.reopen"].current == "conditional"
    assert rows(member)["move:done>review:rejected:omitted:same"].current == "deny"


def test_seeded_is_a_switch_preview_and_active_compares_against_the_stored_union() -> None:
    stored = (
        RoleRow("person", "contributor", "admin", 2),
        RoleRow("person", "contributor", "standard", 1),
    )
    base = replace(project(standing(PERSON)), live_roles=stored)
    seeded = preview("seeded", (base,), owner_id=None)[0].principals[0]
    assert seeded.proposed == seeded.stored and len(seeded.stored) == 2
    assert rows(seeded)["create:backlog"].delta == "same"
    assert rows(seeded)["create:planned"].delta == "loss"
    assert rows(seeded)["create:planned"].actions == ("ticket.create", "ticket.move_plan")
    candidate = replace(base, proposal=(Grant("person", "reviewer", "admin"),))
    changed = rows(preview("active", (candidate,), owner_id=None)[0].principals[0])
    assert changed["ticket.close"].delta == changed["create:done"].delta == "gain"
    assert changed["ticket.create"].delta == changed["create:backlog"].delta == "loss"
    assert changed["comment.edit_own"].current == "conditional"
    assert changed["comment.edit_own"].delta == "loss"
    empty = replace(base, proposal=())
    assert (
        rows(preview("active", (empty,), owner_id=None)[0].principals[0])["ticket.create"].delta
        == "loss"
    )


def test_lead_operator_and_membership_are_distinct_from_project_admin_rights() -> None:
    team = project(
        standing(replace(AGENT, id="both", operator=True)),
        standing(replace(AGENT, id="operator", operator=True)),
        standing(replace(AGENT, id="outside"), right=True),
    )
    both, operator, outside = preview("unseeded", (replace(team, lead_id="both"),), owner_id=None)[
        0
    ].principals
    assert both.kinds == ("designated_lead", "operator")
    assert rows(both)["ready"].proposed == "allow"
    assert rows(operator)["ready"].proposed == "deny"
    assert rows(operator)["automation.propose"].current == "deny"
    assert rows(both)["automation.propose"].proposed == "allow"
    assert len(both.proposed) == len(set(both.proposed)) == 3
    assert {g.role for g in outside.proposed} == {"viewer", "project_admin"}
    assert rows(outside)["project.configure"].proposed == "conditional"
    assert rows(outside)["project.admin_fields"].proposed == "deny"


def test_explicit_intake_never_turns_into_ordinary_access_or_an_admin_default() -> None:
    base = replace(
        project(standing(replace(PERSON, restricted=True)), standing(ADMIN)),
        live_roles=(),
        proposal=(Grant("person", "intake", "admin"),),
    )
    admin, requester = preview("active", (base,), owner_id="admin")[0].principals
    assert rows(admin)["intake.admit"].proposed == "deny"
    assert requester.kinds == ("intake_person",)
    assert rows(requester)["intake:submit"].delta == "gain"
    assert rows(requester)["intake.read_own"].proposed == "conditional"
    assert rows(requester)["ticket.create"].proposed == "deny"
    triage = replace(base, proposal=(Grant("admin", "triager", "admin"),))
    assert (
        rows(preview("active", (triage,), owner_id="admin")[0].principals[0])[
            "intake.admit"
        ].proposed
        == "conditional"
    )


@pytest.mark.parametrize("source", ["auto", "admin"])
@pytest.mark.parametrize("holder", [PERSON, ADMIN, replace(AGENT, operator=True)])
def test_lead_triage_cannot_supply_a_non_lead_with_the_shared_ask_action(
    source: str, holder: Principal
) -> None:
    base = replace(
        project(standing(holder), standing(replace(AGENT, id="designated"))),
        lead_id="designated",
        live_roles=(),
    )
    proposed = Grant(holder.id, "lead_triage", source)
    stored = RoleRow(holder.id, "lead_triage", source, 1)
    for candidate in (replace(base, proposal=(proposed,)), replace(base, live_roles=(stored,))):
        with pytest.raises(ValueError, match="designated lead"):
            preview("seeded", (candidate,), owner_id=None)


def test_lead_triage_preserves_explicit_source_and_cannot_automate_a_different_role() -> None:
    grants = tuple(Grant(AGENT.id, "lead_triage", source) for source in ("admin", "auto"))
    base = replace(project(standing(AGENT)), lead_id=AGENT.id, live_roles=(), proposal=grants)
    (lead,) = preview("active", (base,), owner_id=None)[0].principals
    assert lead.proposed == grants
    assert rows(lead)["intake.ask"].proposed == "conditional"
    assert rows(lead)["intake.admit"].proposed == "deny"
    with pytest.raises(ValueError, match="designated lead"):
        preview(
            "active",
            (replace(base, standings=(replace(standing(AGENT), external=True),)),),
            owner_id=None,
        )
    wrong_role = replace(base, proposal=(Grant(AGENT.id, "triager", "auto"),))
    with pytest.raises(ValueError, match="Only lead triage"):
        preview("active", (wrong_role,), owner_id=None)


def test_who_is_off_and_an_archived_project_count_as_on_only_before_the_first_roles() -> None:
    team = project(
        standing(ADMIN),
        standing(replace(ADMIN, id="owner")),
        replace(standing(PERSON), enabled=False),
    )
    archived = replace(team, project_id="archived", archived=True)
    old, active = preview("unseeded", (team, archived), owner_id="owner")
    admin, owner, disabled = active.principals
    assert not admin.owner and owner.owner
    assert rows(admin)["deploy.manage"].current == "deny"
    assert rows(owner)["deploy.manage"].current == "conditional"
    assert not disabled.enabled and rows(disabled)["ticket.create"].current == "allow"
    assert old.archived and rows(old.principals[1])["ticket.create"].proposed == "allow"
    assert rows(old.principals[1])["project.create_archive"].proposed == "allow"
    assert rows(old.principals[1])["project.reports_export"].proposed == "allow"
    stored = tuple(replace(p, live_roles=()) for p in (team, archived))
    old, active = preview("seeded", stored, owner_id="owner")
    assert all(r.current == r.proposed == "deny" for r in active.principals[2].actions)
    assert rows(old.principals[1])["ticket.create"].proposed == "deny"


def test_a_loss_that_shows_only_later_is_in_the_comparison_before_the_first_roles() -> None:
    """An agent that is no member keeps only Viewer. Off, or in an archived project, it would miss
    its work the day it comes back."""
    team = project(standing(AGENT))
    asleep = replace(team, standings=(replace(standing(AGENT), enabled=False),))
    lost = {
        r.id
        for r in preview("unseeded", (team,), owner_id=None)[0].principals[0].actions
        if r.delta == "loss"
    }
    assert "ticket.create" in lost
    for one in (asleep, replace(team, archived=True)):
        (view,) = preview("unseeded", (one,), owner_id=None)[0].principals
        assert {r.id for r in view.actions if r.delta == "loss"} == lost


def test_missing_or_inconsistent_facts_are_reported_instead_of_guessing_access() -> None:
    base = project(standing(PERSON))
    with pytest.raises(ValueError, match="Missing owner standing"):
        preview("unseeded", (base,), owner_id="absent")
    with pytest.raises(ValueError, match="Missing stored"):
        preview("seeded", (base,), owner_id=None)
    with pytest.raises(ValueError, match="Missing principal"):
        preview(
            "unseeded",
            (replace(base, proposal=(Grant("unknown", "viewer", "admin"),)),),
            owner_id=None,
        )
    with pytest.raises(ValueError, match="explicit-only"):
        preview(
            "unseeded",
            (replace(base, proposal=(Grant("person", "intake", "standard"),)),),
            owner_id=None,
        )
    with pytest.raises(ValueError, match="Unknown project role"):
        preview(
            "unseeded",
            (replace(base, proposal=(Grant("person", "missing", "admin"),)),),
            owner_id=None,
        )


@pytest.mark.parametrize("right", [True, False])
def test_the_mapping_preserves_existing_work_only_with_its_conditions(right: bool) -> None:
    team = replace(
        project(
            standing(replace(AGENT, id="designated"), right=right),
            standing(replace(AGENT, id="operator", operator=True), right=right),
            standing(replace(AGENT, id="router", agent_role="router"), right=right),
            standing(AGENT, member=True, right=right),
            standing(replace(AGENT, id="outside"), right=right),
        ),
        lead_id="designated",
    )
    ordinary = preview("unseeded", (team,), owner_id=None)[0]
    kept = preview("unseeded", (team,), owner_id=None, retain_agent_work=True)[0]
    assert kept.basis == "retention" and ordinary.basis == "mapping"
    for old, new in zip(ordinary.principals, kept.principals, strict=True):
        assert old.principal_id == new.principal_id and old.proposed == new.proposed
        assert not old.retained_actions
        after = rows(new)
        if new.principal_id == "outside":
            assert new == old and after["ticket.create"].delta == "loss"
            continue
        assert not new.retained_actions and rows(old) == after  # nothing is left to retain
        assert all(r.delta == "same" for r in after.values() if not (r.planned or r.new))
        assert after["ticket.reopen"].proposed == "conditional"
        assert after["move:done>review:rejected:omitted:same"].proposed == "deny"
        assert after["project.configure"].proposed == ("conditional" if right else "deny")
        assert after["milestone.admin"].current == ("conditional" if right else "deny")
        assert after["ticket.close"].proposed == "deny"
        assert after["ready"].proposed == ("allow" if new.principal_id == "designated" else "deny")
        assert after["intake:admit_planned"].proposed == "deny"
    worker = rows(kept.principals[-1])
    assert worker["card.ask"].proposed == worker["card.withdraw"].proposed == "conditional"
    assert worker["release.edit"].proposed == worker["release.publish"].proposed == "conditional"


def test_retention_does_not_assign_work_to_credential_kinds_or_bypass_explicit_policy() -> None:
    team = project(
        standing(replace(AGENT, id="key", key_scope="admin"), member=True),
        standing(replace(AGENT, id="reader", reader=True), member=True),
        standing(replace(AGENT, id="probe", agent_role="probe"), member=True),
        standing(replace(AGENT, id="build", builder_reader=True), member=True),
        standing(PERSON),
        standing(ADMIN),
        replace(standing(AGENT, member=True), enabled=False),
    )
    kept = preview("unseeded", (team,), owner_id="admin", retain_agent_work=True)[0]
    assert all(not actor.retained_actions for actor in kept.principals)
    with pytest.raises(ValueError, match="unseeded"):
        preview("seeded", (replace(team, live_roles=()),), owner_id=None, retain_agent_work=True)
    with pytest.raises(ValueError, match="proposal"):
        preview("unseeded", (replace(team, proposal=()),), owner_id=None, retain_agent_work=True)


def test_an_external_member_cannot_propose_an_automation() -> None:
    team = project(replace(standing(AGENT, member=True), external=True))
    worker = preview("unseeded", (team,), owner_id=None, retain_agent_work=True)[0].principals[0]
    assert rows(worker)["automation.propose"].current == "deny"
    assert "automation.propose" not in worker.retained_actions


def test_a_right_to_administer_gives_the_installation_lead_nothing() -> None:
    lead = replace(AGENT, operator=True)
    without = replace(standing(lead), installation_lead=True)
    with_right = replace(without, admin_right=True)
    views = [
        preview("unseeded", (project(who),), owner_id=None, retain_agent_work=True)[0].principals[0]
        for who in (without, with_right)
    ]
    first, second = views
    assert not first.admin_right and second.admin_right
    assert first.proposed == second.proposed
    assert "project_admin" not in {g.role for g in second.proposed}
    assert rows(first)["project.configure"] == rows(second)["project.configure"]
    # Its ordinary key is always refused (tried in `test_mapping_keeps_work.py`): nothing to lose.
    assert rows(second)["project.configure"].current == "deny"


def test_standing_and_explicit_grants_remain_local_to_each_project_and_snapshot() -> None:
    worker = standing(AGENT, member=True)
    also = replace(worker, principal=replace(AGENT, id="second"))
    alpha = project(also, worker)
    beta = replace(alpha, project_id="z", standings=(worker,), archived=True)
    one, two = preview("unseeded", (alpha, beta), owner_id=None)
    other, member = one.principals
    assert {g.principal_id for g in other.proposed} == {"second"}
    assert {g.principal_id for g in member.proposed} == {"worker"}
    assert rows(member)["ticket.create"].proposed == "allow"
    assert {g.principal_id for g in two.principals[0].proposed} == {"worker"}
    cleared = replace(alpha, proposal=(Grant("second", "contributor", "admin"),))
    new = preview("unseeded", (cleared,), owner_id=None)[0]
    assert rows(new.principals[0])["ticket.create"].proposed == "allow"
    assert rows(new.principals[1])["ticket.create"].proposed == "deny"
