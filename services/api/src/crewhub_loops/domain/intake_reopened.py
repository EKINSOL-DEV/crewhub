"""CL-856: whether a requester still reads the whole ticket after Intake was closed here.

Closed and open again is never a silent way back: from then on a requester sees only the outcome,
until an admin chooses again. A choice keeps the last line that closed something at that moment. Is
there a later one, or can that not be told, the choice no longer holds. Only numbers that go up
decide, never a time. The first time Intake is on, nobody chose yet and a requester reads it all.

What counts: Intake switched off, a decision on its approval, the plugin removed or restored, the
project archived or restored, the project roles switched, and an account that approved losing or
getting back its role or its access; and an older copy of the database put back (`intake_mark`).
A new version of crewhub writes none of these lines.

So these lines are more than history: without one, requesters would go on reading the whole ticket.
None of them goes through `taking_away.aside`; for an account `approved` says when it is such a
line."""

import sqlite3
from dataclasses import dataclass
from typing import Literal

from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import intake_views
from crewhub_loops.domain.common import Reader

_LINES = (
    "SELECT id, ts FROM audit_entries WHERE target_id=? AND id>?"
    " AND action IN ('plugins.disable','plugins.review')"
    " AND json_extract(evidence,'$.plugin')='intake'"
    " UNION ALL SELECT id, ts FROM audit_entries WHERE target_id='intake' AND id>?"
    " AND action IN ('plugins.builtin.remove','plugins.builtin.restore','intake.older_copy')"
    # The switch of the project roles, by the line every switch of the installation writes, and the
    # role or the state of an account that ever approved
    " UNION ALL SELECT id, ts FROM audit_entries WHERE target_id='roles_enforced' AND id>?"
    " AND action='feature.global.set'"
    " UNION ALL SELECT id, ts FROM audit_entries WHERE id>? AND action='users.update'"
    " AND target_id IN (SELECT actor_id FROM plugin_permission_receipts"
    " WHERE project_id=? AND plugin_id='intake')"
    " AND (json_extract(evidence,'$.before.role') IS NOT json_extract(evidence,'$.after.role')"
    " OR json_extract(evidence,'$.before.disabled')"
    " IS NOT json_extract(evidence,'$.after.disabled'))"
)
_EVENTS = (
    "SELECT seq, ts FROM events WHERE type IN ('project.archived','project.restored')"
    " AND project_id=? AND seq>?"
)
_ACCEPTED = (
    "SELECT json_extract(payload,'$.ticket_id') FROM p_intake_history"
    " WHERE project_id=? AND kind='accept'"
)


@dataclass(frozen=True)
class Closed:
    """The last line and the last event that closed Intake here; 0: none."""

    line: int
    event: int

    def __str__(self) -> str:
        return f"{self.line}.{self.event}"

    def kept(self) -> dict[str, int]:
        return {"line": self.line, "event": self.event}


@dataclass(frozen=True)
class Choice:
    """What counts now. `open`: nobody chose since it was closed."""

    visibility: Literal["ticket", "outcome"]
    open: bool
    since: Closed | None  # what was closed when the choice was made; None: cannot be told


def _since(reader: Reader, project: str, after: Closed) -> tuple[list[sqlite3.Row], ...]:
    return (
        reader.query(_LINES, (project, *[after.line] * 4, project)),
        reader.query(_EVENTS, (project, after.event)),
    )


def closed(reader: Reader, project: str) -> Closed:
    lines, events = _since(reader, project, Closed(0, 0))
    return Closed(
        max((r["id"] for r in lines), default=0), max((r["seq"] for r in events), default=0)
    )


def approved(reader: Reader, account_id: str) -> bool:
    """Whether a change of this account can close Intake somewhere (the last of `_LINES`)."""
    return bool(
        reader.query(
            "SELECT 1 FROM plugin_permission_receipts WHERE actor_id=? AND plugin_id='intake'"
            " LIMIT 1",
            (account_id,),
        )
    )


def _kept(value: object) -> Closed | None:
    if not isinstance(value, dict) or set(value) != {"line", "event"}:
        return None
    line, event = value["line"], value["event"]
    return Closed(line, event) if type(line) is int and type(event) is int else None


def _first_time(reader: Reader, project: str, last: Closed) -> Closed | None:
    """What was closed before Intake was ever on, when nothing was closed since."""
    first = reader.query_one(
        "SELECT min(id) AS n FROM audit_entries WHERE target_id=? AND action='plugins.enable'"
        " AND json_extract(evidence,'$.plugin')='intake'",
        (project,),
    )
    if first is None or first["n"] is None:
        return None
    # The archive has other numbers than the switch: there, a ticket accepted before it came back
    made = "SELECT ticket_id FROM events WHERE type='ticket.created' AND seq>?"
    before = last.event and not {str(r[0]) for r in reader.query(made, (last.event,))}.issuperset(
        accepted(reader, project)
    )
    return Closed(int(first["n"]), 0 if before else last.event)


def choice(reader: Reader, project: str) -> Choice:
    last = closed(reader, project)
    made = store.history(reader, project, "@visibility")
    if made:
        since = _kept(made[-1].payload.get("after"))
        holds = since == last
        value = made[-1].payload.get("visibility")
    else:
        since = _first_time(reader, project, last)
        holds = since is not None and last.line <= since.line and last.event == since.event
        value = "ticket"
    return Choice("ticket" if holds and value == "ticket" else "outcome", not holds, since)


def shows_ticket(reader: Reader, project: str) -> bool:
    """The one answer for everything a requester is shown of an accepted ticket."""
    return choice(reader, project).visibility == "ticket"


def accepted(reader: Reader, project: str) -> list[str]:
    return [str(row[0]) for row in reader.query(_ACCEPTED, (project,))]


def to_choose(reader: Reader, project: str) -> bool:
    return choice(reader, project).open and bool(accepted(reader, project))


def written_since(reader: Reader, project: str, since: Closed | None) -> int:
    """The comments a requester would read, written since the first time it was closed after the
    last choice. Only to tell: by the time on them, and nothing is decided with it."""
    found = _since(reader, project, since) if since else ()
    start = min((str(row["ts"]) for rows in found for row in rows), default="")
    return sum(
        str(comment["created_at"]) >= start
        for ticket in accepted(reader, project)
        for comment in intake_views.shown_comments(reader, ticket)
    )
