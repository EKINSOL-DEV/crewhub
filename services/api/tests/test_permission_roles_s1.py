"""CL-853 S1: the generated transition table and the role evaluator of §2.1. In memory."""

from pathlib import Path

import pytest

from crewhub_loops.api.main import create_app
from crewhub_loops.auth import permission_check, permission_roles
from crewhub_loops.auth import permission_transitions as transitions
from crewhub_loops.auth.permission_roles import CONTRIBUTOR, TRIAGER
from crewhub_loops.settings import Settings


def test_every_accepted_move_maps_to_an_action_and_removing_any_mapping_is_caught() -> None:
    edges, problems = transitions.generate()
    assert problems == []
    assert {e.id for e in edges} >= {"move:done>done:rejected:rejected:new", "create:done"}
    for key in transitions.MOVES:  # the bite, for every mapping
        fewer = {k: v for k, v in transitions.MOVES.items() if k != key}
        assert any("maps to no action" in p for p in transitions.generate(fewer)[1]), key
    # a NEW resolution value is never read as plain: it is named, and its moves map to nothing
    planted = transitions.generate(contract=("rejected", "duplicate"))[1]
    assert "the resolution value 'duplicate' is not supported: map it" in planted
    assert any("duplicate" in p and "maps to no action" in p for p in planted)
    for synthetic in ("null", "omitted"):  # a real value named like a synthetic request is new too
        named = transitions.generate(contract=("rejected", synthetic))[1]
        assert f"the resolution value {synthetic!r} is not supported: map it" in named
    gone = transitions.generate(contract=())[1]
    assert "the supported resolution value 'rejected' is gone from the contract" in gone
    # an empty creation is no mapping
    empty = transitions.generate(creations={**transitions.CREATIONS, "done": ()})[1]
    assert empty == ["creating in done maps to no action"]


def test_the_app_does_not_start_with_an_unmapped_move(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delitem(transitions.MOVES, ("done", "done", transitions.NEW_REASON))
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=Path(__file__).resolve().parents[3] / "config", watchdog_mode="off",
    )  # fmt: skip
    with pytest.raises(RuntimeError, match="the transition table is incomplete"):
        create_app(settings)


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
    # an `O` of a role kind: the same (the author condition decides only with a role holding it)
    assert decide("comment.edit_own", ("agent",), lambda k: none).outcome == "deny"
    assert decide("comment.edit_own", ("agent",), lambda k: (CONTRIBUTOR,)).outcome == "conditional"
    # a `-` stays a deny whatever the roles
    assert decide("intake.admit", ("agent",), lambda k: permission_roles.ROLES).outcome == "deny"


def test_the_boot_contract_names_a_positive_letter_no_role_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert permission_check.boot_contract_problems() == []
    without = tuple(r for r in permission_roles.ROLES if r is not permission_roles.LEAD_TRIAGE)
    monkeypatch.setattr(permission_roles, "ROLES", without)
    assert any("intake.lead_delivery" in p for p in permission_check.boot_contract_problems())
