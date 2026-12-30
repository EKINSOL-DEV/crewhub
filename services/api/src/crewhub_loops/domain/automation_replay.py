"""Read-only admission checks for missed automation events, exercised offline.

Never enqueue or execute here. The project switch and per-rule state are read from
the same transaction as the event. A real retry still needs the host's original
sequence, savepoints and UNIQUE (automation_id, event_seq) reservation before acting.
Quiet stretches always go back through the ordinary activity scanner.
"""

import json
import sqlite3
from dataclasses import dataclass, replace
from typing import Any, Literal

from crewhub_loops.domain import automation_run, automations
from crewhub_loops.domain.tx import Tx

Admission = Literal["paused", "missed", "already_run", "eligible", "unavailable"]


@dataclass(frozen=True, repr=False)
class MissedEvent:
    sequence: int
    kind: str
    project: str
    ticket: str
    ticket_version: int
    assignee: str | None
    project_lead: str | None
    assignee_kind: str | None
    assignee_role: str | None
    actor_kind: str | None
    labels: frozenset[tuple[str, str]]
    label_targets: frozenset[tuple[str, int, str | None]]
    switch_version: int
    rules: tuple[tuple[str, int, int, str], ...]


def _triggered(row: sqlite3.Row, event: automations.EventView) -> automations.RuleView | None:
    # Broken rows cannot hide another rule, regardless of iteration order.
    # A partial plan is still ineligible for replay.
    try:
        rule = automations._rule_view(row)
        return rule if automations._when_matches(rule, event) else None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        return None


def _label_targets(
    tx: Tx, project: str, triggered: list[automations.RuleView]
) -> frozenset[tuple[str, int, str | None]]:
    """Bind the host's exact project-first label resolution, including absence.

    Only action positions and chosen IDs survive the lookup. Never store the
    action text. A new shadowing label or a same-name replacement changes the
    binding. An unrelated label does not.
    """
    targets: dict[tuple[str, int], str] = {}
    for rule in triggered:
        if len(rule.actions) > automations.ACTIONS_MAX:
            continue  # never eligible for a full comparison
        for index, action in enumerate(rule.actions):
            if isinstance(action, dict) and action.get("type") == "add_label":
                name = action.get("label")
                if isinstance(name, str) and 0 < len(name) <= automations.LABEL_MAX:
                    targets[rule.id, index] = name
    if not targets:
        return frozenset()
    selected: dict[str, str] = {}
    for row in tx.query(
        "SELECT id, name FROM labels WHERE name IN (SELECT value FROM json_each(?))"
        " AND (project_id = ? OR project_id IS NULL) ORDER BY project_id IS NULL, id",
        (json.dumps(sorted(set(targets.values()))), project),
    ):
        selected.setdefault(row["name"], row["id"])
    return frozenset((rule, index, selected.get(name)) for (rule, index), name in targets.items())


