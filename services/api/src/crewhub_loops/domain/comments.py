"""Comments: threads on one ticket, edit/soft-delete with history, server-made system comments."""

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import write_boundary
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import role_asks, status_rules, takes_over, waits
from crewhub_loops.domain.common import (
    CheckTyped,
    Reader,
    auto_assign_lead,
    create_deliveries,
    decode_cursor,
    encode_cursor,
    judged_last,
    load_party,
    require_party,
    snippet,
)
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.routing import (
    Route,
    comment_mention_handles,
    extract_mention_handles,
    mark_copied_handles,
    retain_copied_handles,
    route_comment,
)
from crewhub_loops.domain.subtasks import is_subtask, note_change
from crewhub_loops.domain.ticket_write import Assignment, TicketChange, change_ticket
from crewhub_loops.domain.tickets import get_ticket, top_position
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

CommentHook = Callable[[Tx, sqlite3.Row], None]
CommentAction = Literal["comment.create", "card.ask", "card.answer", "card.withdraw"]


@dataclass(frozen=True)
class Stayed:
    """A ticket that an answer left in Review: who it waits on now, whether that one had asked, and
    which admins hear it because it waits on nobody."""

    waits_on: str | None = None
    asked: bool = False
    tells: tuple[str, ...] = ()


def get_comment(reader: Reader, comment_id: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM comments WHERE id = ?", (comment_id,))
    if row is None:
        raise ApiError("not_found", "Comment not found")
    return row


def erased_of(body_json: str | None) -> dict[str, Any] | None:
    """Who erased the text of this comment for good, and when: `{"by": id, "at": iso}` (CL-967).
    Then its document is empty: ask this first. None: it was not erased."""
    if not body_json or '"erased"' not in body_json:
        return None
    found: dict[str, Any] | None = json.loads(body_json).get("erased")
    return found


def _history_value(comment_id: str, text: str | None) -> dict[str, Any]:
    return {"commentId": comment_id, "text": snippet(text)}


def _comment_project_id(reader: Reader, comment: sqlite3.Row) -> str:
    return str(get_ticket(reader, str(comment["ticket_id"]))["project_id"])


def mentioned_parties(
    tx: Tx, body_text: str, body: dict[str, Any], *, report: bool = False
) -> list[Any]:
    """The parties `@mentioned` in a comment, from its plain text and its doc. ONE function for the
    comments on a ticket and on a report (CL-498)."""
    handles = (
        extract_mention_handles(body_text, body.get("doc"))
        if report
        else comment_mention_handles(body_text, body)
    )
    return [party for handle in handles if (party := load_party(tx, handle)) is not None]


def thread_root(
    tx: Tx, table: str, owner_column: str, owner_id: str, parent_id: str | None, comment_id: str
) -> str:
    """The `root_id` of a new comment: itself, or its parent's root. The parent must be a comment of
    the SAME owner (a ticket, or a report, CL-498): `table` and `owner_column` are constants of the
    two callers, never input."""
    if parent_id is None:
        return comment_id
    assert (table, owner_column) in {("comments", "ticket_id"), ("report_comments", "report_id")}
    parent = tx.query_one(f"SELECT * FROM {table} WHERE id = ?", (parent_id,))  # noqa: S608
    if parent is None or parent[owner_column] != owner_id:
        raise ApiError(
            "validation_error",
            "Parent comment is not on this ticket"
            if table == "comments"
            else "Parent comment is not on this report",
        )
    return str(parent["root_id"])


def plugin_text_envelope(text: str, *, copied: bool = False) -> tuple[dict[str, Any], str]:
    """The stored envelope and plain text of a comment whose text a plugin COMPOSED (CL-624: a
    plugin copies stored text into it): redacted first, one paragraph, sanitised. Raises the
    `validation_error` when the text cannot be a comment."""
    from crewhub_loops.domain.agent_validation import redact_copied
    from crewhub_loops.richtext.sanitize import sanitize_doc

    text = redact_copied(text)  # never longer (characters, bytes): no sanitiser limit can trip
    clean = sanitize_doc(
        {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
        }
    )
    body = clean.envelope
    if body is None:
        raise ApiError("validation_error", "This text cannot be a comment")
    if copied:
        mark_copied_handles(body)
    elif "@" in text and any(marker in text for marker in ("`", ">", "~~~", "    ", "\t")):
        # A plain plugin command keeps its literal text. Read Markdown only to exclude
        # code and quoted examples from the handles it would otherwise address.
        from crewhub_loops.richtext.markdown_in import markdown_to_doc

        mark_copied_handles(body, markdown_to_doc(text))
    return body, clean.body_text


def create_comment(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    body: dict[str, Any],
    body_text: str,
    parent_id: str | None = None,
    extra: CommentHook | None = None,
    route: bool = True,
    check_typed: CheckTyped | None = None,
    when_it_stays: Callable[[bool], None] | None = None,
) -> sqlite3.Row:
    """Add a normal comment and route it: the assignee, and every `@agent` mention.

    `body` is the stored envelope (`{"v":1,"profile":"ticket","doc":…}`), `body_text` its plain
    text. `extra` runs inside the transaction with the new row (attachment binding). `route=False`
    (CL-245: a held grill answer) writes the comment and its event but makes no delivery.

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back.

    `when_it_stays`: called when the ticket stays in Review after this answer (`_review_reply`),
    with whether the wait went back to who asked.
    """
    with write_tx(db, bus) as tx, judged_last(check_typed):
        row = create_comment_in_tx(
            tx,
            ref,
            timestamp_action="comment.create",
            actor_id=actor_id,
            body=body,
            body_text=body_text,
            parent_id=parent_id,
            extra=extra,
            route=route,
            when_it_stays=when_it_stays,
        )
        role_asks.ask(
            tx,
            actor_id,
            "comment.create",
            _comment_project_id(tx, row),
            on=("ticket", str(row["ticket_id"])),
        )
        return row


def _reply_intent(
    tx: Tx,
    ticket_id: str,
    action: CommentAction,
    columns: set[str],
    expected: dict[str, object],
    *,
    status: str | None = None,
    now: str | None = None,
) -> TicketChange | None:
    """One effect of the checked comment or card action, ending before events and callbacks."""
    if not tx.write_journal_on or action not in get_args(CommentAction):
        return None
    actions = (action,)
    entry = Entry(
        "tickets", "update", ticket_id, columns=frozenset(columns), value=status, actions=actions
    )
    return TicketChange(tx.write_identity, entry, expected, now=now)


def create_comment_in_tx(
    tx: Tx,
    ref: str,
    *,
    timestamp_action: CommentAction,
    actor_id: str,
    body: dict[str, Any],
    body_text: str,
    parent_id: str | None = None,
    extra: CommentHook | None = None,
    route: bool = True,
    held: bool = False,
    mentions: bool = True,
    infer_wait: bool = True,
    when_it_stays: Callable[[bool], None] | None = None,
) -> sqlite3.Row:
    """`create_comment` inside the caller's transaction (a grill posts its questions in one).
    `mentions=False`: the text is routed to the ticket's assignee as always but its `@handles` wake
    nobody (a text that COPIES other people's words, CL-886: a handle in an answer is inert).
    `infer_wait=False`: a round sets its own wait once for its validated addressee. Mentions in a
    question still route normally, even when a paragraph looks like a separate ask.
    `held`: the comment answers no wait: it clears no wait and moves no Review ticket (a person's
    answer to a question of a round, kept back; the note of a withdrawn round, CL-813, which is
    still routed)."""
    ticket = get_ticket(tx, ref)
    require_active_project(tx, str(ticket["project_id"]))
    comment_id = new_id(PREFIXES["comment"])
    root_id = thread_root(tx, "comments", "ticket_id", str(ticket["id"]), parent_id, comment_id)
    now = now_iso()
    tx.execute(
        "INSERT INTO comments (id, ticket_id, parent_id, root_id, author_id, kind, body_json,"
        " body_text, created_at) VALUES (?, ?, ?, ?, ?, 'normal', ?, ?, ?)",
        (comment_id, ticket["id"], parent_id, root_id, actor_id, dumps(body), body_text, now),
    )
    # A reply can move the ticket later. The timestamp belongs to the original
    # status and the initiating action, even when a summary has a different author.
    actions = (timestamp_action,)
    stamp: tuple[Entry, ...] = ()
    if tx.write_journal_on and timestamp_action in get_args(CommentAction):
        # An unknown word approves nothing. The same word on both sides would approve itself.
        stamp = (
            Entry(
                "tickets",
                "update",
                str(ticket["id"]),
                columns=frozenset({"bookkeeping"}),
                value=str(ticket["status"]),
                actions=actions,
            ),
        )
    with authorize(tx, actions, stamp):
        tx.execute("UPDATE tickets SET updated_at = ? WHERE id = ?", (now, ticket["id"]))
    seq = tx.emit(
        "comment.created",
        actor_id=actor_id,
        ticket_id=str(ticket["id"]),
        payload={"commentId": comment_id, "parentId": parent_id},
    )
    mentioned = mentioned_parties(tx, body_text, body) if mentions else []
    actor = require_party(tx, actor_id)
    stayed: Stayed | None = None
    if actor.kind == "agent":
        assignment = (
            Assignment(
                tx.write_identity, str(ticket["id"]), actor_id, actor_id, (timestamp_action,)
            )
            if tx.write_journal_on and timestamp_action in get_args(CommentAction)
            else None
        )
        claimed = auto_assign_lead(tx, ticket, actor_id, bump_version=True, assignment=assignment)
        if claimed and is_subtask(ticket):
            note_change(
                tx,
                actor_id,
                str(ticket["parent_id"]),
                str(ticket["key"]),
                "assigned",
                None,
                actor_id,
            )
        if infer_wait:
            waits.ask_in_comment(
                tx, get_ticket(tx, str(ticket["id"])), actor_id, body_text, body.get("doc")
            )  # `@person VRAAG ...`: the ticket now waits on that person (CL-134)
    elif (
        actor.kind == "user" and route and not held
    ):  # a HELD answer (route=False, CL-272) answers nothing yet: the wait
        # stays on the person until the round is told (the comment `grill._send` posts is the reply)
        stayed = _review_reply(tx, ticket, actor_id, timestamp_action)
        if stayed is not None and when_it_stays:
            when_it_stays(stayed.asked)
        _in_progress_reply(tx, ticket, actor_id, timestamp_action)
    ticket = get_ticket(tx, str(ticket["id"]))
    if (
        route and ticket["held_at"] is None
    ):  # a prepared ticket wakes nobody: no comment or @mention delivery
        routes = route_comment(
            actor=actor,
            assignee=load_party(tx, ticket["assignee_id"]),
            mentioned=mentioned,
            lead=load_party(tx, _project_lead_id(tx, ticket)),
        )
        next_one = None if stayed is None else load_party(tx, stayed.waits_on)
        if (
            next_one is not None
            and next_one.receives_deliveries
            and all(r.recipient_id != next_one.id for r in routes)
        ):
            routes.append(Route(next_one.id, "comment"))  # it waits on them now: they hear it
        create_deliveries(tx, seq, str(ticket["id"]), routes, comment_id)
    row = get_comment(tx, comment_id)
    if extra is not None:
        extra(tx, row)
    if timestamp_action == "comment.create":  # a card's question and answer are the team's
        from crewhub_loops.domain import intake_notices  # noqa: PLC0415 - import cycle

        intake_notices.commented(tx, ticket, comment_id, actor_id)
    return row


def _project_lead_id(tx: Tx, ticket: sqlite3.Row) -> str | None:
    row = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (ticket["project_id"],))
    return None if row is None else str(row["lead_id"])


