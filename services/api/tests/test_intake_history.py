"""The Intake queue is separate from the board. Decisions must still fit current facts."""

from dataclasses import replace
from typing import get_args

import pytest

from crewhub_loops.contracts.common import Status
from crewhub_loops.contracts.intake import Accepted, Declined, IntakeViewV1, Waiting
from crewhub_loops.domain.intake_history import (
    Assessment,
    Correction,
    Guardrails,
    InvalidDecisionError,
    Reviewer,
    Scope,
    admit,
)

SCOPE = Scope("one", "request", 4, 2, 1)
RULES = Guardrails("one", 2)
TRIAGER = Reviewer("a", True, False)
BOTH = Reviewer("a", True, True)
SECOND = Reviewer("b", False, True)


def classes(*names: str) -> Assessment:
    return Assessment(SCOPE, frozenset(names))


def test_a_reserved_key_is_stable_without_adding_a_board_status() -> None:
    assert get_args(Status) == ("backlog", "planned", "in_progress", "review", "done")
    for outcome in (Waiting(), Declined(), Accepted(destination="backlog")):
        row = IntakeViewV1(key="A-8", title="Request", revision=2, outcome=outcome).dump()
        assert row == {
            "version": 1,
            "key": "A-8",
            "title": "Request",
            "revision": 2,
            "outcome": outcome.dump(),
        }


def test_admission_checks_every_class_and_both_human_grants() -> None:
    assert admit(SCOPE, RULES, classes("copy", "ui"), TRIAGER, "planned") == "planned"
    assert admit(SCOPE, RULES, classes("security"), BOTH, "backlog") == "backlog"
    for assessment, actor in (
        (classes("ui", "database"), BOTH),
        (classes("copy", "security"), TRIAGER),
        (classes("ui"), SECOND),
        (classes(), BOTH),
        (classes("unknown"), BOTH),
        (classes(""), BOTH),
    ):
        with pytest.raises(InvalidDecisionError):
            admit(SCOPE, RULES, assessment, actor, "backlog")


@pytest.mark.parametrize(
    "change",
    [
        replace(SCOPE, revision=5),
        replace(SCOPE, policy_revision=3),
        replace(SCOPE, prompt_revision=2),
        replace(SCOPE, project_id="other"),
        replace(SCOPE, request_id="other"),
    ],
)
def test_a_reply_new_setting_or_other_request_invalidates_the_decision(change: Scope) -> None:
    policy = Guardrails(change.project_id, change.policy_revision)
    with pytest.raises(InvalidDecisionError):
        admit(change, policy, classes("ui"), BOTH, "backlog")
    correction = Correction(classes("database"), frozenset({"ui"}), BOTH, "Only labels change")
    with pytest.raises(InvalidDecisionError):
        correction.resolve(change, policy, confirmer=SECOND)


def test_removing_even_one_restricted_class_needs_a_different_person() -> None:
    correction = Correction(
        classes("database", "security"), frozenset({"security"}), BOTH, "No storage changes"
    )
    for person in (None, BOTH, Reviewer("b", True, False)):
        with pytest.raises(InvalidDecisionError):
            correction.resolve(SCOPE, RULES, confirmer=person)
    updated = correction.resolve(SCOPE, RULES, confirmer=SECOND)
    assert updated.scope == replace(SCOPE, revision=5)
    assert updated.classes == frozenset({"security"})
    with pytest.raises(InvalidDecisionError):
        admit(updated.scope, RULES, updated, TRIAGER, "backlog")


def test_a_correction_uses_the_project_rules_and_requires_an_explanation() -> None:
    correction = Correction(classes("copy"), frozenset({"ui"}), TRIAGER, "Layout only")
    assert correction.resolve(SCOPE, RULES).classes == frozenset({"ui"})
    strict = Guardrails("one", 2, (("copy", "refuse"), ("ui", "allow")))
    with pytest.raises(InvalidDecisionError):
        correction.resolve(SCOPE, strict)
    with pytest.raises(InvalidDecisionError):
        replace(correction, reason="  ").resolve(SCOPE, RULES)
    with pytest.raises(InvalidDecisionError):
        correction.resolve(SCOPE, Guardrails("other", 2))
