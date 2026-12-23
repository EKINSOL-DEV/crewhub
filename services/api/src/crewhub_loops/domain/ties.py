"""CL-853: what an agent may do on ONE thing because somebody asked it to, or because the thing is
its own, and not because of a role.

A tie gives no role and no membership. It counts only for the actions of its row, only on that one
thing, and only after the roles said no (`role_asks`); it never goes above the ceiling of the
account. It is read from the rows as they stand in the transaction of the write, so it ends by
itself: a published release, another assignee, a deleted comment. It hangs on the account: the rows
point at it, and an account that anything points at is never deleted. Only a name in a text can
outlive its account, and that one is held against the day the account was made.

Something that crewhub does by itself never gives access; only what a person or agent of the project
does itself. So nothing that crewhub filled in, copied or handed back is a tie. An automation is one
only because of the PERSON who switched it on (`first_cause`).

This table is the only place that says which ties there are; the write boundary asks it too. A tie
that the agent gave itself is none, and a tie never gives a tie: who gave it is part of what each
row reads, and whether they could work in the project themselves when they did, and still can
(`stood_then`). And removed is removed: whatever was given to an agent before it was taken out of
the project is over, until it is asked again. Only what it made itself stays its own.

A card hands the wait back to the agent that asked, once a person answered: that person answers the
agent, so it counts, unless the agent was taken out of the project after it asked. It gives only
commenting, and only while the ticket waits for the agent."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from crewhub_loops.auth import write_boundary
from crewhub_loops.domain import stood_then
from crewhub_loops.domain.common import Reader

# What a write is about: its kind and its id (or ids: then all of them). For a move, which is judged
# after it was made, the row of the ticket as it stood before.
Thing = tuple[str, *tuple[str | sqlite3.Row, ...]]


@dataclass(frozen=True)
class Tie:
    name: str
    kind: str
    actions: frozenset[str]
    holds: Callable[[Reader, str, Any], bool]  # (rows, agent, the thing)
    active: bool = True


def _ticket(reader: Reader, ticket_id: str | sqlite3.Row) -> sqlite3.Row | None:
    if isinstance(ticket_id, sqlite3.Row):
        return ticket_id
    return reader.query_one("SELECT * FROM tickets WHERE id = ?", (ticket_id,))


def _open(ticket: sqlite3.Row) -> bool:
    return ticket["status"] != "done" and ticket["archived_at"] is None


def _assigned(reader: Reader, agent_id: str, ticket_id: str, by: str = "another") -> bool:
    ticket = _ticket(reader, ticket_id)
    return (
        ticket is not None
        and _open(ticket)
        and ticket["assignee_id"] == agent_id
        and write_boundary.given_by(reader, agent_id, ticket, "assignee") == by
    )


def _assigned_by_automation(reader: Reader, agent_id: str, ticket_id: str) -> bool:
    """An automation that a person switched on, set off by somebody else (`first_cause`)."""
    return _assigned(reader, agent_id, ticket_id, "rule")


def _waited_for(reader: Reader, agent_id: str, ticket_id: str) -> bool:
    ticket = _ticket(reader, ticket_id)
    return (
        ticket is not None
        and _open(ticket)
        and ticket["waiting_on_id"] == agent_id
        and write_boundary.given_by(reader, agent_id, ticket, "waiting_on")
        in write_boundary.GIVEN_COUNTS
    )


def _named(reader: Reader, agent_id: str, ticket_id: str) -> bool:
    ticket = _ticket(reader, ticket_id)
    return (
        ticket is not None
        and _open(ticket)
        and write_boundary.mentions(reader, agent_id, ticket)[0]
    )


Given = tuple[str, str]  # who gave it, and when


def _best(reader: Reader, agent_id: str, project_id: str, given: list[Given]) -> str | None:
    """Of everybody who gave the agent the same thing: `another` when one of them counts, else why
    the first of them does not. What the agent gave itself is left out."""
    said: str | None = None
    for giver, at in given:
        if giver == agent_id:
            continue
        if stood_then.removed_since(reader, agent_id, project_id, at):
            how = "removed"
        else:
            how = stood_then.standing(reader, giver, project_id, at)
        if how == "another":
            return how
        said = said or how
    return said


def _asked_as_lead(reader: Reader, agent_id: str, release_id: str) -> bool:
    """Who chose the agent as the lead of this release, or made the release with it. A person who
    asks for the publishing asks the lead again. Never a release that the agent made itself."""
    release = reader.query_one(
        "SELECT * FROM releases WHERE id = ? AND requested_lead_id = ? AND created_by <> ?"
        " AND state = 'draft' AND deleted_at IS NULL",
        (release_id, agent_id, agent_id),
    )
    if release is None:
        return False
    chosen = reader.query_one(
        "SELECT actor_id, ts, payload FROM events WHERE ticket_id = ? AND type = 'release.updated'"
        " AND instr(json_extract(payload, '$.changed'), '\"requestedLeadId\"') > 0"
        " ORDER BY seq DESC LIMIT 1",
        (release["ticket_id"],),
    )
    given: list[Given] = [(str(release["created_by"]), str(release["created_at"]))]
    if chosen is not None:
        given = [(_who(chosen), str(chosen["ts"]))]
    if release["publish_requested_at"] is not None:
        given.append((str(release["publish_requested_by"]), str(release["publish_requested_at"])))
    return _best(reader, agent_id, str(release["project_id"]), given) == "another"


def _who(event: sqlite3.Row) -> str:
    """What an agent asked for and somebody confirmed was done by them."""
    return str(json.loads(event["payload"]).get("onBehalfOf") or event["actor_id"])


def _milestone_from(reader: Reader, agent_id: str, milestone_id: str) -> str | None:
    """Who made the agent the owner of this open milestone, in the words of `stood_then.standing`.
    The events say who, and a handover of the milestone to the agent says so too: it also fills an
    empty owner, without an event of its own. None where nothing shows that it was somebody else."""
    row = reader.query_one(
        "SELECT project_id FROM milestones WHERE id = ? AND owner_id = ?"
        " AND state IN ('planned', 'active') AND archived_at IS NULL",
        (milestone_id, agent_id),
    )
    if row is None:
        return None
    for event in reader.query(
        "SELECT type, actor_id, ts, payload FROM events WHERE type IN"
        " ('milestone.updated', 'milestone.created') AND +project_id = ?"
        " AND json_extract(payload, '$.milestoneId') = ? ORDER BY seq DESC",
        (row["project_id"], milestone_id),
    ):
        made = event["type"] == "milestone.created"
        payload, since = json.loads(event["payload"]), str(event["ts"])
        if not made and "ownerId" not in payload["changed"]:
            continue
        owner = agent_id if made else payload["new"]["ownerId"]
        if owner not in (agent_id, None):
            return None
        over = reader.query(
            "SELECT created_by, created_at, withdrawn_at FROM milestone_handoffs"
            " WHERE milestone_id = ? AND recipient_id = ? AND created_at >= ?"
            " ORDER BY created_at DESC",
            (milestone_id, agent_id, since),
        )
        given = [
            (str(h["created_by"]), str(h["created_at"])) for h in over if h["withdrawn_at"] is None
        ]
        # a new milestone does not say whether it had an owner: a handover may have filled it
        if owner is not None and not (made and over):
            given.append((_who(event), since))
        return _best(reader, agent_id, str(row["project_id"]), given)
    return None


def _owns_milestone(reader: Reader, agent_id: str, milestone_id: str) -> bool:
    return _milestone_from(reader, agent_id, milestone_id) == "another"


def _own_comment(reader: Reader, agent_id: str, thing_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM comments WHERE id = ? AND author_id = ? AND deleted_at IS NULL",
            (thing_id, agent_id),
        )
        is not None
    )


def _own_report(reader: Reader, agent_id: str, thing_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM reports WHERE id = ? AND author_id = ? AND deleted_at IS NULL",
            (thing_id, agent_id),
        )
        is not None
    )


def _own_report_comment(reader: Reader, agent_id: str, thing_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM report_comments WHERE id = ? AND author_id = ? AND deleted_at IS NULL",
            (thing_id, agent_id),
        )
        is not None
    )


def _own_file(reader: Reader, agent_id: str, thing_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM attachments WHERE id = ? AND uploader_id = ? AND deleted_at IS NULL",
            (thing_id, agent_id),
        )
        is not None
    )


def _own_ticket(reader: Reader, agent_id: str, thing_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM tickets WHERE id = ? AND created_by = ?",
            (thing_id, agent_id),
        )
        is not None
    )


# On an open ticket only: an agent that is taken out of a project hands over its open tickets, and
# keeps its name on the finished ones. So nothing here opens a finished ticket again.
_WORK = frozenset(
    {
        "card.ask",
        "card.withdraw",
        "comment.create",
        "ticket.assign",
        "ticket.edit_text",
        "ticket.link",
        "ticket.move_plan",
        "ticket.move_work",
        "ticket.progress",
        "ticket.reorder",
        "ticket.set_fields",
        "ticket.set_wait",
        "ticket.subtask",
        "ticket.unpark",
        "ticket.withdraw_wait",
    }
)
_COMMENT = frozenset({"comment.create"})

TIES = (
    Tie("assignee", "ticket", _WORK, _assigned),
    Tie("assignee_by_automation", "ticket", _WORK, _assigned_by_automation),  # counted apart
    Tie("waiting_on", "ticket", _COMMENT, _waited_for),
    Tie("mention", "ticket", _COMMENT, _named),
    Tie(
        "release_lead",
        "release",
        frozenset({"release.edit", "release.publish"}),
        _asked_as_lead,
    ),
    Tie(
        "own_comment",
        "comment",
        frozenset({"comment.edit_own", "comment.delete"}),
        _own_comment,
    ),
    Tie(
        "own_report",
        "report",
        frozenset({"project.reports_change"}),
        _own_report,
    ),
    Tie(
        "own_report_comment",
        "report_comment",
        frozenset({"project.report_comment_edit", "project.reports_change"}),
        _own_report_comment,
    ),
    Tie(
        "own_file",
        "attachment",
        frozenset({"attachment.delete"}),
        _own_file,
    ),
    # Putting tickets in it, and nothing on those tickets: only that write names the milestone.
    Tie("milestone_owner", "milestone", frozenset({"milestone.members"}), _owns_milestone),
    # A ticket that the agent made itself: the owner decides. Until then it gives nothing.
    Tie(
        "own_ticket",
        "ticket",
        frozenset({"ticket.edit_text"}),
        _own_ticket,
        active=False,
    ),
)


def held(reader: Reader, agent_id: str, action_id: str, thing: Thing) -> str | None:
    """The name of the tie that lets this agent do this on this thing; None for no tie. The caller
    has looked at the ceiling. An account that is off or no agent has none."""
    kind, *ids = thing
    rows = [t for t in TIES if t.active and t.kind == kind and action_id in t.actions]
    if not rows or not ids or not _is_agent(reader, agent_id):
        return None
    found = [next((t.name for t in rows if t.holds(reader, agent_id, i)), None) for i in ids]
    return None if None in found else found[0]


def almost(reader: Reader, agent_id: str, action_id: str, thing: Thing) -> str | None:
    """Why there is no tie, when it is for one of these alone: the agent is named only in a `quote`
    or a `copy`, or an `automation`, an `outsider` or somebody who `left` named it or gave it the
    ticket, or the ticket is `closed`. To count that apart, and to tell the agent."""
    kind, *ids = thing
    if len(ids) != 1 or not _is_agent(reader, agent_id):
        return None
    if kind == "milestone" and action_id == "milestone.members":
        given = _milestone_from(reader, agent_id, str(ids[0]))
        return given if given in write_boundary.ALMOST_GIVEN else None
    if kind != "ticket":
        return None
    ticket = _ticket(reader, ids[0])
    if ticket is None:
        return None
    if not _open(ticket):
        return _over(reader, agent_id, action_id, ticket)
    comment, work = action_id in _COMMENT, action_id in _WORK
    for column, counts in (("assignee", work), ("waiting_on", comment)):
        if counts and ticket[f"{column}_id"] == agent_id:
            who = write_boundary.given_by(reader, agent_id, ticket, column)
            if who in write_boundary.ALMOST_GIVEN:
                return who
    return write_boundary.mentions(reader, agent_id, ticket)[2] if comment else None


def _over(reader: Reader, agent_id: str, action_id: str, ticket: sqlite3.Row) -> str | None:
    """`closed`: it had a tie with this ticket, which is finished or archived now."""
    counts = write_boundary.GIVEN_COUNTS
    for column, actions in (("assignee", _WORK | {"ticket.reopen"}), ("waiting_on", _COMMENT)):
        if action_id in actions and ticket[f"{column}_id"] == agent_id:
            if write_boundary.given_by(reader, agent_id, ticket, column) in counts:
                return "closed"
    named = action_id in _COMMENT and write_boundary.mentions(reader, agent_id, ticket)[0]
    return "closed" if named else None


def _is_agent(reader: Reader, agent_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM agents a JOIN principals p ON p.id = a.principal_id AND p.kind = 'agent'"
            " WHERE a.principal_id = ? AND a.disabled = 0 AND a.successor_id IS NULL",
            (agent_id,),
        )
        is not None
    )


# The routes where the write boundary looks for a tie with something else than the ticket: what the
# route does and to which thing. A tie with the ticket opens every road of that ticket there, as it
# did before; what it may do then is for the roles and the road's own checks.
_REPORT = "/api/projects/{slug}/reports/{number}"
ROADS: Mapping[tuple[str, str], tuple[str, str]] = {
    ("PATCH", "/api/releases/{release_id}"): ("release.edit", "release"),
    ("POST", "/api/releases/{release_id}/publish"): ("release.publish", "release"),
    ("PATCH", "/api/comments/{comment_id}"): ("comment.edit_own", "comment"),
    ("DELETE", "/api/comments/{comment_id}"): ("comment.delete", "comment"),
    ("PATCH", _REPORT): ("project.reports_change", "report"),
    ("DELETE", _REPORT): ("project.reports_change", "report"),
    ("POST", f"{_REPORT}/archive"): ("project.reports_change", "report"),
    ("POST", f"{_REPORT}/restore"): ("project.reports_change", "report"),
    ("PATCH", f"{_REPORT}/comments/{{comment_id}}"): (
        "project.report_comment_edit",
        "report_comment",
    ),
    ("DELETE", f"{_REPORT}/comments/{{comment_id}}"): ("project.reports_change", "report_comment"),
    ("POST", "/api/milestones/{ref}/attach"): ("milestone.members", "milestone"),
}


def on_road(
    reader: Reader, agent_id: str, method: str, template: str, params: Mapping[str, Any]
) -> str | None:
    """The tie that lets this agent use this route for the thing that its path names."""
    action, kind = ROADS.get((method, template), ("", ""))
    if kind == "release":
        thing = str(params["release_id"])
    elif kind in ("comment", "report_comment"):
        thing = str(params["comment_id"])
    elif kind == "milestone":
        from crewhub_loops.domain.milestones import get_milestone  # noqa: PLC0415 - import cycle

        thing = str(get_milestone(reader, str(params["ref"]))["id"])
    elif kind == "report":
        row = reader.query_one(
            "SELECT r.id FROM reports r JOIN projects p ON p.id = r.project_id"
            " WHERE p.slug = ? AND r.number = ?",
            (params["slug"], params["number"]),
        )
        if row is None:
            return None
        thing = str(row["id"])
    else:
        return None
    return held(reader, agent_id, action, (kind, thing))


def active(name: str) -> bool:
    return any(t.active for t in TIES if t.name == name)