def _review_reply(
    tx: Tx, ticket: sqlite3.Row, actor_id: str, action: CommentAction
) -> Stayed | None:
    """The person a Review ticket waits on answers: back to In progress (top), wait cleared.

    When they put that wait on themselves and may not make that move, by their roles or by a rule
    of the project, the answer stays and the ticket stays in Review. Then it waits on whoever asked
    them something meanwhile, or else on the lead (`_who_goes_on`). With a card that is still open
    it goes on waiting on them: what they say beside it does not answer the card. A wait that
    somebody else put on them, also an agent of their own, is a question: its answer moves the
    ticket. None unless the ticket stayed for that reason."""
    if (
        ticket["status"] != "review"
        or ticket["waiting_on_id"] != actor_id
        or ticket["archived_at"] is not None
    ):
        return None
    if write_boundary.given_by(tx, actor_id, ticket, "waiting_on") == "itself":
        try:
            may = status_rules.answer_may_move(tx, actor_id, str(ticket["project_id"]))
        except ApiError:
            raise
        except Exception as fault:
            if action != "comment.create":  # a card keeps its answers from before: another story
                raise
            log.exception("The rules of project %s could not be read", ticket["project_id"])
            raise ApiError(
                "rules_unreadable",
                "The rules of this project cannot be read now, so nothing was saved. Try again in a"
                " moment.",
            ) from fault
        if not may:
            stayed = Stayed()  # a card hands the wait to its asker itself (`grill._send`)
            if action == "comment.create":
                if waits.card_is_open(tx, str(ticket["id"])):
                    return Stayed(actor_id)
                stayed = _who_goes_on(tx, ticket, actor_id)
            _wait_answered(tx, ticket, actor_id, action, stayed)
            return stayed
    ticket_id = str(ticket["id"])
    now = now_iso()
    position = top_position(tx, str(ticket["project_id"]), "in_progress", ticket["parent_id"])
    groups = {"move", "position", "wait", "bookkeeping"}
    if tx.write_journal_on and ticket["parked_until"] is not None:
        groups.add("park")  # migration 109 clears a park on a status change
    fields: dict[str, object] = {
        "status": "in_progress",
        "waiting_on_id": None,
        "position": position,
        "status_changed_at": now,
        "closed_at": None,
    }
    intent = _reply_intent(tx, ticket_id, action, groups, fields, status="in_progress", now=now)
    change_ticket(tx, ticket_id, fields, now=now, intent=intent)
    tx.add_history(ticket_id, actor_id, "status", "review", "in_progress")
    tx.add_history(ticket_id, actor_id, "waiting_on", actor_id, None)
    tx.emit(
        "ticket.moved",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "from": "review",
            "to": "in_progress",
            "position": position,
            "reason": "review_reply",
        },
    )
    if is_subtask(ticket):  # the parent hears of it, as of any move of a subtask
        note_change(
            tx,
            actor_id,
            str(ticket["parent_id"]),
            str(ticket["key"]),
            "moved",
            "review",
            "in_progress",
        )
    return None


