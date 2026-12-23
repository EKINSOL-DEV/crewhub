"""A restricted lead run can advise on one version of one request. No board writer."""

from dataclasses import dataclass
from typing import Literal, Protocol

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_check, permission_roles
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import (
    agent_access,
    held_roles,
    intake_notices,
    intake_rules,
    plugins,
    project_access,
)
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import intake_views as views
from crewhub_loops.domain.intake_access import Host, Session
from crewhub_loops.domain.intake_history import Guardrails, Scope
from crewhub_loops.domain.intake_service import _binding, _text
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import intake_guard
from crewhub_loops.timeutil import utcnow


@dataclass(frozen=True, slots=True, eq=False)
class Run:
    """A host-issued identity. Equal-looking data cannot stand in for the active run."""

    scope: Scope
    lead_id: str


class Authority(Host, Protocol):
    def current_run(self, tx: Tx, project: str, request_id: str) -> Run | None: ...


class Preview(Protocol):
    def advise(self, lead: str, brief: advice.Brief) -> advice.Advice:
        """One synthetic example, no run, transaction, tool or callback."""
        ...


def _lead(tx: Tx, project: str) -> str:
    row = require_active_project(tx, project)
    lead = row["lead_id"]
    if (
        not lead
        or not tx.query_one(
            "SELECT 1 FROM agents WHERE principal_id=? AND role='lead'"
            " AND disabled=0 AND external=0",
            (lead,),
        )
        or "lead_triage" not in {r.id for r in held_roles.held_roles(tx, lead, project)}
    ):
        raise ApiError("forbidden", "Current project lead required")
    tx.assert_not_frozen(lead)
    return str(lead)


def _rules_for(tx: Tx, project: str) -> Guardrails:
    return intake_rules.for_request(tx, project, ())


@dataclass(frozen=True)
class Prompt:
    revision: int
    text: str
    author: str
    published_at: str


@dataclass(frozen=True)
class PreviewPlan:
    project_id: str
    admin_id: str
    lead_id: str
    prompt_revision: int
    policy_revision: int
    brief: advice.Brief


class Prompts(Session):
    def history(self) -> tuple[Prompt, ...]:
        self.require("intake.policy_publish")
        return tuple(
            Prompt(
                e.revision,
                str(e.payload["text"]),
                views.person(self.tx, e.actor_id),
                e.created_at,
            )
            for e in store.history(self.tx, self.project_id, "@prompt")
        )

    def _publish(self, text: str, expected_revision: int, restored_from: int | None = None) -> int:
        self.require("intake.policy_publish")
        if self.host is None:
            raise store.UnavailableError("No notification service")
        owner = self.host.owner(self.tx)
        agent_access.require_owner(self.tx, owner, owner)
        with self.tx.savepoint():
            revision = store.append(
                self.tx,
                self.project_id,
                "@prompt",
                expected_revision,
                "publish_prompt",
                self.actor.id,
                {"text": _text(text), "owner_id": owner, "restored_from": restored_from},
            )
            self.host.notify(self.tx, owner, self.project_id, revision, setting="prompt")
        return revision

    def publish(self, text: str, expected_revision: int) -> int:
        return self._publish(text, expected_revision)

    def rollback(self, revision: int, expected_revision: int) -> int:
        versions = self.history()
        if type(revision) is not int or not 1 <= revision < len(versions):
            raise store.ConflictError("Choose an earlier prompt version")
        return self._publish(versions[revision - 1].text, expected_revision, revision)

    def plan_preview(
        self, draft: str, example: Literal["copy", "database", "unclear"], revision: int
    ) -> PreviewPlan:
        """Return synthetic data only. Call the adapter after leaving this transaction."""
        self.require("intake.policy_edit")
        current = len(store.history(self.tx, self.project_id, "@prompt"))
        if current != revision:
            raise store.ConflictError("The published prompt changed")
        examples = {
            "copy": advice.RequestText("Spelling", "Fix a heading"),
            "database": advice.RequestText("Storage", "Change a database column"),
            "unclear": advice.RequestText("Request", "Make this work"),
        }
        if example not in examples:
            raise ValueError("Unknown preview example")
        lead = _lead(self.tx, self.project_id)
        policy = _rules_for(self.tx, self.project_id)
        brief = advice.brief(examples[example], policy, _text(draft))
        return PreviewPlan(self.project_id, self.actor.id, lead, current, policy.revision, brief)


