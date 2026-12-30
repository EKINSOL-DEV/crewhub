"""Erasing the kept text of a comment for good (CL-967).

Deleting a comment hides it: its text stays in the row, and the beginning in the history of the
ticket, where every edit left a piece too. Here an admin of crewhub empties those places in ONE
transaction, or none of them. What stays: who and when. The emptied comment itself says who erased
it and when, so an answer never has to look for that anywhere else.

`offered` is the one answer to "what can be erased of these comments now". The erase asks it inside
its own transaction, and the lists ask it for the button (`canErase`): the page never guesses.

`Database` has `secure_delete` on, so SQLite wipes what is freed; the write-ahead file keeps the old
pages until `erase_traces` emptied it."""

import json
import logging
import sqlite3
from collections.abc import Collection, Sequence

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.comments import EraseWhat
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import erase_traces, reports, role_asks
from crewhub_loops.domain.comments import erased_of, get_comment
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.timeutil import iso_after, now_iso, parse_iso

log = logging.getLogger(__name__)

NOT_ALLOWED = "Only an admin of crewhub, signed in on the page, can erase this."
CHANGED = "Nothing was erased: somebody changed this comment in between. Look at it again first."
NOT_DELETED = "This comment was not deleted. Delete it first, then you can erase its text."
WAITS = "This question still waits. Answer it or withdraw it first, then you can erase it."
ON_A_CARD = "This comment belongs to a question card. Erase the question and its answer there."
NO_ANSWERS = (
    "Nothing was erased: crewhub cannot find the comment with the answers. Tell an admin who can"
    " look in the log."
)
# crewhub writes the comment with the answers in the same save as `sent_at`
SAME_SAVE_SECONDS = 60


def may(principal: Principal) -> bool:
    """An admin of this crewhub, signed in on the page. Not a key, not a login of the command line,
    not an agent, not an admin of one project, not the author."""
    return principal.is_admin and principal.via == "session"


def require(principal: Principal) -> str:
    if not may(principal):
        raise ApiError("forbidden", NOT_ALLOWED)
    return principal.id


def _marks(values: Collection[object]) -> str:
    return ", ".join("?" for _ in values)


def _refused(words: str) -> ApiError:
    return ApiError("conflict", words, status=409)


# -- what can be erased ----------------------------------------------------------------------------


def _on_a_card(reader: Reader, ids: Sequence[str]) -> set[str]:
    """The questions and answers of a card. The card repeats their words, so they go together."""
    marks = _marks(ids)
    rows = reader.query(
        f"SELECT question_comment_id AS id FROM ticket_grill WHERE question_comment_id IN ({marks})"  # noqa: S608
        f" UNION SELECT answer_comment_id FROM ticket_grill WHERE answer_comment_id IN ({marks})",
        (*ids, *ids),
    )
    return {str(r["id"]) for r in rows}


def _with_older_texts(reader: Reader, ticket_ids: Collection[str]) -> set[str]:
    """The comments of which the history still has a text from an edit."""
    rows = reader.query(
        "SELECT DISTINCT json_extract(old, '$.commentId') AS id FROM ticket_history"  # noqa: S608
        f" WHERE ticket_id IN ({_marks(ticket_ids)}) AND field = 'comment.edited'"
        " AND (json_extract(old, '$.text') <> '' OR json_extract(new, '$.text') <> '')",
        tuple(ticket_ids),
    )
    return {str(r["id"]) for r in rows}


def offered(reader: Reader, rows: Sequence[sqlite3.Row]) -> dict[str, EraseWhat]:
    """Per comment of a ticket: `text`, all of it, once it was deleted; `older`, what the history
    kept at an edit, while it stands. Without an entry there is nothing to erase, or not here."""
    ids = [str(r["id"]) for r in rows]
    if not ids:
        return {}
    on_a_card = _on_a_card(reader, ids)
    edited = _with_older_texts(reader, {str(r["ticket_id"]) for r in rows})
    out: dict[str, EraseWhat] = {}
    for r in rows:
        comment_id = str(r["id"])
        if r["kind"] != "normal" or comment_id in on_a_card or erased_of(r["body_json"]):
            continue
        if r["deleted_at"] is not None:
            out[comment_id] = "text"
        elif comment_id in edited:
            out[comment_id] = "older"
    return out


def offered_of_report(row: sqlite3.Row) -> bool:
    return row["deleted_at"] is not None and erased_of(row["body_json"]) is None