def _who_goes_on(tx: Tx, ticket: sqlite3.Row, actor_id: str) -> Stayed:
    """Who the ticket waits on after an answer that may not move it: the agent or person that asked
    while it waited on this person, when that one still works here; else the lead, so that somebody
    sees that the ticket lies there; and when the lead hears nothing, the human admins are told."""
    project_id = str(ticket["project_id"])
    asker = load_party(tx, waits.who_asked_meanwhile(tx, ticket, actor_id))
    if asker is not None and (
        asker.receives_deliveries and waits.works_on(tx, asker.id, ticket)
        if asker.kind == "agent"
        else takes_over.person_works_here(tx, asker.id, project_id)
    ):
        return Stayed(asker.id, asked=True)
    lead = takes_over.lead(tx, project_id, besides=actor_id)
    if lead is not None:
        return Stayed(lead.id)
    if takes_over.quiet(tx, ticket):
        return Stayed()
    return Stayed(tells=tuple(a for a in takes_over.admins(tx, project_id) if a != actor_id))


def _in_progress_reply(tx: Tx, ticket: sqlite3.Row, actor_id: str, action: CommentAction) -> None:
    """The person an open ticket (any column but Review and Done) waits on answers: the wait is
    cleared and the ticket stays where it is (CL-134: a question can park a Backlog or Planned
    one). Without this an answered question would stay "waiting on a human" for ever, and the
    watchdog (which leaves such tickets alone) would be blind. Anyone else, an agent or an
    archived ticket changes nothing; the caller only runs this for a person's normal comment."""
    if (
        ticket["status"] in ("review", "done")  # Review is `_review_reply`'s, Done waits on nobody
        or ticket["waiting_on_id"] != actor_id
        or ticket["archived_at"] is not None
    ):
        return
    _wait_answered(tx, ticket, actor_id, action)


