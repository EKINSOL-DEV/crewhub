"""Offline comparison of the automation planner with the host's decision for one event.

The caller supplies the same enabled rules and fresh event, ticket and project views the
runner uses. The package sees call-local references and equality conditions only. An answer
contains no action payload and can never be passed to the host's action writer.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from crewhub_loops.domain import automation_run, automations
from crewhub_loops.domain.tx import Tx
from crewhub_loops.hooks.nudge_views import (
    AutomationAction,
    AutomationDecision,
    AutomationFacts,
    AutomationRule,
)

Comparison = Literal["match", "difference", "refused", "unavailable", "malformed"]


def _facts(
    ordered: list[automations.RuleView],
    event: automations.EventView,
    ticket: automations.TicketView,
    project: automations.ProjectView,
) -> AutomationFacts:
    # Each equality is represented by one local integer. Include only facts a rule
    # references. Even when a project has many labels, size depends on the rules alone.
    current = {
        "type": event.type,
        "from": event.from_status,
        "to": event.to_status,
        "in": event.quiet_in,
        "minutes": event.quiet_minutes,
        "to.kind": event.assignee_kind,
        "to.role": event.assignee_role,
        "by.id": event.actor_id,
        "by.kind": event.actor_kind,
        "kind": ticket.kind,
        "priority": ticket.priority,
        "template": ticket.template,
        "madeBy.id": ticket.made_by_id,
        "madeBy.kind": ticket.made_by_kind,
    }
    refs: dict[tuple[str, object], int] = {}

    def ref(key: str, value: object) -> int:
        return refs.setdefault((key, value), len(refs) + 1)

    def when_of(when: dict[str, Any]) -> tuple[int, ...]:
        errors: list[automations.Problem] = []
        checked = automations._check_when(when, errors)
        if errors:
            raise ValueError("Invalid automation trigger")
        # A move from any column is the only supported wildcard.
        return tuple(ref(key, value) for key, value in checked.items() if value is not None)

    def criteria(rule: automations.RuleView) -> tuple[int, ...]:
        # Only encode the stored filter grammar. An unknown name must never be
        # counted as a legitimate mismatch or aliased to an action reference.
        items: list[int] = []
        for field, value in rule.filters.items():
            if field in ("to", "by") and rule.when["type"] != "assigned":
                raise ValueError("Unexpected assignment filter")
            if field == "to":
                target = automations._check_to(value)
                if isinstance(target, str):
                    raise ValueError("Invalid assignment target")
                items.extend(ref(f"to.{k}", v) for k, v in target.items())
            elif field in ("by", "madeBy"):
                if not isinstance(value, dict) or len(value) != 1:
                    raise ValueError("Invalid actor filter")
                ((key, actor),) = value.items()
                if not (
                    (key == "kind" and actor in ("user", "agent"))
                    or (key == "id" and isinstance(actor, str) and actor)
                ):
                    raise ValueError("Invalid actor filter")
                items.append(ref(f"{field}.{key}", actor))
            elif (
                (field == "kind" and value in automations.KINDS)
                or (field == "priority" and value in automations.PRIORITIES)
                or (field in ("label", "template") and isinstance(value, str) and value)
            ):
                items.append(ref(field, value))
            else:
                raise ValueError("Invalid automation filter")
        return tuple(items)

    def action_of(action: dict[str, Any]) -> AutomationAction:
        target = skill = None
        kind = action["type"]
        if kind == "add_label":
            target = ref("label", action["label"])
        elif kind in ("ask", "send_to"):
            agent = project.lead_id if action["agent"] == automations.LEAD else action["agent"]
            if agent is not None:
                target = ref("agent", agent)
            if action.get("skill") is not None:
                skill = ref("skill", action["skill"])
        elif kind == "ask_person" and action["person"] != automations.CREATOR:
            target = ref("person", action["person"])
        return AutomationAction(kind=kind, target=target, skill=skill)

    rules = tuple(
        AutomationRule(
            position=r.position,
            when=when_of(r.when),
            filters=criteria(r),
            actions=tuple(action_of(a) for a in r.actions),
            stop_after=r.stop_after,
            has_checklist=r.id in ticket.checklists,
        )
        for r in ordered
    )
    creator = ref("person", ticket.made_by_id) if ticket.made_by_kind == "user" else None
    waiter = ref("person", ticket.waiting_on) if ticket.waiting_on is not None else None

    def present(field: str, values: frozenset[str]) -> tuple[int, ...]:
        return tuple(index for (k, v), index in refs.items() if k == field and v in values)

    labels = present("label", ticket.labels)
    conditions = tuple(i for (k, v), i in refs.items() if k in current and v == current[k])
    agents = tuple(
        (i, a.enabled, a.role == "lead", a.external, a.in_project)
        for (k, v), i in refs.items()
        if k == "agent" and isinstance(v, str) and (a := project.agents.get(v)) is not None
    )
    return AutomationFacts(
        conditions=conditions + labels,
        rules=rules,
        allowed_labels=present("label", project.labels),
        ticket_labels=labels,
        agents=agents,
        skills=present("skill", project.skills),
        people=present("person", project.people),
        creator=creator,
        waiting_on=waiter,
        waiting_on_person=ticket.waiting_on_person,
        ticket_open=ticket.open,
    )


def _allowed(rule: automations.RuleView) -> bool:
    if not 1 <= len(rule.actions) <= automations.ACTIONS_MAX:
        return False
    for action in rule.actions:
        if automation_run._refused(action) is not None:
            return False
        for key in ("agent", "person", "label"):
            if key in action and not isinstance(action[key], str):
                return False
        skill = action.get("skill")
        if skill is not None and (
            not isinstance(skill, str) or not automations._SKILL.fullmatch(skill)
        ):
            return False
    return True


@dataclass(frozen=True)
class Question:
    """What the plugin is asked about one event, and the answer the host expects."""

    facts: AutomationFacts
    expected: tuple[tuple[int, str, tuple[bool, ...]], ...]


def question(
    enabled: list[automations.RuleView],
    event: automations.EventView,
    ticket: automations.TicketView,
    project: automations.ProjectView,
) -> Question | None:
    """None: a rule or the event is outside what the plugin can be asked."""
    try:
        if len(enabled) > automations.PER_PROJECT or event.type not in automations.WHEN_TYPES:
            return None
        ordered = sorted(enabled, key=lambda rule: rule.id)
        index = {r.id: i for i, r in enumerate(ordered)}
        if len(index) != len(ordered) or not all(_allowed(r) for r in ordered):
            return None
        expected = tuple(
            (index[item.rule.id], item.result, tuple(a.verdict == "would" for a in item.actions))
            for item in automations.plan(enabled, event, ticket, project)
        )
        return Question(_facts(ordered, event, ticket, project), expected)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None


def words(rules: tuple[tuple[int, str, tuple[bool, ...]], ...]) -> str:
    """A plan for the log: `rule:result:actions`, a rule by its number and an action as x or -."""
    return (
        " ".join(
            ":".join([str(i), result, *(["".join("-x"[a] for a in actions)] if actions else [])])
            for i, result, actions in rules
        )
        or "no_rules"
    )


def judged(asked: Question, ask: Callable[[AutomationFacts], object]) -> tuple[Comparison, str]:
    """The comparison, and the plugin's plan in `words` when there is one."""
    try:
        reply = ask(asked.facts)
    except Exception:  # noqa: BLE001 - a failed comparison cannot fail the caller
        return "unavailable", ""
    if reply is None:
        return "unavailable", ""
    if type(reply) is not AutomationDecision:
        return "malformed", ""
    try:
        reply.__post_init__()
    except (AttributeError, TypeError, ValueError):
        return "malformed", ""
    return "match" if reply.rules == asked.expected else "difference", words(reply.rules)


