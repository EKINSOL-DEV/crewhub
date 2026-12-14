"""CL-245 Grill, opened to every ticket by CL-272: an agent puts a ROUND of questions to a person on
any ticket; the person answers them one by one (a choice is one click).

A question is an ordinary comment of the agent; an answer is an ordinary REPLY comment of the
person, held back (no delivery of its own). `ticket_grill` says which comments they are, in which
order, and whether the answer was sent. The agent is told ONCE: when the last question is answered,
or when the person sends the answers so far, the server posts one comment of the person with the
pairs (the usual comment routing delivers it) and the ticket's wait flips from the person to the
asking agent. A round may offer choices and a recommended answer per question; a ticket may be
asked again (a new round) at any time."""

import json
import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.grill import ANSWER_MAX, MAX_QUESTIONS, QuestionIn
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import comments, waits
from crewhub_loops.domain.agent_validation import redact_copied
from crewhub_loops.domain.common import CheckTyped, Reader, judged_last, load_party
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.richtext.sanitize import sanitize_doc
from crewhub_loops.timeutil import now_iso

# the first words of the comment `_send` posts with the pairs; the database lists a comment that
# starts with `comments.ANSWERS_SUMMARY_PREFIXES` (migration 076's triggers); a test holds both
SUMMARY_TITLES = ("Answers to the grill: ", "Answers to the questions: ")


def _text(text: str, *, bold: str = "") -> list[dict[str, Any]]:
    """The paragraphs of a plain text (one per non-empty line); `bold` leads the first one."""
    lines = [line.strip() for line in text.splitlines() if line.strip()] or [""]
    paragraphs: list[dict[str, Any]] = []
    for i, line in enumerate(lines):
        runs: list[dict[str, Any]] = []
        if i == 0 and bold:
            runs.append({"type": "text", "text": bold, "marks": [{"type": "bold"}]})
        if line:
            runs.append({"type": "text", "text": line})
        paragraphs.append({"type": "paragraph", "content": runs})
    return paragraphs


def _envelope(paragraphs: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """The stored envelope and its plain text, built through the sanitiser like any body."""
    clean = sanitize_doc({"type": "doc", "content": paragraphs})
    assert clean.envelope is not None
    return clean.envelope, clean.body_text


def read(reader: Reader, ref: str) -> dict[str, Any]:
    """`GET /api/tickets/{ref}/grill`: the questions of the ticket, in order, with their state. An
    answer is a comment of the thread from the moment it is saved: what is held back is its DELIVERY
    (the agent is told once), not its visibility."""
    ticket = get_ticket(reader, ref)
    rows = reader.query(
        "SELECT g.*, a.body_text AS answer, a.body_json AS answer_body FROM ticket_grill g"
        " LEFT JOIN comments a ON a.id = g.answer_comment_id AND a.deleted_at IS NULL"
        " WHERE g.ticket_id = ? ORDER BY g.position",
        (ticket["id"],),
    )
    questions = [
        {
            "position": r["position"],
            "question_comment_id": r["question_comment_id"],
            "question": r["question"],
            "answer": r["answer"],
            "answer_body": json.loads(r["answer_body"]) if r["answer_body"] else None,
            "answer_comment_id": r["answer_comment_id"],
            "answered_at": r["answered_at"],
            "sent": r["sent_at"] is not None,
            "round": r["round"],
            "options": json.loads(r["options"]) if r["options"] else None,
            "recommended": r["recommended"],
            "multiple": bool(r["multiple"]),
            "chosen": json.loads(r["chosen"]) if r["chosen"] else None,
        }
        for r in rows
    ]
    answered = sum(1 for q in questions if q["answer_comment_id"] is not None)
    unsent = sum(1 for q in questions if q["answer_comment_id"] is not None and not q["sent"])
    return {"questions": questions, "total": len(rows), "answered": answered, "unsent": unsent}


def _require_open(ticket: sqlite3.Row) -> None:
    if ticket["status"] == "done" or ticket["archived_at"] is not None or ticket["held_at"]:
        raise ApiError("conflict", "A Done, archived or held ticket takes no grill", status=409)


def _require_person(tx: Tx, actor_id: str) -> None:
    party = load_party(tx, actor_id)
    if party is None or party.kind != "user" or party.disabled:
        raise ApiError("forbidden", "Only a person answers a grill")


def _normalised(item: str | QuestionIn) -> tuple[str, list[str] | None, str | None, bool]:
    """(question, options, recommended, multiple) of a question the request names: a plain text,
    or a text with choices (two to six distinct labels), a recommended answer (one of the choices
    when there are any) and whether several of them may be chosen."""
    if isinstance(item, str):
        return item, None, None, False
    options = item.options
    if options is not None and len({o.casefold() for o in options}) != len(options):
        raise ApiError("validation_error", "The choices of a question must differ")
    if options is not None and item.recommended is not None and item.recommended not in options:
        raise ApiError("validation_error", "The recommended answer must be one of the choices")
    return item.question, options, item.recommended, item.multiple


def post_questions(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    questions: list[str | QuestionIn],
    addressee: str | None = None,
    check_typed: CheckTyped | None = None,
) -> dict[str, Any]:
    """An agent that may ask a person (the assignee, the lead, an operator) posts a ROUND of
    questions on any open ticket, each as a comment, and the ticket waits on the person asked: the
    `addressee` (`crewhub ticket ask --on`, CL-343) or, when none is named, the ticket's creator if
    that is a person. A ticket may be asked again: every POST is the next round.

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back."""
    if not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ApiError("validation_error", f"Post 1 to {MAX_QUESTIONS} questions")
    asked = [_normalised(q) for q in questions]
    with write_tx(db, bus) as tx, judged_last(check_typed):
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        if not waits.may_ask(tx, actor_id, ticket):
            raise ApiError(
                "forbidden",
                "Only the ticket's assignee, the project lead or an operator may ask questions",
            )
        _require_open(ticket)
        person = waits.card_addressee(tx, ticket, addressee)
        last = tx.query_one(
            "SELECT COALESCE(MAX(position), 0) AS n, COALESCE(MAX(round), 0) AS r"
            " FROM ticket_grill WHERE ticket_id = ?",
            (ticket["id"],),
        )
        position = int(last["n"]) if last is not None else 0
        round_no = (int(last["r"]) if last is not None else 0) + 1
        for question, options, recommended, multiple in asked:
            position += 1
            paragraphs = _text(question, bold=f"Question {position}: ")
            if options:
                several = " (several may be chosen)" if multiple else ""
                paragraphs += _text(f"Choices{several}: " + " | ".join(options))
            if recommended:
                paragraphs += _text(f"Recommended: {recommended}")
            body, text = _envelope(paragraphs)
            row = comments.create_comment_in_tx(
                tx, ref, actor_id=actor_id, body=body, body_text=text
            )
            tx.execute(
                "INSERT INTO ticket_grill (question_comment_id, ticket_id, asker_id, question,"
                " position, round, options, recommended, multiple)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["id"],
                    ticket["id"],
                    actor_id,
                    question,
                    position,
                    round_no,
                    json.dumps(options) if options else None,
                    recommended,
                    1 if multiple else 0,
                ),
            )
        waits.park_on(tx, get_ticket(tx, str(ticket["id"])), actor_id, person)
        return read(tx, ref)