def offered_of_question(row: sqlite3.Row, question_body: str) -> bool:
    """`row`: of the card. Sent, or withdrawn: nobody waits for it any more."""
    done = row["sent_at"] is not None or row["withdrawn_at"] is not None
    return done and erased_of(question_body) is None


# -- the erase itself ------------------------------------------------------------------------------


def _emptied(actor_id: str, *, answers: bool = False) -> str:
    """What stands in the place of the text. `answers`: this comment held the answers of a card. The
    empty document is for the version before this one, after a way back: it asks one of every
    comment that stands, and shows nothing of the ticket without it. Here `erased_of` comes first.
    """
    mark = {"by": actor_id, "at": now_iso(), **({"answers": True} if answers else {})}
    empty = {"type": "doc", "content": [{"type": "paragraph"}]}
    return dumps({"v": 1, "doc": empty, "erased": mark})


def _empty(tx: Tx, ids: Collection[str], actor_id: str, *, answers: bool = False) -> None:
    tx.execute(  # one that was erased before keeps who did that and when
        f"UPDATE comments SET body_json = ?, body_text = '' WHERE id IN ({_marks(ids)})"  # noqa: S608
        " AND json_extract(body_json, '$.erased') IS NULL",
        (_emptied(actor_id, answers=answers), *ids),
    )


def _empty_history(tx: Tx, ticket_id: str, ids: Collection[str]) -> None:
    """The lines stay, with who and when; the text in them goes, before and after the edit."""
    for side in ("old", "new"):
        tx.execute(
            f"UPDATE ticket_history SET {side} = json_set({side}, '$.text', '')"  # noqa: S608
            " WHERE ticket_id = ? AND field IN ('comment.edited', 'comment.deleted')"
            f" AND json_extract({side}, '$.commentId') IN ({_marks(ids)})",
            (ticket_id, *ids),
        )


def _tell(tx: Tx, ticket_id: str, actor_id: str, comment_id: str, what: str) -> None:
    """A line in the history, and the open pages load again. Nobody is told: `changed` holds nothing
    that tells anybody."""
    tx.add_history(
        ticket_id, actor_id, "comment.erased", None, {"commentId": comment_id, "what": what}
    )
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={"changed": ["comments"]},
    )


def erase_comment(
    db: Database,
    bus: Bus | None,
    comment_id: str,
    *,
    principal: Principal,
    what: EraseWhat,
    edited_at: str | None,
) -> None:
    """`edited_at`: of the comment as the person read it."""
    actor_id = require(principal)
    with write_tx(db, bus) as tx:
        row = get_comment(tx, comment_id)
        ticket_id = str(row["ticket_id"])
        project_id = str(get_ticket(tx, ticket_id)["project_id"])
        require_active_project(tx, project_id)
        if _on_a_card(tx, [comment_id]):
            raise _refused(ON_A_CARD)
        if what == "text" and row["deleted_at"] is None:
            raise _refused(NOT_DELETED)
        if row["edited_at"] != edited_at or offered(tx, [row]).get(comment_id) != what:
            raise _refused(CHANGED)
        role_asks.ask(tx, actor_id, "comment.erase_text", project_id)
        if what == "text":
            _empty(tx, [comment_id], actor_id)
        _empty_history(tx, ticket_id, [comment_id])
        _tell(tx, ticket_id, actor_id, comment_id, what)
        erase_traces.of(db).later()


def erase_report_comment(
    db: Database,
    bus: Bus | None,
    slug: str,
    number: int,
    comment_id: str,
    *,
    principal: Principal,
    edited_at: str | None,
) -> None:
    actor_id = require(principal)
    with write_tx(db, bus) as tx:
        report = reports.get_report(tx, slug, number)
        project_id = str(report["project_id"])
        require_active_project(tx, project_id)
        row = reports.get_comment(tx, str(report["id"]), comment_id)
        if row["deleted_at"] is None:
            raise _refused(NOT_DELETED)
        if row["edited_at"] != edited_at or not offered_of_report(row):
            raise _refused(CHANGED)
        role_asks.ask(tx, actor_id, "comment.erase_text", project_id)
        tx.execute(
            "UPDATE report_comments SET body_json = ?, body_text = '' WHERE id = ?",
            (_emptied(actor_id), comment_id),
        )
        tx.emit(
            "report.comment_updated",
            actor_id=actor_id,
            project_id=project_id,
            payload={"reportId": report["id"], "number": number, "commentId": comment_id},
        )
        erase_traces.of(db).later()


