"""CL-853: an automation assigned a ticket to an agent. Does that count as somebody asking it?

Yes, because a person switched that automation on. Not when an agent changed the automation after
that, and not when the agent set it off itself, also not through another automation. So the chain is
followed back to its FIRST cause: each run says which event it answered, and an event that an
automation made says which one. When that cannot be told (the quiet job and a schedule have no
person behind the moment) it does not count.

Read as it was at that moment: switching the automation off later takes nothing away."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from crewhub_loops.domain import stood_then
from crewhub_loops.domain.common import Reader

LINKS = 10  # automations after each other that are followed; a longer chain cannot be told


def standing(reader: Reader, agent_id: str, ticket: sqlite3.Row, at: str) -> str | None:
    """Of whoever set off the automation that assigned this ticket at that moment, in the words of
    `stood_then.standing`; None when it was the agent itself or cannot be told."""
    event = reader.query_one(
        "SELECT seq, payload FROM events WHERE ticket_id = ? AND type = 'ticket.updated'"
        " AND actor_id = 'system' AND ts >= ?"
        " AND json_extract(payload, '$.changed[0]') = 'assignee' ORDER BY seq LIMIT 1",
        (ticket["id"], at),
    )
    for _ in range(LINKS):
        if event is None:
            return None
        automation = _automation(json.loads(event["payload"]))
        if automation is None:
            break
        run = _run(reader, automation, int(event["seq"]))
        if run is None or not _switched_on(reader, automation, str(run["ts"])):
            return None
        event = reader.query_one(
            "SELECT seq, ts, actor_id, payload FROM events WHERE seq = ?", (run["event_seq"],)
        )
    else:
        return None
    if "actor_id" not in event.keys():  # noqa: SIM118 - no automation made the assignment
        return None
    first = str(json.loads(event["payload"]).get("onBehalfOf") or event["actor_id"])
    if first in (agent_id, "system"):
        return None
    return stood_then.standing(reader, first, str(ticket["project_id"]), str(event["ts"]))


def _automation(payload: dict[str, Any]) -> str | None:
    made_by = payload.get("automation")
    return str(made_by["id"]) if isinstance(made_by, dict) and "id" in made_by else None


def _run(reader: Reader, automation_id: str, seq: int) -> sqlite3.Row | None:
    """The run that made this event: each run tells of itself right after what it did."""
    return reader.query_one(
        "SELECT r.event_seq, r.ts FROM automation_runs r WHERE r.automation_id = ? AND r.id ="
        " (SELECT json_extract(e.payload, '$.runId') FROM events e WHERE e.type = 'automation.ran'"
        "  AND e.seq > ? AND json_extract(e.payload, '$.automationId') = ? ORDER BY e.seq LIMIT 1)",
        (automation_id, seq, automation_id),
    )


def _switched_on(reader: Reader, automation_id: str, at: str) -> bool:
    """Did a person switch it on, and has no agent changed it since, as it stood then?"""
    on = False
    for row in reader.query(
        "SELECT p.kind, json_extract(r.before_json, '$.state') AS before_,"
        " json_extract(r.after_json, '$.state') AS after_ FROM automation_revisions r"
        " JOIN principals p ON p.id = r.actor_id WHERE r.automation_id = ? AND r.ts <= ?"
        " ORDER BY r.id",
        (automation_id, at),
    ):
        if row["kind"] != "user" or row["after_"] != "on":
            on = False
        elif row["before_"] != "on":
            on = True
    return on