def capture(tx: Tx, candidate: dict[str, Any]) -> MissedEvent | None:
    """Snapshot a real Tx candidate at the point where a paused runner would plan it.

    No rule text, payload or ticket content is stored. The host increments versions
    for changes, including edits that are later reverted.
    """
    if (
        candidate["type"] not in automation_run.WHEN_OF
        or candidate["type"] == "ticket.quiet"
        or "automation" in candidate["payload"]
    ):
        return None
    context = automation_run._context(tx, candidate)
    if context is None:
        return None
    ticket, project, event, rows = context
    if candidate["project_id"] != project["id"] or len(rows) > automations.PER_PROJECT:
        return None
    # A second assignment in the same transaction may have overtaken this
    # candidate. Never authorize a retry for an earlier assignee.
    if event.type == "assigned" and event.assignee_id != ticket["assignee_id"]:
        return None
    triggered = [rule for row in rows if (rule := _triggered(row, event)) is not None]
    if not triggered:
        return None
    switch = tx.query_one(
        "SELECT version FROM automation_settings WHERE project_id = ? AND enabled = 1",
        (project["id"],),
    )
    if switch is None:
        return None
    labels = tx.query(
        "SELECT l.id, l.name FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
        " WHERE tl.ticket_id = ?",
        (ticket["id"],),
    )
    # Kept with their state; only the ones that are on count (`_same`). A new, edited or
    # re-enabled rule cannot inherit an event that occurred before that revision existed.
    revisions = tx.query(
        "SELECT id, version, position, state FROM automations WHERE project_id = ?"
        " AND deleted_at IS NULL AND state <> 'declined' ORDER BY id LIMIT ?",
        (project["id"], automations.PER_PROJECT + 1),
    )
    if len(revisions) > automations.PER_PROJECT:
        return None
    return MissedEvent(
        sequence=event.seq,
        kind=candidate["type"],
        project=project["id"],
        ticket=ticket["id"],
        ticket_version=ticket["version"],
        assignee=ticket["assignee_id"],
        project_lead=project["lead_id"],
        assignee_kind=event.assignee_kind,
        assignee_role=event.assignee_role,
        actor_kind=event.actor_kind,
        labels=frozenset((r["id"], r["name"]) for r in labels),
        label_targets=_label_targets(tx, project["id"], triggered),
        switch_version=switch["version"],
        rules=tuple((r["id"], r["version"], r["position"], r["state"]) for r in revisions),
    )


def _same(now: MissedEvent | None, saved: MissedEvent) -> bool:
    """Nothing changed since that the rules depend on: a draft, a proposal or a rule that is off
    never runs, so what happens to one leaves the event as it was."""

    def that_run(event: MissedEvent) -> MissedEvent:
        return replace(event, rules=tuple(r for r in event.rules if r[3] == "on"))

    return now is not None and that_run(now) == that_run(saved)


def admission(tx: Tx, saved: MissedEvent, *, available: bool) -> Admission:
    return recover(tx, saved, available=available)[0]


def recover(
    tx: Tx, saved: MissedEvent, *, available: bool
) -> tuple[Admission, dict[str, Any] | None]:
    """Recover a host event from the current transaction, never from a plugin.

    Every failure withholds the candidate. A read failure is retryable. A missing
    event or changed snapshot instead requires an administrator's attention.
    """
    if not available:
        return "paused", None
    try:
        return _recover(tx, saved)
    except (sqlite3.Error, OSError):
        return "unavailable", None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return "missed", None


def _recover(tx: Tx, saved: MissedEvent) -> tuple[Admission, dict[str, Any] | None]:
    row = tx.query_one(
        "SELECT type, ticket_id, project_id, actor_id, payload FROM events WHERE seq = ?",
        (saved.sequence,),
    )
    if row is None or row["project_id"] != saved.project or row["ticket_id"] != saved.ticket:
        return "missed", None
    # An assignment is a derived candidate of ticket.updated, never its own stored event.
    original = "ticket.updated" if saved.kind == "ticket.assigned" else saved.kind
    if row["type"] != original or saved.kind not in automation_run.WHEN_OF:
        return "missed", None
    # A successful or partial run may itself have changed the ticket.
    if any(
        tx.query_one(
            "SELECT 1 FROM automation_runs WHERE automation_id = ? AND event_seq = ?",
            (rule, saved.sequence),
        )
        for rule, _, _, state in saved.rules
        if state == "on"
    ):
        return "already_run", None
    payload = json.loads(row["payload"])
    if not isinstance(payload, dict) or (
        saved.kind == "ticket.moved" and payload.get("from") == payload.get("to")
    ):
        return "missed", None
    if saved.kind == "ticket.assigned" and automations.assigned_new(payload) is None:
        return "missed", None
    candidate = {
        "type": saved.kind,
        "seq": saved.sequence,
        "project_id": saved.project,
        "ticket_id": saved.ticket,
        "actor_id": row["actor_id"],
        "payload": payload,
    }
    if not _same(capture(tx, candidate), saved):
        return "missed", None
    return "eligible", candidate
