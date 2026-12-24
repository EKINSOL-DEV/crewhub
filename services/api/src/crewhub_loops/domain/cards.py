"""Batch lookups for rendering board and list pages without per-ticket queries."""

import sqlite3
from dataclasses import dataclass, field

from crewhub_loops.contracts.tickets import PluginStatusOut
from crewhub_loops.domain import outside, plugin_status
from crewhub_loops.domain.comments import comment_counts
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.progress import working_tickets
from crewhub_loops.domain.relations import blocked_ids
from crewhub_loops.domain.subtasks import counts as subtask_counts
from crewhub_loops.domain.subtasks import open_children
from crewhub_loops.domain.tickets import labels_by_ticket
from crewhub_loops.domain.watchdog_read import watch_rows


@dataclass
class CardExtras:
    """Everything a `TicketCard`/`TicketSummary` needs besides the ticket row, by ticket id."""

    links: dict[str, list[sqlite3.Row]] = field(default_factory=dict)
    labels: dict[str, list[sqlite3.Row]] = field(default_factory=dict)
    comment_counts: dict[str, int] = field(default_factory=dict)
    attachment_counts: dict[str, int] = field(default_factory=dict)
    principals: dict[str, sqlite3.Row] = field(default_factory=dict)  # id, kind, display_name
    projects: dict[str, sqlite3.Row] = field(default_factory=dict)  # by project id (slug, key)
    working: set[str] = field(
        default_factory=set
    )  # ids of tickets whose agent (or its worker) works
    stalls: dict[str, sqlite3.Row] = field(default_factory=dict)  # open `ticket_watch` rows
    milestones: dict[str, sqlite3.Row] = field(
        default_factory=dict
    )  # by milestone id (+ project_key)
    blocked: set[str] = field(default_factory=set)  # ids blocked by a relation (T64)
    overridden: set[str] = field(default_factory=set)  # ids a person gave rule overrides (CL-115)
    parent_keys: dict[str, str] = field(
        default_factory=dict
    )  # a subtask's id -> its parent's key (CL-111)
    subtasks: dict[str, dict[str, int]] = field(
        default_factory=dict
    )  # a parent's id -> {total, done}
    open_questions: dict[str, int] = field(
        default_factory=dict
    )  # a ticket's id -> its questions nobody answered yet (CL-272)
    plugin_status: dict[str, PluginStatusOut] = field(default_factory=dict)  # CL-854
    outside: frozenset[str] = frozenset()  # ids of tickets that began as a request (CL-856)
    unread: set[str] = field(
        default_factory=set
    )  # ids with a comment newer than the person's read mark (CL-524 S3)


def _marks(values: list[str]) -> str:
    return ", ".join("?" for _ in values)


def unread_ids(reader: Reader, person_id: str, ticket_ids: list[str]) -> set[str]:
    """CL-524 S3: the tickets with a comment newer than the person's read mark, in ONE query
    (the mark joined to the ticket's comments). No mark means not new (the board is not full of
    dots when the marks start); a person's own comments, a system line, a deleted comment and the
    Grill card's questions and answers (not in the thread) never make a ticket unread."""
    return {
        str(r["ticket_id"])
        for r in reader.query(
            "SELECT r.ticket_id FROM ticket_reads r"  # noqa: S608
            f" WHERE r.user_id = ? AND r.ticket_id IN ({_marks(ticket_ids)}) AND EXISTS ("
            " SELECT 1 FROM comments c WHERE c.ticket_id = r.ticket_id"
            " AND c.rowid > r.read_up_to AND c.kind = 'normal' AND c.deleted_at IS NULL"
            " AND c.author_id <> r.user_id"
            " AND c.id NOT IN (SELECT question_comment_id FROM ticket_grill"
            " WHERE ticket_id = r.ticket_id AND question_comment_id IS NOT NULL)"
            " AND c.id NOT IN (SELECT answer_comment_id FROM ticket_grill"
            " WHERE ticket_id = r.ticket_id AND answer_comment_id IS NOT NULL))",
            (person_id, *ticket_ids),
        )
    }


