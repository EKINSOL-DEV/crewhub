"""Read-only admission checks for missed automation events, exercised offline.

Never enqueue or execute here. The project switch and per-rule state are read from
the same transaction as the event. A real retry still needs the host's original
sequence, savepoints and UNIQUE (automation_id, event_seq) reservation before acting.
Quiet stretches always go back through the ordinary activity scanner.
"""

import json
from dataclasses import dataclass
from typing import Any, Literal

from crewhub_loops.domain import automation_run, automations
from crewhub_loops.domain.tx import Tx

Admission = Literal["paused", "missed", "already_run", "eligible", "recompute_quiet"]


@dataclass(frozen=True)
class MissedEvent:
    sequence: int
    kind: str
    project: str
    ticket: str
    ticket_version: int
    assignee: str | None
    labels: frozenset[tuple[str, str]]
    switch_version: int
    rules: tuple[tuple[str, int, int], ...]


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
    if not any(automations._when_matches(automations._rule_view(r), event) for r in rows):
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
    return MissedEvent(
        sequence=event.seq,
        kind=candidate["type"],
        project=project["id"],
        ticket=ticket["id"],
        ticket_version=ticket["version"],
        assignee=ticket["assignee_id"],
        labels=frozenset((r["id"], r["name"]) for r in labels),
        switch_version=switch["version"],
        rules=tuple(sorted((r["id"], r["version"], r["position"]) for r in rows)),
    )


def admission(tx: Tx, saved: MissedEvent, *, available: bool) -> Admission:
    """A missing or changed event stays missed for an administrator to inspect.

    Read the original event, never a new candidate supplied by a plugin. Check each
    reservation by the indexed pair before comparing the current views. A successful
    or partial run may itself have changed the ticket.
    """
    if saved.kind == "ticket.quiet":
        return "recompute_quiet"
    if not available:
        return "paused"
    row = tx.query_one(
        "SELECT type, ticket_id, project_id, actor_id, payload FROM events WHERE seq = ?",
        (saved.sequence,),
    )
    if row is None or row["project_id"] != saved.project or row["ticket_id"] != saved.ticket:
        return "missed"
    kind = "ticket.assigned" if row["type"] == "ticket.updated" else row["type"]
    if kind != saved.kind or kind not in automation_run.WHEN_OF:
        return "missed"
    if any(
        tx.query_one(
            "SELECT 1 FROM automation_runs WHERE automation_id = ? AND event_seq = ?",
            (rule, saved.sequence),
        )
        for rule, _, _ in saved.rules
    ):
        return "already_run"
    try:
        payload = json.loads(row["payload"])
        if not isinstance(payload, dict) or (
            kind == "ticket.moved" and payload.get("from") == payload.get("to")
        ):
            return "missed"
        snapshot = capture(
            tx,
            {
                "type": kind,
                "seq": saved.sequence,
                "project_id": saved.project,
                "ticket_id": saved.ticket,
                "actor_id": row["actor_id"],
                "payload": payload,
            },
        )
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return "missed"
    return "eligible" if snapshot == saved else "missed"
