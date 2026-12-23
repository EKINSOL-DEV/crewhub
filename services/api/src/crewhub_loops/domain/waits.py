"""A question to a person parks the ticket on them (CL-134, design tasks/CL-134-design-note.md).

Two ways to ask, both ending in `tickets.waiting_on_id = person` and a `ticket.updated`
(`reason: "question"`, so the person's `waiting_on_me` notification fires):

* a **question card**, `POST /api/tickets/{ref}/progress` with `kind: question` and `addressee`
  (`crewhub ticket progress REF --kind question --on PERSON`); without `addressee` the ticket's
  creator is asked when that is a person, else the request is refused (no silent default);
* a **question comment** by an agent: a line whose leading `@mentions` are followed by `VRAAG`,
  `QUESTION` or `Q:` (`@owner VRAAG will it ship?`). The first mentioned person is asked. A `?` on
  its own never counts, and neither does a mention inside a code span or block.

Only the ticket's assignee, the project's lead or an operator agent may ask; for another agent's
comment this is simply a plain comment. A person asked is an enabled user other than the asker;
a ticket that already waits on another person is left alone (a person decides), and a Done,
archived or held ticket waits on nobody. The wait clears as before: the person's reply (any open
status, `comments._in_progress_reply`/`_review_reply`), `ticket wait --on none` (`ticket withdraw`),
a move to Done. A person's own comment never asks (v1).
"""

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import role_asks
from crewhub_loops.domain.activity import excerpt
from crewhub_loops.domain.common import Reader, load_party
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.routing import MENTION_RE
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tickets import get_ticket, require_active
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import Entry, authorize

# `@a @b VRAAG ...`, `@a, QUESTION: ...`, `@a Q: ...`: mentions first, then the marker.
_QUESTION_LINE = re.compile(
    r"^\s*(?P<mentions>(?:@[a-z0-9][a-z0-9-]{1,31}[\s,;:]+)+)(?:(?:vraag|question)\b|q:)",
    re.IGNORECASE,
)


def _is_lead(reader: Reader, actor_id: str, project_id: str) -> bool:
    lead = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    return lead is not None and lead["lead_id"] == actor_id


def _is_operator(reader: Reader, actor_id: str) -> bool:
    agent = reader.query_one("SELECT is_operator FROM agents WHERE principal_id = ?", (actor_id,))
    return agent is not None and bool(agent["is_operator"])


def _is_member_agent(reader: Reader, actor_id: str, ticket: sqlite3.Row) -> bool:
    """The lead or a member agent of the ticket's project, now. Only the asker's own claim to
    withdraw uses it; the assignee and the lead need no membership row (`agent_projects` is
    informational: a project may have none, CL-150)."""
    if _is_lead(reader, actor_id, ticket["project_id"]):
        return True
    return (
        reader.query_one(
            "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
            (actor_id, ticket["project_id"]),
        )
        is not None
    )


def may_ask(reader: Reader, actor_id: str, ticket: sqlite3.Row) -> bool:
    """An enabled agent that is the ticket's CURRENT assignee (the assignment itself gives standing,
    with no `agent_projects` row: CL-150), the project's lead (`projects.lead_id`) or an operator.
    Anyone else, a project member included, is refused. A stale assignment of an agent removed from
    the project does not arise: removing a member hands its open tickets to the lead (CL-152)."""
    party = load_party(reader, actor_id)
    if party is None or party.kind != "agent" or party.disabled:
        return False
    return (
        actor_id == ticket["assignee_id"]
        or _is_lead(reader, actor_id, ticket["project_id"])
        or _is_operator(reader, actor_id)
    )


def is_person(reader: Reader, principal_id: str | None) -> bool:
    """A person (a `users` row), enabled or not: another person's wait is never overwritten."""
    if principal_id is None:
        return False
    return (
        reader.query_one("SELECT 1 FROM users WHERE principal_id = ?", (principal_id,)) is not None
    )


def enabled_person(reader: Reader, principal_id: str | None) -> bool:
    if principal_id is None:
        return False
    row = reader.query_one(
        "SELECT 1 FROM users WHERE principal_id = ? AND disabled = 0", (principal_id,)
    )
    return row is not None


_SKIPPED_BLOCKS = {"blockquote", "codeBlock"}


