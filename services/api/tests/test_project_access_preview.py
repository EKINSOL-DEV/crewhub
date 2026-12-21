"""Role previews use fictional standings and never apply the changes they describe."""

from dataclasses import replace

import pytest

from crewhub_loops.auth import permission_catalogue, permission_transitions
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
    ] == [(e.id, e.rule_key) for e in permission_transitions.EDGE_TABLE]
    assert rows(person)["ready"].actions == ("ticket.mark_ready",)
    assert rows(person)["intake:admit_planned"].planned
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


def test_archived_projects_and_disabled_people_remain_visible_without_new_writes() -> None:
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
    assert all(r.current == r.proposed == "deny" for r in disabled.actions)
    assert old.archived and rows(old.principals[1])["ticket.create"].proposed == "deny"
    assert rows(old.principals[1])["project.create_archive"].proposed == "allow"
    assert rows(old.principals[1])["project.reports_export"].proposed == "allow"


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
