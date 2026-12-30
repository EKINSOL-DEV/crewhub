"""CL-152: an agent that is removed from a project hands back its open tickets there.

Called from `agents.set_membership` in the SAME transaction as the membership row's delete and
its audit entry, so the removal and the handling commit together or not at all. Only a row that
existed is a removal: an agent with no `agent_projects` row (the CL-150 case) is never "removed"
and keeps its assignments.

What is handled, per ticket of the project that is assigned to the agent, not Done and not
archived (held ones and subtasks included):

- it is handed to the project's lead when that is another, enabled principal; else it is
  unassigned;
- exactly what an ordinary reassignment writes: `version`, `updated_at`, one `assignee` history
  row by the ACTOR (the person who ended the membership, or the agent that did it for a person),
  one `ticket.updated` event, and for a subtask the parent's note. A removal an agent makes for
  a person (a delegation, AG6) says so: its events, the parent's and the delivery's, carry
  `onBehalfOf` and `delegationId`, as every event of a delegated write does;
- an `assigned` delivery to an agent lead for a ticket in progress or in review, and for no other
  status (nobody waits on a backlog or planned ticket, and a held one wakes nobody); in an archived
  project (CL-957) the tickets are handed over all the same, and no agent is woken;
- the deliveries to the removed agent for this project's tickets that nobody started end as
  `obsolete` (`agent_removed`); a started one keeps its own receipt handling;
- CL-502: its unstarted `report_comment` deliveries on this project's reports end `obsolete`
  (`agent_removed`) too (counted in `settledDeliveries`). Nothing moves here: an agent that is
  removed is not the lead. The MOVE is `hand_lead_report_comments`, when the project's lead is
  replaced (`projects.update_project`).

Not handled, on purpose: a wait the agent asked (a question to a person, kept; the asker loses
the right to take it back because it is no longer a member), a wait ON the agent (named in the
result, for the audit), milestone owner, release carrier and the agent-action queue.
"""

import sqlite3
from dataclasses import dataclass, field

from crewhub_loops.domain import delegations, subtasks
from crewhub_loops.domain.common import create_deliveries, load_party, require_party
from crewhub_loops.domain.deliveries import report_comment_gone, settle_obsolete
from crewhub_loops.domain.routing import route_assignment
from crewhub_loops.domain.ticket_write import Assignment, change_assignee
from crewhub_loops.domain.tx import Tx

AGENT_REMOVED = "agent_removed"
WAKE_STATUSES = frozenset({"in_progress", "review"})
# The deliveries that are work on a ticket of the project are the kinds that declare it
# (`leaves_with_agent == "work"`); a `dm` or `lane` one belongs to no project, and a `release` one
# is the release carrier's.
_UNSTARTED = "(d.state = 'pending' OR (d.state = 'claimed' AND d.attempt_started_at IS NULL))"


@dataclass
class Handoff:
    handed: list[str] = field(default_factory=list)  # ticket keys now assigned to the lead
    unassigned: list[str] = field(default_factory=list)  # ticket keys left without an assignee
    waiting_on_agent: list[str] = field(default_factory=list)  # open tickets waiting ON the agent
    settled_deliveries: int = 0

    @property
    def touched(self) -> bool:
        return bool(
            self.handed or self.unassigned or self.waiting_on_agent or self.settled_deliveries
        )


def _enabled_lead(tx: Tx, lead_id: str | None, agent_id: str) -> str | None:
    """The project's lead when it is another, enabled principal (an agent, or a person)."""
    if lead_id is None or lead_id == agent_id:
        return None
    party = load_party(tx, lead_id)
    if party is None or party.kind not in ("agent", "user") or party.disabled:
        return None
    if party.kind == "user":
        user = tx.query_one("SELECT disabled FROM users WHERE principal_id = ?", (lead_id,))
        if user is None or user["disabled"]:
            return None
    return lead_id


_REPORT_LINES = (
    "SELECT d.* FROM deliveries d JOIN reports r ON r.id = d.report_id"  # noqa: S608
    " WHERE d.recipient_id = ? AND r.project_id = ? AND d.reason = 'report_comment'"
    f" AND {_UNSTARTED}"  # (a constant of this module: no input)
)
# What a LEAD gets that an author or a mention does not: a PERSON's comment on a report somebody
# else wrote (`routing.route_report_comment`: the lead always hears a person; an agent's comment
# reaches only the agents it mentions).
_AS_LEAD = (
    " AND r.author_id != d.recipient_id AND EXISTS (SELECT 1 FROM report_comments c"
    " JOIN principals p ON p.id = c.author_id WHERE c.id = d.report_comment_id"
    " AND p.kind = 'user')"
)
LEAD_REPLACED = "lead_replaced"