def _inline_lines(content: object) -> list[str]:
    """The lines of one text block: text without `code` marks, a `mention` node as `@id`, a hard
    break ending a line."""
    lines = [""]
    for node in content if isinstance(content, list) else []:
        if not isinstance(node, dict):
            continue
        kind = node.get("type")
        if kind == "hardBreak":
            lines.append("")
        elif kind == "text":
            marks = node.get("marks")
            coded = isinstance(marks, list) and any(
                isinstance(m, dict) and m.get("type") == "code" for m in marks
            )
            # code is dropped but leaves a barrier: "@mem`x`ber Q:" is never "@member Q:"
            lines[-1] += " " if coded else str(node.get("text", ""))
        elif kind == "mention":
            attrs = node.get("attrs")
            if isinstance(attrs, dict) and isinstance(attrs.get("id"), str):
                lines[-1] += "@" + attrs["id"]
    return lines


def question_lines(doc: object) -> list[str]:
    """The lines a question may stand on, read from the rich document: every text block that is
    not inside a blockquote or a code block, without its code marks (so `> @member Q: x` and a
    fenced question are no question)."""
    out: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict) and node.get("type") not in _SKIPPED_BLOCKS:
            if node.get("type") in ("paragraph", "heading"):
                out.extend(_inline_lines(node.get("content")))
            else:
                walk(node.get("content"))

    walk(doc)
    return out


def _plain_lines(body_text: str) -> list[str]:
    """Without a document: the text's lines, minus `>` quotes and fenced code."""
    out: list[str] = []
    fenced = False
    for line in body_text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and not line.lstrip().startswith(">"):
            out.append(line)
    return out


def addressee_of_comment(
    reader: Reader, actor_id: str, body_text: str, doc: object = None
) -> str | None:
    """The person a question comment asks, or None: the first enabled person (not the author)
    mentioned on a line of the form `@person VRAAG|QUESTION|Q: ...` (on that same line, outside
    quotes and code)."""
    lines = question_lines(doc) if isinstance(doc, dict) else _plain_lines(body_text)
    for line in lines:
        found = _QUESTION_LINE.match(line)
        if found is None:
            continue
        for handle in MENTION_RE.findall(found.group("mentions")):
            if handle != actor_id and enabled_person(reader, handle):
                return str(handle)
    return None


def _is_open(ticket: sqlite3.Row) -> bool:
    return (
        ticket["status"] != "done" and ticket["archived_at"] is None and ticket["held_at"] is None
    )


@dataclass(frozen=True, slots=True)
class AskerIntent:
    """The question a caller checked. A generic scope carries no such evidence."""

    ticket_id: str
    asker_id: str
    person_id: str
    action: Literal[
        "comment.create", "card.ask", "ticket.progress", "ask_person", "ticket.set_wait"
    ]

    def matches(self, ticket_id: str, asker_id: str, person_id: str | None) -> bool:
        if not person_id or person_id == asker_id:
            return False
        if (self.ticket_id, self.asker_id, self.person_id) != (
            ticket_id,
            asker_id,
            person_id,
        ):
            return False
        if asker_id == "system":
            return self.action == "ask_person"
        return self.action in ("comment.create", "card.ask", "ticket.progress", "ticket.set_wait")


def _wait_intent(
    tx: Tx,
    ticket_id: str,
    waiting_on: str | None,
    action: Literal[
        "ticket.withdraw_wait",
        "ticket.progress",
        "ask_person",
        "ticket.set_wait",
        "comment.create",
        "card.ask",
        "card.answer",
        "card.withdraw",
    ],
    *,
    bookkeeping: bool = False,
) -> TicketChange | None:
    """The wait change includes migration 046. Only a version bump needs bookkeeping."""
    if not tx.write_journal_on:
        return None
    actions = (action,)
    columns = frozenset({"wait", "bookkeeping"}) if bookkeeping else frozenset({"wait"})
    entry = Entry("tickets", "update", ticket_id, columns=columns, actions=actions)
    return TicketChange(tx.write_identity, entry, {"waiting_on_id": waiting_on}, bump=bookkeeping)


def park_for_question(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    person_id: str,
    *,
    action: Literal["comment.create", "card.ask", "ticket.progress"],
) -> bool:
    """Only the wait change bumps the version. An automation uses park_on independently."""
    intent = (
        AskerIntent(str(ticket["id"]), actor_id, person_id, action)
        if tx.write_journal_on and action in ("comment.create", "card.ask", "ticket.progress")
        else None
    )
    return park_on(tx, ticket, actor_id, person_id, intent=intent)


def park_for_progress(tx: Tx, ticket: sqlite3.Row, actor_id: str, person_id: str) -> bool:
    return park_for_question(tx, ticket, actor_id, person_id, action="ticket.progress")