def _wait_answered(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    action: CommentAction,
    stayed: Stayed = Stayed(),  # noqa: B008 - frozen
) -> None:
    """The wait is cleared by its answer, or goes to who goes on, and the ticket stays where it is.
    Unless that one had asked, nobody put the wait there but crewhub, and the history says so: such
    a wait lets nobody in."""
    now_on = stayed.waits_on
    ticket_id = str(ticket["id"])
    fields: dict[str, object] = {"waiting_on_id": now_on}
    intent = _reply_intent(tx, ticket_id, action, {"wait", "bookkeeping"}, fields)
    change_ticket(tx, ticket_id, fields, intent=intent)
    if now_on is None or stayed.asked:
        tx.add_history(ticket_id, actor_id, "waiting_on", actor_id, now_on)
    else:
        tx.add_history(ticket_id, actor_id, "waiting_on", actor_id, None)
        tx.add_history(ticket_id, role_asks.SYSTEM, "waiting_on", None, now_on)
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "changed": ["waiting_on"],
            "reason": "wait_reply",
            **({"tells": list(stayed.tells)} if stayed.tells else {}),
        },
    )


def update_comment(
    db: Database,
    bus: Bus | None,
    comment_id: str,
    *,
    actor_id: str,
    body: dict[str, Any],
    body_text: str,
    before: CommentHook | None = None,
    extra: CommentHook | None = None,
    check_typed: CheckTyped | None = None,
) -> sqlite3.Row:
    """Author-only edit; history `comment.edited` (old/new text excerpts). `before` sees the
    comment with the text that is about to be replaced (CL-966). `extra` runs inside
    the transaction with the updated row (attachment binding). Saving an identical body changes
    nothing at all (it must not refresh `edited_at`: that would count as activity); the SENT body
    is judged all the same.

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back."""
    with write_tx(db, bus) as tx, judged_last(check_typed):
        return update_comment_in_tx(
            tx,
            comment_id,
            actor_id=actor_id,
            body=body,
            body_text=body_text,
            before=before,
            extra=extra,
            from_editor=True,
        )


