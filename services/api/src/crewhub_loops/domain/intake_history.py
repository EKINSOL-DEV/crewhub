"""Intake decision rules, independent of persistence, delivery and the board.

Callers load versions, roles and identities from the same write transaction as
the append. A decision names the request revision and both published versions.
A change to any of them invalidates the proposal, including its confirmation.
"""

from dataclasses import dataclass, replace
from typing import Literal

from crewhub_loops.contracts.intake import Destination

type Rule = Literal["allow", "needs_human", "refuse"]


class InvalidDecisionError(ValueError):
    """The proposed transition must not be appended or projected onto the board."""


@dataclass(frozen=True)
class Scope:
    project_id: str
    request_id: str
    revision: int
    policy_revision: int
    prompt_revision: int

    def __post_init__(self) -> None:
        if not self.project_id or not self.request_id or self.request_id.startswith("@"):
            raise InvalidDecisionError("A named project request is required")
        if self.revision < 1 or min(self.policy_revision, self.prompt_revision) < 0:
            raise InvalidDecisionError("Invalid Intake revision")


@dataclass(frozen=True)
class Guardrails:
    project_id: str
    revision: int
    rules: tuple[tuple[str, Rule], ...] = (
        ("ui", "allow"),
        ("copy", "allow"),
        ("database", "refuse"),
    )

    def __post_init__(self) -> None:
        if len(dict(self.rules)) != len(self.rules) or any(
            not _valid(name) or rule not in ("allow", "needs_human", "refuse")
            for name, rule in self.rules
        ):
            raise InvalidDecisionError("Invalid or duplicate guardrail")

    def rule(self, name: str) -> Rule:
        return dict(self.rules).get(name, "needs_human")

    def check(self, current: Scope) -> None:
        if (self.project_id, self.revision) != (current.project_id, current.policy_revision):
            raise InvalidDecisionError("Guardrails have changed")


def _valid(name: str) -> bool:
    return bool(name) and name == name.strip().lower() and name not in ("unknown", "unclassified")


@dataclass(frozen=True)
class Assessment:
    scope: Scope
    classes: frozenset[str]

    def current(self, scope: Scope) -> None:
        if self.scope != scope:
            raise InvalidDecisionError("The assessment is stale")
        if not self.classes or not all(_valid(name) for name in self.classes):
            raise InvalidDecisionError("A person must clarify the classification")


@dataclass(frozen=True)
class Reviewer:
    """Current human grants resolved by the host. Never deserialize from a request."""

    person_id: str
    triager: bool
    sensitive: bool

    def require_triage(self) -> None:
        if not self.person_id or not self.triager:
            raise InvalidDecisionError("A human triager is required")


@dataclass(frozen=True)
class Correction:
    before: Assessment
    after: frozenset[str]
    author: Reviewer
    reason: str

    def removed(self, scope: Scope, policy: Guardrails) -> frozenset[str]:
        """Determine restricted removals from the saved assessment and current rules."""
        self.author.require_triage()
        policy.check(scope)
        if self.before.scope != scope:
            raise InvalidDecisionError("The assessment is stale")
        if not self.reason.strip() or self.before.classes == self.after:
            raise InvalidDecisionError("A change and its reason are required")
        Assessment(scope, self.after).current(scope)
        return frozenset(
            name for name in self.before.classes - self.after if policy.rule(name) != "allow"
        )

    def resolve(
        self, scope: Scope, policy: Guardrails, *, confirmer: Reviewer | None = None
    ) -> Assessment:
        if self.removed(scope, policy) and (
            confirmer is None
            or not confirmer.person_id
            or not confirmer.sensitive
            or confirmer.person_id == self.author.person_id
        ):
            raise InvalidDecisionError(
                "A different sensitive reviewer must confirm this correction"
            )
        return Assessment(replace(scope, revision=scope.revision + 1), self.after)


def admit(
    scope: Scope,
    policy: Guardrails,
    assessment: Assessment,
    actor: Reviewer,
    destination: Destination,
) -> Destination:
    """Apply the strictest current rule to the entire set, without asking a model."""
    actor.require_triage()
    policy.check(scope)
    assessment.current(scope)
    if destination not in ("backlog", "planned"):
        raise InvalidDecisionError("Choose Backlog or Planned")
    rules = {policy.rule(name) for name in assessment.classes}
    if "refuse" in rules:
        raise InvalidDecisionError("The current guardrails refuse this request")
    if "needs_human" in rules and not actor.sensitive:
        raise InvalidDecisionError("The triager needs sensitive review permission")
    return destination