def park_on(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    person_id: str,
    *,
    flag: dict[str, Any] | None = None,
    intent: AskerIntent | None = None,
) -> bool:
    """Set the wait on `person_id`; True when it changed. Nothing when the ticket is not open,
    already waits on that person, or waits on another person. `flag` (an automation's) goes into
    the event payload."""
    if not _is_open(ticket) or ticket["waiting_on_id"] == person_id:
        return False
    if is_person(tx, ticket["waiting_on_id"]):
        return False  # another person's wait, enabled or not: a person decides
    ticket_id = str(ticket["id"])
    if (
        not isinstance(intent, AskerIntent)
        or intent.action == "ticket.set_wait"
        or not intent.matches(ticket_id, actor_id, person_id)
    ):
        intent = None
    change = (
        _wait_intent(tx, ticket_id, person_id, intent.action, bookkeeping=True)
        if intent is not None
        else None
    )
    change_ticket(tx, ticket_id, {"waiting_on_id": person_id}, intent=change)
    record_asker(tx, ticket_id, actor_id, person_id=person_id, intent=intent)
    tx.add_history(ticket_id, actor_id, "waiting_on", ticket["waiting_on_id"], person_id)
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={"changed": ["waiting_on"], "reason": "question", **(flag or {})},
    )
    return True


def record_asker(
    tx: Tx,
    ticket_id: str,
    asker_id: str,
    *,
    person_id: str | None = None,
    intent: AskerIntent | None = None,
) -> None:
    """Put `asker_id` on record as the asker of the ticket's wait, right after the write that set
    it (the trigger of migration 046 cleared the previous asker with the change)."""
    # Never borrow an enclosing action, even when it also covers this ticket's wait.
    # An empty inner scope observes an unsupported write without changing its outcome.
    actions: tuple[str, ...] = ()
    effects: tuple[Entry, ...] = ()
    if (
        tx.write_journal_on
        and isinstance(intent, AskerIntent)
        and intent.matches(ticket_id, asker_id, person_id)
    ):
        actions = (intent.action,)
        effects = (
            Entry("tickets", "update", ticket_id, columns=frozenset({"wait"}), actions=actions),
        )
    with authorize(tx, actions, effects):
        tx.execute("UPDATE tickets SET waiting_asker_id = ? WHERE id = ?", (asker_id, ticket_id))


def check_agent_wait_change(
    reader: Reader, actor_id: str, ticket: sqlite3.Row, new_id: str | None
) -> bool:
    """The one rule for a wait an AGENT changes through `PATCH /api/tickets/{ref}` (and so `ticket
    wait --on`, `ticket done`): clearing or replacing an existing PERSON-wait follows
    `may_withdraw`;
    setting a wait on a PERSON follows the ask rules (a current member, an enabled person). Returns
    True when the new wait is a person-wait the caller must put on record (`record_asker`). A
    person's own PATCH is not checked here; an agent handing the ticket to an agent is free."""
    party = load_party(reader, actor_id)
    if party is None or party.kind != "agent":
        return False
    if is_person(reader, ticket["waiting_on_id"]) and not may_withdraw(reader, actor_id, ticket):
        raise ApiError(
            "forbidden",
            "Only the one who asked, the project lead, an operator, an admin or the person"
            " asked may change a person's wait",
        )
    if is_person(reader, new_id):
        if not may_ask(reader, actor_id, ticket):
            raise ApiError(
                "forbidden",
                "Only the ticket's assignee, the project lead or an operator may wait on a person",
                {"field": "waitingOnId"},
            )
        if not enabled_person(reader, new_id):
            raise ApiError(
                "validation_error", "The person is not enabled", {"field": "waitingOnId"}
            )
        return True
    return False


def ask_in_comment(
    tx: Tx, ticket: sqlite3.Row, actor_id: str, body_text: str, doc: object = None
) -> bool:
    """Called for an agent's normal comment: park the ticket on the person it asks, if any."""
    if not may_ask(tx, actor_id, ticket):
        return False
    person = addressee_of_comment(tx, actor_id, body_text, doc)
    return person is not None and park_for_question(
        tx, ticket, actor_id, person, action="comment.create"
    )


