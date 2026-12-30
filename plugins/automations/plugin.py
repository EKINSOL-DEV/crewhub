"""Pure automation decisions. No hook here performs an action or stores a rule."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import (
    AutomationAction,
    AutomationDecision,
    AutomationFacts,
    AutomationRule,
)


def plan(facts: AutomationFacts) -> AutomationDecision:
    conditions = set(facts.conditions)
    available = set(facts.allowed_labels)
    labels = set(facts.ticket_labels)
    leads = {
        agent
        for agent, enabled, lead, external, member in facts.agents
        if enabled and lead and not external and member
    }
    sent = False

    def choose(action: AutomationAction, rule: AutomationRule) -> bool:
        nonlocal sent
        target = action.target
        if action.kind == "add_label":
            if target is None or target not in available or target in labels:
                return False
            labels.add(target)
            return True
        if action.kind == "send_to":
            if sent or target not in leads:
                return False
            sent = True
            return True
        if action.kind == "ask":
            return target in leads and (action.skill is None or action.skill in facts.skills)
        if action.kind == "ask_person":
            person = facts.creator if target is None else target
            return (
                person is not None
                and facts.ticket_open
                and (target is None or person in facts.people)
                and facts.waiting_on != person
                and not facts.waiting_on_person
            )
        if action.kind == "add_checklist":
            return not rule.has_checklist
        if action.kind == "write_report":
            return True
        raise ValueError("Unknown automation action")

    # All matching rules have the same moment. Stable sort preserves ID order for ties.
    result: list[tuple[int, str, tuple[bool, ...]]] = []
    stopped = False
    for index, rule in sorted(enumerate(facts.rules), key=lambda pair: pair[1].position):
        if not conditions.issuperset(rule.when):
            continue
        if stopped:
            result.append((index, "stopped", ()))
        elif not conditions.issuperset(rule.filters):
            result.append((index, "not_touched", ()))
        else:
            actions = tuple(choose(action, rule) for action in rule.actions)
            result.append((index, "would_act", actions))
            stopped = rule.stop_after
    return AutomationDecision(rules=tuple(result))


def register(ctx: Any) -> None:
    @hookimpl("plan_automations")
    def plan_automations(facts: AutomationFacts) -> AutomationDecision:
        return plan(facts)

    ctx.hooks.register(plan_automations)