def answer(asked: Question, ask: Callable[[AutomationFacts], object]) -> Comparison:
    return judged(asked, ask)[0]


def compare(
    enabled: list[automations.RuleView],
    event: automations.EventView,
    ticket: automations.TicketView,
    project: automations.ProjectView,
    ask: Callable[[AutomationFacts], object],
) -> Comparison:
    """Compare every rule and action index, preserving the host's original input.

    The caller has already checked the project switch. A skipped or failed targeted
    read returns None. Never count that as parity, even for an empty plan.
    """
    asked = question(enabled, event, ticket, project)
    return "refused" if asked is None else answer(asked, ask)


def compare_candidate(
    tx: Tx,
    candidate: dict[str, Any],
    skills_dir: Path,
    ask: Callable[[AutomationFacts], object] | None,
) -> Comparison | Literal["off", "paused", "partial"]:
    """Offline equivalent of the runner's view construction, before it executes any action.

    No caller is installed in write_tx. Replay and observation may read existing snapshots
    but only the host's active engine owns effects, budgets and transaction timing.
    """
    try:
        if candidate["type"] not in automation_run.WHEN_OF or "automation" in candidate["payload"]:
            return "refused"
        context = automation_run._context(tx, candidate)
        if context is None:
            return "off"
        if ask is None:
            return "paused"
        ticket, project, event, rows = context
        if candidate["project_id"] != project["id"] or len(rows) > automations.PER_PROJECT:
            return "refused"
        view = automations._ticket_view(tx, ticket["id"])
        # Validate each stored body before resolving its agents and skills.
        # A corrupt row cannot exclude healthy rules from observation. Ask
        # only once with the complete remaining set to keep action ordering.
        empty = automations.ProjectView(None, frozenset(), {}, frozenset())
        enabled: list[automations.RuleView] = []
        for row in rows:
            try:
                rule = automations._rule_view(row)
                if not _allowed(rule):
                    continue
                _facts([rule], event, view, empty)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                continue
            enabled.append(rule)
        if not enabled:
            return "refused"
        result = compare(
            enabled,
            event,
            view,
            automations._project_view(tx, project, enabled, skills_dir),
            ask,
        )
        # Never count an incomplete observation as parity.
        return "partial" if result == "match" and len(enabled) != len(rows) else result
    except (sqlite3.Error, OSError):
        return "unavailable"
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return "refused"