def card_addressee(reader: Reader, ticket: sqlite3.Row, addressee: str | None) -> str:
    """Who a question card asks: `addressee`, else the ticket's creator when that is a person.
    Refused (400) when neither is an enabled person: there is no silent default."""
    person = addressee if addressee is not None else str(ticket["created_by"])
    if enabled_person(reader, person):
        return person
    raise ApiError(
        "validation_error",
        "A question needs a person to ask: pass --on <person>"
        if addressee is None
        else "The addressee is not an enabled person",
        {"field": "addressee"},
    )


AUTOMATION_ASKER = "system"  # the principal automations act as (CL-312)


def ask_with_card(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    addressee: str | None,
    *,
    automation: bool = False,
) -> str:
    """The question card: validate everything before the line is stored (403 for an agent that
    may not ask, 409 for a Done or held ticket) and return the person asked.

    The ONE named exception (CL-312 7b): the automation's own road (`automation=True` AND the actor
    is `system`) passes the `may_ask` check, because `system` is no agent. Every other check stays:
    the ticket must be open, the addressee an enabled person. No other caller can set the flag
    by accident: a route never does (a test pins this)."""
    if not (automation and actor_id == AUTOMATION_ASKER) and not may_ask(tx, actor_id, ticket):
        raise ApiError(
            "forbidden",
            "Only the ticket's assignee, the project lead or an operator may ask a person",
        )
    if not _is_open(ticket):
        raise ApiError("conflict", "A Done or held ticket waits on nobody: it cannot ask")
    return card_addressee(tx, ticket, addressee)


def may_withdraw(reader: Reader, actor_id: str, ticket: sqlite3.Row) -> bool:
    """Who takes a wait back: the person waited on, an admin; an agent only when it is the ticket's
    current assignee (CL-150), the project's lead, an operator, or the asker while it is still a
    member of the project."""
    party = load_party(reader, actor_id)
    if party is None:
        return False
    if party.kind == "user":
        user = reader.query_one(
            "SELECT role, disabled FROM users WHERE principal_id = ?", (actor_id,)
        )
        return (
            user is not None
            and not user["disabled"]
            and (user["role"] == "admin" or actor_id == ticket["waiting_on_id"])
        )
    if party.kind != "agent" or party.disabled:
        return False
    if (
        actor_id == ticket["assignee_id"]
        or _is_operator(reader, actor_id)
        or _is_lead(reader, actor_id, ticket["project_id"])
    ):
        return True
    return actor_id == ticket["waiting_asker_id"] and _is_member_agent(reader, actor_id, ticket)


def withdraw(tx: Tx, ref: str, actor_id: str) -> sqlite3.Row:
    """`POST /api/tickets/{ref}/withdraw`: the ticket waits on nobody (a withdrawn question).
    403 for anyone `may_withdraw` refuses; a ticket that waits on nobody is returned as it is."""
    ticket = get_ticket(tx, ref)
    require_active_project(tx, str(ticket["project_id"]))
    require_active(ticket)
    if ticket["waiting_on_id"] is None:
        return ticket
    if not may_withdraw(tx, actor_id, ticket):
        raise ApiError(
            "forbidden",
            "Only the one who asked, the project lead, an operator, an admin or the person"
            " asked may take a wait back",
        )
    role_asks.ask(
        tx,
        actor_id,
        "ticket.withdraw_wait",
        str(ticket["project_id"]),
        on=("ticket", str(ticket["id"])),
    )
    return clear_withdrawn(tx, ticket, actor_id, action="ticket.withdraw_wait")


def clear_withdrawn(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    *,
    action: Literal["ticket.withdraw_wait", "card.withdraw"],
) -> sqlite3.Row:
    """The ticket waits on nobody because a question was taken back: the wait, its history row and
    a `ticket.updated` with `reason: "withdrawn"`. The caller decided that `actor_id` may."""
    ticket_id = str(ticket["id"])
    # Question rounds share the clear operation, but have their own catalogue action.
    change = (
        _wait_intent(tx, ticket_id, None, action, bookkeeping=True)
        if action in ("ticket.withdraw_wait", "card.withdraw")
        else None
    )
    change_ticket(tx, ticket_id, {"waiting_on_id": None}, intent=change)
    tx.add_history(ticket_id, actor_id, "waiting_on", ticket["waiting_on_id"], None)
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={"changed": ["waiting_on"], "reason": "withdrawn"},
    )
    return get_ticket(tx, ticket_id)


