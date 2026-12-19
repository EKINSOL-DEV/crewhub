"""CL-853 S1: the generated transition table and the role evaluator of §2.1. In memory, no app."""

import pytest

from crewhub_loops.auth import permission_check, permission_roles
from crewhub_loops.auth import permission_transitions as transitions
from crewhub_loops.auth.permission_roles import CONTRIBUTOR, TRIAGER


def test_every_accepted_move_maps_to_an_action_and_removing_any_mapping_is_caught() -> None:
    edges, problems = transitions.generate()
    assert problems == []
    assert {e.id for e in edges} >= {"move:done>done:rejected:rejected:new", "create:done"}
    for key in transitions.MOVES:  # the bite, for every mapping
        fewer = {k: v for k, v in transitions.MOVES.items() if k != key}
        assert any("maps to no action" in p for p in transitions.generate(fewer)[1]), key


def test_the_evaluator_needs_a_role_for_c_and_for_explicit_only_actions() -> None:
    none: tuple[permission_roles.Role, ...] = ()
    decide = permission_check.decide_by_roles
    # a human admin keeps its ceiling for an ordinary action, but needs a grant for explicit-only
    assert decide("ticket.create", ("admin",), lambda k: none).outcome == "allow"
    assert decide("intake.admit", ("admin",), lambda k: none).outcome == "deny"
    assert decide("intake.admit", ("admin",), lambda k: (TRIAGER,)).outcome == "conditional"
    # a `C` of a role kind: a deny without a role holding it, conditional with one
    assert decide("ticket.progress", ("agent",), lambda k: none).outcome == "deny"
    assert decide("ticket.progress", ("agent",), lambda k: (CONTRIBUTOR,)).outcome == "conditional"
    # a `-` stays a deny whatever the roles
    assert decide("intake.admit", ("agent",), lambda k: permission_roles.ROLES).outcome == "deny"


def test_the_boot_contract_names_a_positive_letter_no_role_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert permission_check.boot_contract_problems() == []
    without = tuple(r for r in permission_roles.ROLES if r is not permission_roles.LEAD_TRIAGE)
    monkeypatch.setattr(permission_roles, "ROLES", without)
    assert any("intake.lead_delivery" in p for p in permission_check.boot_contract_problems())