def card_extras(
    reader: Reader, tickets: list[sqlite3.Row], person_id: str | None = None
) -> CardExtras:
    """One query per kind for all `tickets` (rows of the `tickets` table). `person_id` is the
    signed-in PERSON (never an agent, a reader or a viewer): only then `unread` is filled."""
    ids = [str(t["id"]) for t in tickets]
    out = CardExtras()
    if not ids:
        return out
    out.labels = labels_by_ticket(reader, ids)
    out.outside = outside.tickets(reader, ids)
    out.plugin_status = plugin_status.by_ticket(reader, ids)
    if person_id is not None:
        out.unread = unread_ids(reader, person_id, ids)
    out.comment_counts = {tid: n for tid, n in comment_counts(reader, ids).items()}
    out.links = {tid: [] for tid in ids}
    for row in reader.query(
        f"SELECT * FROM links WHERE ticket_id IN ({_marks(ids)}) ORDER BY rowid",  # noqa: S608
        tuple(ids),
    ):
        out.links[str(row["ticket_id"])].append(row)
    out.attachment_counts = {
        str(r["ticket_id"]): int(r["n"])
        for r in reader.query(
            f"SELECT ticket_id, count(*) AS n FROM attachments WHERE ticket_id IN ({_marks(ids)})"  # noqa: S608
            " AND deleted_at IS NULL GROUP BY ticket_id",
            tuple(ids),
        )
    }
    people = sorted(
        {
            str(t[col])
            for t in tickets
            for col in (
                "assignee_id",
                "waiting_on_id",
                "created_by",
                "parked_by",
                "parked_kept_for",
            )
            if t[col] is not None
        }
    )
    if people:
        out.principals = {
            str(r["id"]): r
            for r in reader.query(
                f"SELECT id, kind, display_name FROM principals WHERE id IN ({_marks(people)})",  # noqa: S608
                tuple(people),
            )
        }
    agent_tickets = [
        t
        for t in tickets
        if t["status"] == "in_progress"
        and t["assignee_id"] in out.principals
        and out.principals[t["assignee_id"]]["kind"] == "agent"
    ]
    if agent_tickets:
        out.working = working_tickets(reader, agent_tickets)
    # CL-111 S3: a parent shows as worked on while the lead of one of its In-progress subtasks works
    parents = [t for t in tickets if t["parent_id"] is None and str(t["id"]) not in out.working]
    kids = open_children(reader, [str(t["id"]) for t in parents])
    working_kids = [
        c
        for rows in kids.values()
        for c in rows
        if c["status"] == "in_progress" and c["assignee_id"] is not None
    ]
    if working_kids:
        live = working_tickets(reader, working_kids)
        out.working |= {
            pid for pid, rows in kids.items() if any(str(c["id"]) in live for c in rows)
        }
    out.stalls = watch_rows(reader, [str(t["id"]) for t in tickets if t["status"] == "in_progress"])
    milestone_ids = sorted(
        {str(t["milestone_id"]) for t in tickets if t["milestone_id"] is not None}
    )
    if milestone_ids:
        out.milestones = {
            str(r["id"]): r
            for r in reader.query(
                "SELECT m.id, m.number, m.title, m.state, p.key AS project_key FROM milestones m"  # noqa: S608
                f" JOIN projects p ON p.id = m.project_id WHERE m.id IN ({_marks(milestone_ids)})",
                tuple(milestone_ids),
            )
        }
    ids = [str(t["id"]) for t in tickets]
    if ids:
        out.overridden = {
            str(r["ticket_id"])
            for r in reader.query(
                "SELECT ticket_id FROM ticket_rule_overrides"  # noqa: S608
                f" WHERE ticket_id IN ({_marks(ids)})",
                tuple(ids),
            )
        }
    # CL-272: the questions that WAIT on a person: unanswered, not withdrawn (CL-813), on an open
    # ticket that waits on a user (a withdrawn wait, a partial send that handed the ball back, a
    # Done or archived ticket: none)
    out.open_questions = {
        str(r["ticket_id"]): int(r["n"])
        for r in reader.query(
            "SELECT g.ticket_id, count(*) AS n FROM ticket_grill g"  # noqa: S608
            " JOIN tickets t ON t.id = g.ticket_id"
            " JOIN principals p ON p.id = t.waiting_on_id AND p.kind = 'user'"
            " WHERE g.answer_comment_id IS NULL AND g.withdrawn_at IS NULL"
            " AND t.status != 'done' AND t.archived_at IS NULL"
            f" AND g.ticket_id IN ({_marks(ids)}) GROUP BY g.ticket_id",
            tuple(ids),
        )
    }
    out.blocked = blocked_ids(reader, [str(t["id"]) for t in tickets if t["status"] != "done"])
    parent_ids = sorted({str(t["parent_id"]) for t in tickets if t["parent_id"] is not None})
    if parent_ids:
        key_of = {
            str(r["id"]): str(r["key"])
            for r in reader.query(
                f"SELECT id, key FROM tickets WHERE id IN ({_marks(parent_ids)})",  # noqa: S608
                tuple(parent_ids),
            )
        }
        out.parent_keys = {
            str(t["id"]): key_of[str(t["parent_id"])] for t in tickets if t["parent_id"] is not None
        }
    out.subtasks = subtask_counts(reader, [str(t["id"]) for t in tickets if t["parent_id"] is None])
    project_ids = sorted({str(t["project_id"]) for t in tickets})
    out.projects = {
        str(r["id"]): r
        for r in reader.query(
            f"SELECT id, slug, key, name FROM projects WHERE id IN ({_marks(project_ids)})",  # noqa: S608
            tuple(project_ids),
        )
    }
    return out