def update_comment_in_tx(
    tx: Tx,
    comment_id: str,
    *,
    actor_id: str,
    body: dict[str, Any],
    body_text: str,
    before: CommentHook | None = None,
    extra: CommentHook | None = None,
    from_editor: bool = False,
    announce: bool = False,
) -> sqlite3.Row:
    """`update_comment` inside the caller's transaction (a grill answer is edited in one).
    `announce`: the stored event names the people this text mentions and the previous one did not.
    Only a changed answer that was not sent yet does that; an ordinary edit tells nobody. A person
    who was taken out and is named again counts as new, and is told again."""
    row = get_comment(tx, comment_id)
    require_active_project(tx, _comment_project_id(tx, row))
    if row["kind"] != "normal" or row["author_id"] != actor_id or row["deleted_at"]:
        raise ApiError("forbidden", "Only the author can edit a comment")
    if erased_of(row["body_json"]):
        raise ApiError("conflict", "The text of this comment was erased", status=409)
    if from_editor and '"copiedHandles"' in row["body_json"]:
        # A grill answer supplies its own provenance, even if the visible text stayed the same.
        previous = json.loads(row["body_json"])
        body = body.copy()
        retain_copied_handles(body, previous)
        if body_text == row["body_text"] and body == previous:
            return row
    if body_text == row["body_text"] and dumps(body) == row["body_json"]:
        return row  # an unchanged body is a true no-op: no timestamp, history, event or hook
    if from_editor:  # an answer to a question asks its own right (`grill.answer`)
        role_asks.ask(
            tx,
            actor_id,
            "comment.edit_own",
            _comment_project_id(tx, row),
            on=("comment", comment_id),
        )
    if before is not None:
        before(tx, row)
    new_mentions: list[str] = []
    if announce:
        named = comment_mention_handles(row["body_text"], json.loads(row["body_json"]))
        new_mentions = [h for h in comment_mention_handles(body_text, body) if h not in named]
    now = now_iso()
    tx.execute(
        "UPDATE comments SET body_json = ?, body_text = ?, edited_at = ? WHERE id = ?",
        (dumps(body), body_text, now, comment_id),
    )
    tx.add_history(
        str(row["ticket_id"]),
        actor_id,
        "comment.edited",
        _history_value(comment_id, row["body_text"]),
        _history_value(comment_id, body_text),
    )
    tx.emit(
        "comment.updated",
        actor_id=actor_id,
        ticket_id=str(row["ticket_id"]),
        payload={
            "commentId": comment_id,
            "parentId": row["parent_id"],
            **({"newMentions": new_mentions} if new_mentions else {}),
        },
    )
    updated = get_comment(tx, comment_id)
    if extra is not None:
        extra(tx, updated)
    return updated