def hand_lead_report_comments(
    tx: Tx, actor_id: str, project_id: str, old_lead_id: str, new_lead_id: str
) -> int:
    """CL-502: the project's lead was replaced. The old lead's unstarted `report_comment` deliveries
    it got AS THE LEAD (a person's comment on a report another wrote; never the ones it got as the
    report's author or by a mention) end `obsolete` (`lead_replaced`), and the new lead, when it is
    an agent, gets the line instead, once per comment. Same transaction as the change of lead.
    Returns how many lines the new lead got."""
    lead = load_party(tx, new_lead_id)
    handed = 0
    for row in tx.query(
        _REPORT_LINES + _AS_LEAD + " ORDER BY d.rowid",  # noqa: S608
        (old_lead_id, project_id),
    ):
        settle_obsolete(tx, row, actor_id, LEAD_REPLACED)
        if lead is None or lead.kind != "agent" or report_comment_gone(tx, row) is not None:
            continue
        comment = tx.query_one(
            "SELECT author_id FROM report_comments WHERE id = ?", (row["report_comment_id"],)
        )
        held = tx.query_one(
            "SELECT 1 FROM deliveries WHERE recipient_id = ? AND report_comment_id = ?"
            " AND state != 'obsolete'",  # a line that ended unsent is no line (A -> B -> A)
            (new_lead_id, row["report_comment_id"]),
        )
        if comment is None or comment["author_id"] == new_lead_id or held is not None:
            continue
        made = tx.add_report_delivery(
            int(row["event_seq"]),
            new_lead_id,
            str(row["report_id"]),
            str(row["report_comment_id"]),
        )
        if made is not None:
            handed += 1
    return handed


def open_tickets_of(tx: Tx, project_id: str, agent_id: str) -> tuple[list[sqlite3.Row], str | None]:
    """The tickets a removal hands over, and who gets them (None: nobody). The owner's card counts
    with it too (CL-949), so it says what the removal does."""
    project = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    lead_id = _enabled_lead(tx, None if project is None else project["lead_id"], agent_id)
    tickets = tx.query(
        "SELECT * FROM tickets WHERE project_id = ? AND assignee_id = ?"
        " AND archived_at IS NULL AND status != 'done' ORDER BY rowid",
        (project_id, agent_id),
    )
    return tickets, lead_id


def reassign_open_tickets(tx: Tx, actor_id: str, project_id: str, agent_id: str) -> Handoff:
    """Hand the agent's open tickets of the project to its lead, or unassign them (module text)."""
    result = Handoff()
    open_tickets, lead_id = open_tickets_of(tx, project_id, agent_id)
    lead = load_party(tx, lead_id)
    live = tx.query_one(
        "SELECT 1 FROM projects WHERE id = ? AND archived_at IS NULL", (project_id,)
    )
    actor = require_party(tx, actor_id)
    grant = delegations.attribution(tx, actor_id)  # a removal an agent made for a person (AG6)
    attribution = {} if grant is None else {"onBehalfOf": grant.user_id, "delegationId": grant.id}

    for ticket in open_tickets:
        ticket_id = str(ticket["id"])
        assignment = Assignment(
            tx.write_identity, ticket_id, actor_id, lead_id, ("project.members_remove",)
        )
        change_assignee(tx, ticket_id, actor_id, lead_id, assignment=assignment)
        seq = tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=ticket_id,
            # who it is assigned to now: the trigger "a ticket is assigned" reads it, as for a
            # manual reassignment (`new` None, no lead, is no assignment and fires nothing)
            payload={
                "changed": ["assignee"],
                "assignee": {"old": agent_id, "new": lead_id},
                **attribution,
            },
        )
        if subtasks.is_subtask(ticket):
            subtasks.note_change(
                tx,
                actor_id,
                str(ticket["parent_id"]),
                str(ticket["key"]),
                "assigned",
                agent_id,
                lead_id,
                attribution=attribution,
            )
        wakes = live is not None and ticket["held_at"] is None and ticket["status"] in WAKE_STATUSES
        if lead_id is not None and wakes:
            create_deliveries(tx, seq, ticket_id, route_assignment(actor=actor, new_assignee=lead))
        (result.handed if lead_id is not None else result.unassigned).append(str(ticket["key"]))
    from crewhub_loops.domain.delivery_kinds import reasons_leaving_with_agent  # noqa: PLC0415

    work_reasons = reasons_leaving_with_agent("work")
    marks = ",".join("?" * len(work_reasons))
    unsent_sql = (
        "SELECT d.* FROM deliveries d JOIN tickets t ON t.id = d.ticket_id"  # noqa: S608
        f" WHERE d.recipient_id = ? AND t.project_id = ? AND d.reason IN ({marks})"
        f" AND {_UNSTARTED}"  # (marks and a constant of this module: no input)
    )
    for row in tx.query(unsent_sql, (agent_id, project_id, *work_reasons)):
        settle_obsolete(tx, row, actor_id, AGENT_REMOVED)
        result.settled_deliveries += 1
    for row in tx.query(_REPORT_LINES + " ORDER BY d.rowid", (agent_id, project_id)):  # noqa: S608
        settle_obsolete(tx, row, actor_id, AGENT_REMOVED)  # CL-502: it is gone; the lead's own
        result.settled_deliveries += 1  # line of a comment is the lead's, nothing moves here
    result.waiting_on_agent = [
        str(r["key"])
        for r in tx.query(
            "SELECT key FROM tickets WHERE project_id = ? AND waiting_on_id = ?"
            " AND archived_at IS NULL AND status != 'done' ORDER BY rowid",
            (project_id, agent_id),
        )
    ]
    return result