def _row(tx: Tx, ticket: sqlite3.Row, position: int) -> sqlite3.Row:
    row = tx.query_one(
        "SELECT * FROM ticket_grill WHERE ticket_id = ? AND position = ?", (ticket["id"], position)
    )
    if row is None:
        raise ApiError("not_found", "No such grill question")
    return row


def _chosen_labels(row: sqlite3.Row, chosen: list[str] | None) -> list[str]:
    """The labels the person chose, checked against the question: only a several-choice question
    takes them, each must be one of its options, none twice. Returned in the question's order."""
    if chosen is None:
        return []
    options = json.loads(row["options"]) if row["options"] else []
    if not row["multiple"]:
        raise ApiError("validation_error", "This question takes one answer", {"field": "chosen"})
    if len(set(chosen)) != len(chosen):
        raise ApiError("validation_error", "A choice was sent twice", {"field": "chosen"})
    if any(label not in options for label in chosen):
        raise ApiError(
            "validation_error", "A choice is not one of the options", {"field": "chosen"}
        )
    return [option for option in options if option in chosen]


def answer(
    db: Database,
    bus: Bus | None,
    ref: str,
    position: int,
    *,
    actor_id: str,
    text: str | None = None,
    envelope: dict[str, Any] | None = None,
    body_text: str | None = None,
    chosen: list[str] | None = None,
    check_typed: CheckTyped | None = None,
) -> dict[str, Any]:
    """A person answers question `position`: a reply comment held back (no delivery). An answer can
    be changed until it was sent. The last answer sends them all. The answer is plain `text`, or
    a rich `envelope` with its plain `body_text` (CL-253); the pairs the agent gets always carry
    the plain text.

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back. A plain `text` that is exactly one of the
    question's STORED option labels (a single-choice button) is copied, not typed: not judged."""
    with write_tx(db, bus) as tx, judged_last(check_typed) as judge:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        _require_person(tx, actor_id)
        _require_open(ticket)
        row = _row(tx, ticket, position)
        judge.copied = frozenset(json.loads(row["options"]) if row["options"] else ())
        if row["sent_at"] is not None:
            raise ApiError("conflict", "This answer was sent already", status=409)
        labels = _chosen_labels(row, chosen)
        if labels:
            # CL-253 2b: the chosen labels first (ONE paragraph, joined for display), then the
            # person's own words, if any
            own: list[dict[str, Any]] = []
            if envelope is not None and body_text is not None and body_text.strip():
                own = list(envelope["doc"].get("content") or [])
            elif text:
                own = _text(text)
            joined = {"type": "paragraph", "content": [{"type": "text", "text": "; ".join(labels)}]}
            body, body_text = _envelope([joined, *own])
        elif envelope is not None and body_text is not None:
            body = envelope
        else:
            body, body_text = _envelope(_text(text or ""))
        if not body_text.strip():
            raise ApiError("validation_error", "An answer cannot be empty", {"field": "body"})
        if len(body_text) > ANSWER_MAX:
            raise ApiError(
                "validation_error", "The answer is too long", {"field": "body", "max": ANSWER_MAX}
            )
        if row["answer_comment_id"] is None:
            reply = comments.create_comment_in_tx(
                tx,
                ref,
                actor_id=actor_id,
                body=body,
                body_text=body_text,
                parent_id=str(row["question_comment_id"]),
                route=False,
                held=True,
            )
            tx.execute(
                "UPDATE ticket_grill SET answer_comment_id = ?, answered_at = ? WHERE"
                " question_comment_id = ?",
                (reply["id"], now_iso(), row["question_comment_id"]),
            )
        else:
            comments.update_comment_in_tx(
                tx,
                str(row["answer_comment_id"]),
                actor_id=actor_id,
                body=body,
                body_text=body_text,
            )
        tx.execute(  # the list, never parsed back from the text (NULL: none chosen)
            "UPDATE ticket_grill SET chosen = ? WHERE question_comment_id = ?",
            (json.dumps(labels) if labels else None, row["question_comment_id"]),
        )
        state = read(tx, ref)
        if state["total"] == state["answered"] and state["unsent"]:
            _send(tx, ticket, actor_id)
            state = read(tx, ref)
        return state