def may_delete(row: sqlite3.Row, actor_id: str, is_admin: bool) -> bool:
    """The author or an admin, and never a line of crewhub's own. The deletion asks this, and the
    lists ask it for the button (CL-966). An archived project is refused apart from it."""
    return row["kind"] == "normal" and (row["author_id"] == actor_id or is_admin)


def delete_comment(
    db: Database,
    bus: Bus | None,
    comment_id: str,
    *,
    actor_id: str,
    is_admin: bool = False,
    files: CommentHook | None = None,
) -> None:
    """Soft delete by the author or an admin; a repeat is a no-op. History `comment.deleted`.
    `files` does what was chosen for the files of the comment, while it is still there and in this
    transaction: a refusal of one file takes the whole back."""
    with write_tx(db, bus) as tx:
        row = get_comment(tx, comment_id)
        require_active_project(tx, _comment_project_id(tx, row))
        if not may_delete(row, actor_id, is_admin):
            raise ApiError("forbidden", "Only the author or an admin can delete a comment")
        if row["deleted_at"] is not None:
            return
        role_asks.ask(
            tx, actor_id, "comment.delete", _comment_project_id(tx, row), on=("comment", comment_id)
        )
        if files is not None:
            files(tx, row)
        tx.execute("UPDATE comments SET deleted_at = ? WHERE id = ?", (now_iso(), comment_id))
        tx.add_history(
            str(row["ticket_id"]),
            actor_id,
            "comment.deleted",
            _history_value(comment_id, row["body_text"]),
            None,
        )
        tx.emit(
            "comment.deleted",
            actor_id=actor_id,
            ticket_id=str(row["ticket_id"]),
            payload={"commentId": comment_id, "parentId": row["parent_id"]},
        )