def _answers_comment(tx: Tx, ticket_id: str, sent_at: str, position: int) -> str | None:
    """The comment in which crewhub put the answers together when this one was sent. Which one that
    was is not stored: it is the newest of the ticket at that moment, and it was made in the same
    save. An older one belongs to another round and is not taken for it, and neither is one that
    does not hold this question: `grill._send` puts its number in front of it, in bold."""
    row = tx.query_one(
        "SELECT c.id, c.body_json FROM grill_summaries s JOIN comments c ON c.id = s.comment_id"
        " WHERE s.ticket_id = ? AND c.ticket_id = s.ticket_id"
        " AND c.created_at <= ? AND c.created_at >= ?"
        " ORDER BY c.created_at DESC, c.rowid DESC LIMIT 1",
        (ticket_id, sent_at, iso_after(-SAME_SAVE_SECONDS, base=parse_iso(sent_at))),
    )
    if row is None:
        return None
    if not erased_of(row["body_json"]):  # emptied before, with another question of this round
        number = {"type": "text", "text": f"{position}. ", "marks": [{"type": "bold"}]}
        parts = json.loads(row["body_json"])["doc"]["content"]
        if not any(part.get("content", [])[:1] == [number] for part in parts):
            return None
    return str(row["id"])


def erase_question(
    db: Database,
    bus: Bus | None,
    ref: str,
    position: int,
    *,
    principal: Principal,
    answer_edited_at: str | None,
) -> None:
    """One question of a card with its answer, and the whole comment that holds the answers of that
    send. The other questions lose nothing: the card itself keeps them. Nor does a reply under the
    question that was deleted: whether it was an answer once is not known, and it has its own
    button."""
    actor_id = require(principal)
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        ticket_id, project_id = str(ticket["id"]), str(ticket["project_id"])
        require_active_project(tx, project_id)
        row = tx.query_one(
            "SELECT g.*, q.body_json AS question_body, a.edited_at AS answer_edited_at"
            " FROM ticket_grill g JOIN comments q ON q.id = g.question_comment_id"
            " LEFT JOIN comments a ON a.id = g.answer_comment_id AND a.deleted_at IS NULL"
            " WHERE g.ticket_id = ? AND g.position = ?",
            (ticket_id, position),
        )
        if row is None:
            raise ApiError("not_found", "No such question")
        if row["sent_at"] is None and row["withdrawn_at"] is None:
            raise _refused(WAITS)
        if row["answer_edited_at"] != answer_edited_at or not offered_of_question(
            row, row["question_body"]
        ):
            raise _refused(CHANGED)
        question = str(row["question_comment_id"])
        ids = {question}
        if row["answer_comment_id"] is not None:
            ids.add(str(row["answer_comment_id"]))
        together = None
        if row["sent_at"] is not None:
            together = _answers_comment(tx, ticket_id, str(row["sent_at"]), position)
            if together is None:
                log.error("No comment with the answers for question %s of %s", position, ticket_id)
                raise _refused(NO_ANSWERS)
        role_asks.ask(tx, actor_id, "comment.erase_text", project_id)
        _empty(tx, ids, actor_id)
        if together is not None:
            _empty(tx, [together], actor_id, answers=True)
            ids.add(together)
        tx.execute(
            "UPDATE ticket_grill SET question = '', options = NULL, recommended = NULL,"
            " chosen = NULL WHERE question_comment_id = ?",
            (question,),
        )
        _empty_history(tx, ticket_id, ids)
        _tell(tx, ticket_id, actor_id, question, "question")
        erase_traces.of(db).later()


# -- after a start ---------------------------------------------------------------------------------


def after_a_start(db: Database) -> None:
    """The start could not empty the log file beside the database: somebody read it. What was
    erased before the start can still be in there, and only that run knew it was waiting. From the
    first erase on: which one the file still holds is not known. Nothing here stops the start."""
    try:
        first = db.query_one(
            "SELECT min(at) AS at FROM ("
            " SELECT min(ts) AS at FROM ticket_history WHERE field = 'comment.erased'"
            " UNION ALL"
            " SELECT min(json_extract(body_json, '$.erased.at')) FROM report_comments"
            " WHERE deleted_at IS NOT NULL"
            " UNION ALL SELECT min(erased_at) FROM thread_messages"  # CL-969
            " UNION ALL SELECT min(title_erased_at) FROM threads)"
        )
        if first is not None and first["at"] is not None:
            erase_traces.of(db).later(first["at"])
    except Exception:
        log.exception("What was erased of comments could not be read at the start")