@dataclass(frozen=True)
class Lead:
    tx: Tx
    actor: Principal
    run: Run
    host: Authority

    def _checked(self, action: str) -> tuple[store.StoredEvent, ...]:
        tx, actor, scope = self.tx, self.actor, self.run.scope
        project = scope.project_id
        if (
            intake_guard.ID not in tx.verified_plugin_storage
            or not plugins.state_of(tx, project, intake_guard.ID)[0]
            or project_access.access_state(tx) != "active"
            or intake_guard.removed(tx)
            or not intake_guard.intact(tx)
        ):
            raise store.UnavailableError("Intake is not active in this project")
        if (
            actor.kind != "agent"
            or actor.via != "key"
            or actor.key_scope != "agent"
            or actor.agent_role != "lead"
            or actor.bound_user is not None
            or actor.restricted
            or actor.id != self.run.lead_id
            or actor.id != _lead(tx, project)
            or self.host.current_run(tx, project, scope.request_id) is not self.run
            or permission_check.decide_by_roles(
                action,
                permission_check.caller_kinds(actor, designated_lead=True),
                lambda _: tuple(
                    role
                    for role in held_roles.held_roles(tx, actor.id, project)
                    if role.id == permission_roles.LEAD_TRIAGE.id
                ),
            ).outcome
            != "conditional"
            or self.host.permits(tx, actor, project, action) is not True
        ):
            raise ApiError("forbidden", "A current restricted triage run is required")
        events = store.history(tx, project, scope.request_id)
        if (
            not events
            or events[0].kind != "submit"
            or events[-1].revision != scope.revision
            or _rules_for(tx, project).revision != scope.policy_revision
            or len(store.history(tx, project, "@prompt")) != scope.prompt_revision
            or advice.state(events, utcnow(), scope) != "waiting"
        ):
            raise store.ConflictError("Lead advice is no longer current")
        return events

    def input(self) -> advice.Brief:
        events = self._checked("intake.lead_delivery")
        project = self.run.scope.project_id
        prompts = store.history(self.tx, project, "@prompt")
        text = str(prompts[-1].payload["text"]) if prompts else advice.DEFAULT_PROMPT
        return advice.brief(advice.request_text(events), _rules_for(self.tx, project), text)

    def _save(self, kind: Literal["ask", "assess", "escalate"], **values: object) -> int:
        action = {"assess": "intake.classify", "ask": "intake.ask", "escalate": "intake.escalate"}[
            kind
        ]
        self._checked(action)
        scope = self.run.scope
        return store.append(
            self.tx,
            scope.project_id,
            scope.request_id,
            scope.revision,
            kind,
            self.actor.id,
            {**_binding(scope), **values},
        )

    def record(self, result: object) -> int:
        """Any malformed response transfers the full request to a person."""
        brief = self.input()
        if type(result) is advice.Question:
            question = advice.question_text(result)
            if question is not None:
                revision = self._save("ask", audience="requester", body=question)
                scope = self.run.scope
                intake_notices.answered(
                    self.tx, scope.project_id, scope.request_id, "question", self.actor.id
                )
                return revision
            return self.failed()
        if type(result) is advice.Escalation:
            return self._save("escalate", reason="human_requested")
        evidence = advice.classify(result, brief)
        if evidence is None:
            return self._save("escalate", reason="invalid_classes")
        project, request = self.run.scope.project_id, self.run.scope.request_id
        events = store.history(self.tx, project, request)
        revision = self._save("assess", classes=list(evidence), evidence=evidence)
        named = store.history(self.tx, project, request)
        rules = intake_rules.for_request(self.tx, project, named)
        # Not again for a class that waited for them already
        new = set(evidence) - intake_rules.waited(self.tx, project, events)
        if any(rules.rule(name) == "needs_human" for name in new):
            intake_notices.decision_waits(
                self.tx,
                project,
                request,
                self.actor.id,
                events[0].actor_id,
                intake_rules.first_persons(events),
                proposal=False,
            )
        return revision

    def failed(self) -> int:
        return self._save("escalate", reason="failure")