def add_system_comment(
    tx: Tx, delivery: sqlite3.Row, code: str, detail: str | None = None
) -> str | None:
    """The delivery outcome as a system comment; a repeat of (delivery, code) returns None."""
    comment_id = new_id(PREFIXES["comment"])
    body = {
        "v": 1,
        "system": {"code": code, "lead": str(delivery["recipient_id"]), "detail": detail},
    }
    cur = tx.execute(
        "INSERT OR IGNORE INTO comments (id, ticket_id, root_id, author_id, kind, delivery_id,"
        " system_code, body_json, body_text, created_at)"
        " VALUES (?, ?, ?, 'system', 'system', ?, ?, ?, '', ?)",
        (
            comment_id,
            delivery["ticket_id"],
            comment_id,
            delivery["id"],
            code,
            json.dumps(body),
            now_iso(),
        ),
    )
    if cur.rowcount != 1:
        return None
    tx.emit(
        "comment.created",
        actor_id="system",
        ticket_id=str(delivery["ticket_id"]),
        payload={"commentId": comment_id, "parentId": None},
    )
    return comment_id


def grill_hidden_ids(reader: Reader, ticket_id: str) -> set[str]:
    """CL-260: the comments the Grill card shows instead of the thread: each question and its answer
    (`ticket_grill` says which they are). A question that somebody ELSE replied to stays (nothing
    ordinary disappears, and no reply is orphaned); its answer is hidden all the same. The comment
    the server posts when the answers are sent is a plain comment and is not in the table."""
    hidden: set[str] = set()
    for row in reader.query(
        "SELECT question_comment_id AS q, answer_comment_id AS a FROM ticket_grill"
        " WHERE ticket_id = ?",
        (ticket_id,),
    ):
        other = reader.query_one(
            "SELECT 1 FROM comments WHERE parent_id = ? AND deleted_at IS NULL AND id IS NOT ?",
            (row["q"], row["a"]),
        )
        if other is None:
            hidden.add(str(row["q"]))
        if row["a"] is not None:
            hidden.add(str(row["a"]))
    return hidden


# the first words of the comment `grill._send` posts with the pairs of questions and answers
ANSWERS_SUMMARY_PREFIXES = ("Answers to the grill:", "Answers to the questions:")


def reader_hidden_ids(reader: Reader, ticket_id: str) -> set[str]:
    """CL-313: the comments an outside bot (a reader key) never sees: the grill's questions and
    answers (`grill_hidden_ids`) and every comment listed in `grill_summaries`: the comment the
    server posts with the pairs and any comment whose text, in any version, started like it.
    The database lists them: triggers of migration 076 (`trg_comments_summary_*`) fire on every
    insert and every text update, whoever writes (the API, the importer, a writer to come), and
    migrations 074 and 076 listed the older ones. A person's own comment that starts the same way
    is hidden too: it errs on the side of hiding. ONE function: the comments and the history of a
    ticket both ask it, so a change of the rule is one change. CL-411: two small indexed reads, no
    scan of the ticket's history or comments per request."""
    hidden = grill_hidden_ids(reader, ticket_id)
    for row in reader.query(  # the lasting identity: kept across edits and deletion
        "SELECT comment_id FROM grill_summaries WHERE ticket_id = ?", (ticket_id,)
    ):
        hidden.add(str(row["comment_id"]))
    return hidden


def hides_answer_text(text: object) -> bool:
    """A history value's own text starts like the comment that carries a person's answers."""
    return isinstance(text, str) and text.startswith(ANSWERS_SUMMARY_PREFIXES)