def send(db: Database, bus: Bus | None, ref: str, *, actor_id: str) -> dict[str, Any]:
    """The person sends the answers given so far (the agent is told once)."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        _require_person(tx, actor_id)
        _require_open(ticket)
        if not read(tx, ref)["unsent"]:
            raise ApiError("conflict", "There is no answer to send", status=409)
        _send(tx, ticket, actor_id)
        return read(tx, ref)


def _send(tx: Tx, ticket: sqlite3.Row, actor_id: str) -> None:
    rows = tx.query(
        "SELECT g.*, a.body_text AS answer FROM ticket_grill g"
        " JOIN comments a ON a.id = g.answer_comment_id"
        " WHERE g.ticket_id = ? AND g.sent_at IS NULL ORDER BY g.position",
        (ticket["id"],),
    )
    total = int(
        tx.query_one("SELECT COUNT(*) AS n FROM ticket_grill WHERE ticket_id = ?", (ticket["id"],))[  # type: ignore[index]
            "n"
        ]
    )
    title = SUMMARY_TITLES[0] if ticket["grill"] else SUMMARY_TITLES[1]
    paragraphs = _text(f"{len(rows)} of {total} questions answered", bold=title)
    # CL-624: the summary COPIES stored questions and answers: redacted first, so a stored text that
    # looks like a key can never stop the round from being sent
    for r in rows:
        # (`redact_copied` never makes a text longer: the summary is never longer than before)
        paragraphs += _text(redact_copied(str(r["question"])), bold=f"{r['position']}. ")
        paragraphs += _text(redact_copied(str(r["answer"])))
    body, text = _envelope(paragraphs)
    summary = comments.create_comment_in_tx(
        tx, str(ticket["id"]), actor_id=actor_id, body=body, body_text=text
    )
    tx.execute(  # its lasting identity: a reader never sees it, whatever its text becomes
        "INSERT OR IGNORE INTO grill_summaries (comment_id, ticket_id) VALUES (?, ?)",
        (summary["id"], ticket["id"]),
    )
    now = now_iso()
    for r in rows:
        tx.execute(
            "UPDATE ticket_grill SET sent_at = ? WHERE question_comment_id = ?",
            (now, r["question_comment_id"]),
        )
    fresh = get_ticket(tx, str(ticket["id"]))
    # the person had the ball (their comment may have cleared the wait already): the agent has it
    if fresh["waiting_on_id"] in (None, actor_id):
        waits.set_wait(tx, fresh, actor_id, str(rows[0]["asker_id"]), False)