def may_withdraw_round(reader: Reader, actor_id: str, ticket: sqlite3.Row, asker_id: str) -> bool:
    """CL-813: who takes ONE round of questions back: the agent that asked it while it is still a
    member of the project or the ticket's assignee, the project's lead, an operator, or an admin
    person.
    Not the assignee for a round it did not ask, and not the person asked: they answer, or leave
    it."""
    party = load_party(reader, actor_id)
    if party is None:
        return False
    if party.kind == "user":
        user = reader.query_one(
            "SELECT role, disabled FROM users WHERE principal_id = ?", (actor_id,)
        )
        return user is not None and not user["disabled"] and user["role"] == "admin"
    if party.kind != "agent" or party.disabled:
        return False
    if _is_lead(reader, actor_id, ticket["project_id"]) or _is_operator(reader, actor_id):
        return True
    # the asker keeps its standing while it is a member, or still the ticket's assignee (the
    # assignment itself gives standing, CL-150)
    return actor_id == asker_id and (
        actor_id == ticket["assignee_id"] or _is_member_agent(reader, actor_id, ticket)
    )


# -- what a waiting person is asked (CL-142) -------------------------------------------------

QUESTION_CHARS = (
    200  # the longest a question card is; a longer comment line is cut to this at a word
)
_PAGE = 100  # comments read per page while looking for the latest question


@dataclass(frozen=True)
class AskedQuestion:
    text: str
    author_id: str
    at: str


def _question_of_comment(
    person_id: str, author_id: str, body_json: str, body_text: str
) -> str | None:
    """The question a comment puts to `person_id`: the text after the marker on the first line of
    the form `@person VRAAG|QUESTION|Q: ...` that mentions them (outside quotes and code)."""
    if author_id == person_id:
        return None
    try:
        body = json.loads(body_json)  # `{v, profile, doc}`: the rich document is under `doc`
    except ValueError:
        body = None
    doc = body.get("doc") if isinstance(body, dict) else None
    lines = question_lines(doc) if isinstance(doc, dict) else _plain_lines(body_text)
    for line in lines:
        found = _QUESTION_LINE.match(line)
        if found is None or person_id not in MENTION_RE.findall(found.group("mentions")):
            continue
        text = excerpt(line[found.end() :].lstrip(" :,;-\u2013\u2014"), QUESTION_CHARS)
        if text:
            return text
    return None


def _latest_question_of(
    reader: Reader, ticket_id: str, person_id: str, after: str, *, inclusive: bool
) -> AskedQuestion | None:
    """The newest question put to `person_id` on one ticket after `after`: the latest question card
    and the newest comment line that asks them, whichever is later. A round has its own addressee,
    so a marker in its question text never makes a separate ask, even after withdrawal. No cutoff:
    the comments since `after` are paged newest first until one asks."""
    cmp = ">=" if inclusive else ">"
    best: AskedQuestion | None = None
    card = reader.query_one(
        "SELECT agent_id, text, created_at FROM ticket_progress"  # noqa: S608
        f" WHERE ticket_id = ? AND kind = 'question' AND created_at {cmp} ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id, after),
    )
    if card is not None:
        text = excerpt(str(card["text"]), QUESTION_CHARS)
        if text:
            best = AskedQuestion(text, str(card["agent_id"]), str(card["created_at"]))
    offset = 0
    while True:
        rows = reader.query(
            "SELECT author_id, body_json, body_text, created_at FROM comments"  # noqa: S608
            " WHERE ticket_id = ? AND kind = 'normal' AND deleted_at IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM ticket_grill WHERE question_comment_id = comments.id)"
            f" AND created_at {cmp} ? ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (ticket_id, after, _PAGE, offset),
        )
        for c in rows:
            text = _question_of_comment(
                person_id, str(c["author_id"]), str(c["body_json"]), str(c["body_text"])
            )
            if text:
                if best is None or str(c["created_at"]) > best.at:
                    best = AskedQuestion(text, str(c["author_id"]), str(c["created_at"]))
                return best
        if len(rows) < _PAGE:
            return best
        offset += _PAGE