def list_comments(
    reader: Reader,
    ref: str,
    *,
    limit: int = 50,
    cursor: str | None = None,
    hide_grill: bool = False,
    hide_answers: bool = False,
    newest_first: bool = False,
) -> tuple[list[sqlite3.Row], str | None, int]:
    """Whole threads: `limit` root comments per page plus all their replies. Oldest thread first
    by default; `newest_first` (CL-524: the ticket page) orders the threads by their latest
    activity, newest first (a thread with a new reply moves up as a whole), the replies inside a
    thread still oldest to newest. The cursor is opaque either way; a cursor of one order is not
    valid for the other. The third value is the number of threads after this page (0 on the last).
    `hide_grill` (the web): the grill's questions and answers are left out, the card shows them
    (CL-260); the default is the whole thread, as the CLI reads it. `hide_answers` (a reader key,
    CL-313: an outside bot never sees a person's answers) also leaves out the one comment the
    server posts with the pairs (`ANSWERS_SUMMARY_PREFIXES`); a person's own comment that starts
    the same way is hidden too, which errs on the side of hiding."""
    ticket = get_ticket(reader, ref)
    after = decode_cursor(cursor, 1)
    params: list[object] = [ticket["id"]]
    where = "ticket_id = ? AND parent_id IS NULL"
    if newest_first:
        # a thread's activity = the rowid of its latest comment (the root when it has no reply)
        activity = "coalesce((SELECT max(rowid) FROM comments WHERE root_id = r.id), r.rowid)"
        older = ""
        if after is not None:
            older = f" AND {activity} < ?"
            params.append(int(after[0]))
        roots = reader.query(
            f"SELECT r.id, {activity} AS n FROM comments r"  # noqa: S608
            f" WHERE r.ticket_id = ? AND r.parent_id IS NULL{older} ORDER BY n DESC LIMIT ?",
            (*params, limit + 1),
        )
    else:
        if after is not None:
            where += " AND rowid > ?"
            params.append(int(after[0]))
        roots = reader.query(
            f"SELECT rowid AS n, id FROM comments WHERE {where} ORDER BY rowid LIMIT ?",  # noqa: S608
            (*params, limit + 1),
        )
    page = roots[:limit]
    if not page:
        return [], None, 0
    next_cursor = encode_cursor([page[-1]["n"]]) if len(roots) > limit else None
    remaining = 0
    if newest_first and next_cursor is not None:
        left = reader.query_one(
            "SELECT count(*) AS n FROM comments r WHERE r.ticket_id = ? AND r.parent_id IS NULL"
            " AND coalesce((SELECT max(rowid) FROM comments WHERE root_id = r.id), r.rowid) < ?",
            (ticket["id"], page[-1]["n"]),
        )
        remaining = int(left["n"]) if left else 0
    marks = ", ".join("?" for _ in page)
    rows = reader.query(
        f"SELECT *, rowid AS seq FROM comments WHERE root_id IN ({marks}) ORDER BY rowid",  # noqa: S608
        tuple(r["id"] for r in page),
    )
    if newest_first:  # the threads in page order, each thread's comments oldest first
        place = {str(r["id"]): i for i, r in enumerate(page)}
        rows = sorted(rows, key=lambda r: place[str(r["root_id"])])
    if hide_grill or hide_answers:
        hidden = (reader_hidden_ids if hide_answers else grill_hidden_ids)(
            reader, str(ticket["id"])
        )
        rows = [r for r in rows if r["id"] not in hidden]
    return rows, next_cursor, remaining


def comment_counts(reader: Reader, ticket_ids: list[str]) -> dict[str, int]:
    """Live (not deleted, not system) comments per ticket."""
    if not ticket_ids:
        return {}
    marks = ", ".join("?" for _ in ticket_ids)
    rows = reader.query(
        f"SELECT ticket_id, count(*) AS n FROM comments WHERE ticket_id IN ({marks})"  # noqa: S608
        " AND kind = 'normal' AND deleted_at IS NULL GROUP BY ticket_id",
        tuple(ticket_ids),
    )
    counts = {str(r["ticket_id"]): int(r["n"]) for r in rows}
    # CL-260: what the Grill card shows is not counted (the thread does not show it either)
    for grill in reader.query(
        f"SELECT id FROM tickets WHERE grill = 1 AND id IN ({marks})",  # noqa: S608
        tuple(ticket_ids),
    ):
        hidden = grill_hidden_ids(reader, str(grill["id"]))
        if hidden:
            gone = reader.query_one(
                f"SELECT count(*) AS n FROM comments WHERE id IN ({', '.join('?' for _ in hidden)})"  # noqa: S608
                " AND kind = 'normal' AND deleted_at IS NULL",
                tuple(hidden),
            )
            counts[str(grill["id"])] = counts.get(str(grill["id"]), 0) - int(
                gone["n"] if gone else 0
            )
    return counts