def latest_questions(
    reader: Reader, person_id: str, ticket_ids: list[str]
) -> dict[str, AskedQuestion]:
    """What each of these tickets asks `person_id`, for the Waiting page: only for an open ticket
    in an active project that waits ON THAT PERSON (the question is addressed to them, nobody
    else's business), and only a question put during the CURRENT wait. The current wait began at
    the latest `waiting_on` change to that person; what it asks was put after the previous change
    to the wait ended (the question and the change that parks the ticket are one request), so a
    question of an earlier wait is never shown, however recent. A ticket made waiting from the
    start, or a wait set without a question, asks nothing. The text is one clean line of at most
    `QUESTION_CHARS`."""
    ids = list(dict.fromkeys(ticket_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    open_rows = reader.query(
        "SELECT t.id, t.created_at FROM tickets t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        f" WHERE t.id IN ({marks}) AND t.waiting_on_id = ? AND t.status != 'done'"
        " AND t.archived_at IS NULL AND t.held_at IS NULL AND p.archived_at IS NULL",
        (*ids, person_id),
    )
    found: dict[str, AskedQuestion] = {}
    for row in open_rows:
        tid = str(row["id"])
        changes = reader.query(
            "SELECT new, ts FROM ticket_history WHERE ticket_id = ? AND field = 'waiting_on'"
            " ORDER BY id DESC LIMIT 2",
            (tid,),
        )
        if not changes or changes[0]["new"] != json.dumps(person_id):
            continue  # made waiting from the start, or the history does not show this wait
        if len(changes) > 1:
            after, inclusive = str(changes[1]["ts"]), False
        else:
            after, inclusive = str(row["created_at"]), True
        asked = _latest_question_of(reader, tid, person_id, after, inclusive=inclusive)
        if asked is not None:
            found[tid] = asked
    return found


def who_asked_meanwhile(reader: Reader, ticket: sqlite3.Row, person_id: str) -> str | None:
    """Who asked `person_id` something while the ticket waited on them by their own hand, so that
    the wait names no asker. A card is not looked at (`card_is_open`)."""
    ticket_id = str(ticket["id"])
    known = reader.query_one(
        "SELECT 1 FROM ticket_history WHERE ticket_id = ? AND field = 'waiting_on'", (ticket_id,)
    )
    asked = (
        latest_questions(reader, person_id, [ticket_id]).get(ticket_id)
        if known is not None
        else _latest_question_of(  # it waited on them from the start
            reader, ticket_id, person_id, str(ticket["created_at"]), inclusive=True
        )
    )
    return None if asked is None else asked.author_id


def card_is_open(reader: Reader, ticket_id: str) -> bool:
    """A question on a card of this ticket still waits for its answer."""
    return (
        reader.query_one(
            "SELECT 1 FROM ticket_grill WHERE ticket_id = ? AND sent_at IS NULL"
            " AND withdrawn_at IS NULL LIMIT 1",
            (ticket_id,),
        )
        is not None
    )


def works_on(reader: Reader, agent_id: str, ticket: sqlite3.Row) -> bool:
    """A member agent or the lead of the project, now, or the assignee when that counts
    (`given_by`): not one that was taken out of the project since. An operator is none of these by
    its flag alone."""
    from crewhub_loops.auth import write_boundary  # noqa: PLC0415 - import cycle

    return _is_member_agent(reader, agent_id, ticket) or (
        agent_id == ticket["assignee_id"]
        and write_boundary.given_by(reader, agent_id, ticket, "assignee")
        in write_boundary.GIVEN_COUNTS
    )


def set_wait(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    new_id: str | None,
    put_on_record: bool,
    *,
    explicit_move: bool = False,
    card_action: Literal["card.answer", "card.withdraw"] | None = None,
) -> sqlite3.Row:
    """Write a wait that `check_agent_wait_change` already allowed, inside the caller's
    transaction (the move of `ticket done`): the row, history, one `ticket.updated`, and the asker
    when an agent put a person-wait. Nothing when it does not change."""
    if ticket["waiting_on_id"] == new_id:
        return ticket
    ticket_id = str(ticket["id"])
    # A card hands the wait back to its asking agent without a version bump or a new asker.
    # Only an explicit board wait can also put an asker on record here.
    change = None
    if explicit_move and card_action is None:
        change = _wait_intent(tx, ticket_id, new_id, "ticket.set_wait")
    elif (
        not explicit_move and card_action in ("card.answer", "card.withdraw") and not put_on_record
    ):
        change = _wait_intent(tx, ticket_id, new_id, card_action)
    change_ticket(tx, ticket_id, {"waiting_on_id": new_id}, bump=False, intent=change)
    if put_on_record:
        intent = (
            AskerIntent(ticket_id, actor_id, new_id, "ticket.set_wait")
            if tx.write_journal_on and explicit_move and card_action is None and new_id is not None
            else None
        )
        record_asker(tx, ticket_id, actor_id, person_id=new_id, intent=intent)
    tx.add_history(ticket_id, actor_id, "waiting_on", ticket["waiting_on_id"], new_id)
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={"changed": ["waiting_on"]},
    )
    return get_ticket(tx, ticket_id)
