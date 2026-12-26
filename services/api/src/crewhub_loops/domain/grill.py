"""CL-245 Grill, opened to every ticket by CL-272: an agent puts a ROUND of questions to a person on
any ticket; the person answers them one by one (a choice is one click).

A question is an ordinary comment of the agent; an answer is an ordinary REPLY comment of the
person, held back (no delivery of its own). `ticket_grill` says which comments they are, in which
order, and whether the answer was sent. The agent is told ONCE: when the last question is answered,
or when the person sends the answers so far, the server posts one comment of the person with the
pairs (the usual comment routing delivers it) and the ticket's wait flips from the person to the
asking agent. A round may offer choices and a recommended answer per question; a ticket may be
asked again (a new round) at any time. A round can be withdrawn (CL-813): its questions that were
not sent yet are marked, lose their buttons, refuse an answer and are never sent; the other rounds
stay."""

import json
import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.grill import ANSWER_MAX, MAX_QUESTIONS, AnswerSeen, QuestionIn
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    comment_erase,
    comments,
    external_limits,
    left_asker,
    role_asks,
    waits,
)
from crewhub_loops.domain.agent_validation import redact_copied
from crewhub_loops.domain.common import (
    CheckTyped,
    Reader,
    create_deliveries,
    judged_last,
    load_party,
)
from crewhub_loops.domain.projects import (
    get_project_by_id,
    project_is_archived,
    require_active_project,
)
from crewhub_loops.domain.routing import Route, mark_copied_handles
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


def read(reader: Reader, ref: str, *, eraser: bool = False) -> dict[str, Any]:
    """`GET /api/tickets/{ref}/grill`: the questions of the ticket, in order, with their state. An
    answer is a comment of the thread from the moment it is saved: what is held back is its DELIVERY
    (the agent is told once), not its visibility. `eraser`: the caller may erase texts for good
    (`comment_erase.may`), so each question says whether it can be erased now."""
    ticket = get_ticket(reader, ref)
    rows = reader.query(
        "SELECT g.*, a.body_text AS answer, a.body_json AS answer_body, a.id AS live_answer,"
        " a.edited_at AS answer_edited_at, q.body_json AS question_body,"
        " w.display_name AS withdrawn_by_name FROM ticket_grill g"
        " JOIN comments q ON q.id = g.question_comment_id"
        " LEFT JOIN comments a ON a.id = g.answer_comment_id AND a.deleted_at IS NULL"
        " LEFT JOIN principals w ON w.id = g.withdrawn_by"
        " WHERE g.ticket_id = ? ORDER BY g.position",
        (ticket["id"],),
    )
    eraser = eraser and not project_is_archived(
        get_project_by_id(reader, str(ticket["project_id"]))
    )
    erased = {r["position"]: _erased(reader, r["question_body"]) for r in rows}
    questions = [
        {
            "position": r["position"],
            "question_comment_id": r["question_comment_id"],
            "question": r["question"],
            "answer": None if erased[r["position"]] else r["answer"],
            "answer_body": json.loads(r["answer_body"])
            if r["answer_body"] and not erased[r["position"]]
            else None,
            "answer_edited_at": r["answer_edited_at"],
            "answer_comment_id": r["answer_comment_id"],
            "answered_at": r["answered_at"],
            "sent": r["sent_at"] is not None,
            "round": r["round"],
            "options": json.loads(r["options"]) if r["options"] else None,
            "recommended": r["recommended"],
            "multiple": bool(r["multiple"]),
            "chosen": json.loads(r["chosen"]) if r["chosen"] else None,
            "withdrawn_at": r["withdrawn_at"],
            "withdrawn_by": r["withdrawn_by"],
            "withdrawn_by_name": r["withdrawn_by_name"],
            "erased": erased[r["position"]],
            "can_erase": eraser and comment_erase.offered_of_question(r, r["question_body"]),
        }
        for r in rows
    ]
    # the counts are of the questions that still count: a withdrawn one (CL-813) is never answered
    # or sent any more, so it neither holds the round's send back nor waits to be sent
    # (an unsent answer whose comment was soft-deleted is no answer: never counted, sent or
    # republished; a SENT question stays answered whatever happens to its comment later)
    live = [r for r in rows if r["withdrawn_at"] is None]
    answered = sum(1 for r in live if r["sent_at"] is not None or r["live_answer"] is not None)
    unsent = sum(1 for r in live if r["live_answer"] is not None and r["sent_at"] is None)
    return {
        "questions": questions,
        "total": len(live),
        "answered": answered,
        "unsent": unsent,
        "withdrawn": len(questions) - len(live),
    }


def _erased(reader: Reader, body_json: str) -> dict[str, Any] | None:
    found = comments.erased_of(body_json)
    if found is None:
        return None
    who = reader.query_one("SELECT display_name FROM principals WHERE id = ?", (found["by"],))
    return {"by": found["by"] if who is None else str(who["display_name"]), "at": found["at"]}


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
        role_asks.ask(
            tx, actor_id, "card.ask", str(ticket["project_id"]), on=("ticket", str(ticket["id"]))
        )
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
                tx,
                ref,
                timestamp_action="card.ask",
                actor_id=actor_id,
                body=body,
                body_text=text,
                infer_wait=False,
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
        if waits.park_for_question(
            tx, get_ticket(tx, str(ticket["id"])), actor_id, person, action="card.ask"
        ):
            tx.execute(  # CL-813: this round's ask created the wait (`_round_of_wait`)
                "UPDATE ticket_grill SET wait_history_id = (SELECT MAX(id) FROM ticket_history"
                " WHERE ticket_id = ? AND field = 'waiting_on') WHERE ticket_id = ? AND round = ?",
                (ticket["id"], ticket["id"], round_no),
            )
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


def _saved(tx: Tx, row: sqlite3.Row) -> AnswerSeen | None:
    """The answer that stands under the question now; a deleted one is none."""
    found = tx.query_one(
        "SELECT id, edited_at FROM comments WHERE id = ? AND deleted_at IS NULL",
        (row["answer_comment_id"],),
    )
    if found is None:
        return None
    return AnswerSeen(answer_comment_id=str(found["id"]), edited_at=found["edited_at"])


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
    seen: AnswerSeen | None = None,
    ask_seen: bool = False,
    check_typed: CheckTyped | None = None,
) -> dict[str, Any]:
    """A person answers question `position`: a reply comment held back (no delivery). An answer can
    be changed until it was sent. The last answer sends them all. The answer is plain `text`, or
    a rich `envelope` with its plain `body_text` (CL-253); the pairs the agent gets always carry
    the plain text.

    `seen`: the saved answer this one began from, None when there was none. With `ask_seen`, and
    another one there now, nothing is saved.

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
        if row["withdrawn_at"] is not None:
            raise ApiError("conflict", "This question was withdrawn", status=409)
        if ask_seen and seen != _saved(tx, row):
            raise ApiError(
                "answer_changed", "This answer was changed since you started; nothing was saved"
            )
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
            mark_copied_handles(body, {"type": "doc", "content": own})
        elif envelope is not None and body_text is not None:
            body = envelope
        else:
            body, body_text = _envelope(_text(text or ""))
            if text is not None and text in judge.copied:
                mark_copied_handles(body)
        if not body_text.strip():
            raise ApiError("validation_error", "An answer cannot be empty", {"field": "body"})
        if len(body_text) > ANSWER_MAX:
            raise ApiError(
                "validation_error", "The answer is too long", {"field": "body", "max": ANSWER_MAX}
            )
        role_asks.ask(tx, actor_id, "card.answer", str(ticket["project_id"]))
        if row["answer_comment_id"] is None or tx.query_one(
            "SELECT 1 FROM comments WHERE id = ? AND deleted_at IS NOT NULL",
            (row["answer_comment_id"],),
        ):  # none yet, or a deleted one (never edited back to life): a new answer comment
            reply = comments.create_comment_in_tx(
                tx,
                ref,
                timestamp_action="card.answer",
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
                announce=True,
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
        role_asks.ask(tx, actor_id, "card.answer", str(ticket["project_id"]))
        _send(tx, ticket, actor_id)
        return read(tx, ref)


def _positions(numbers: list[int]) -> str:
    """`question 2`, `questions 1 and 3`, `questions 1, 3 and 4`: exactly these, never a range."""
    words = [str(n) for n in numbers]
    if len(words) == 1:
        return f"question {words[0]}"
    return f"questions {', '.join(words[:-1])} and {words[-1]}"


def withdraw_round(
    db: Database, bus: Bus | None, ref: str, round_no: int, *, actor_id: str
) -> dict[str, Any]:
    """CL-813: take ONE round back. Its questions that were not sent yet are marked withdrawn (who,
    when): they lose their buttons, an answer to them is refused and they are never sent. A saved
    answer of the round that was not sent stays a comment of the thread, never sent.

    The other rounds stay as they are. When the withdraw leaves no unanswered question while
    answers of other rounds wait to be sent, they are SENT now, exactly as the last answer would
    send them (`_send`, as the person who gave them): nothing is stranded. When it leaves no open
    question at all, the ticket's wait on a person is cleared only when it is the rounds' own wait
    (its recorded asker asked a round of this ticket); a wait somebody else put stays.

    One comment of the one who withdrew names the withdrawn questions and @mentions the round's
    asker when someone else withdrew it, so the asker is always told; the thread shows it to
    everyone (`crewhub ticket comments`, the board, the phone). The comment is no reply (`held`):
    a person who withdraws keeps any other wait on them.

    Refusals, in order: 404 for a round the ticket does not have, 403 for anyone
    `waits.may_withdraw_round` refuses, 409 for a Done, archived or held ticket, 409 when nothing
    of the round is open any more (all sent, or withdrawn already)."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        rows = tx.query(
            "SELECT g.*, (a.id IS NOT NULL) AS kept FROM ticket_grill g"
            " LEFT JOIN comments a ON a.id = g.answer_comment_id AND a.deleted_at IS NULL"
            " WHERE g.ticket_id = ? AND g.round = ? ORDER BY g.position",
            (ticket["id"], round_no),
        )
        if not rows:
            raise ApiError("not_found", "No such round of questions")
        asker_id = str(rows[0]["asker_id"])
        if not waits.may_withdraw_round(tx, actor_id, ticket, asker_id):
            raise ApiError(
                "forbidden",
                "Only the one who asked, the project lead, an operator or an admin may withdraw"
                " a round",
            )
        _require_open(ticket)
        open_rows = [r for r in rows if r["sent_at"] is None and r["withdrawn_at"] is None]
        if not open_rows:
            raise ApiError("conflict", f"Nothing of round {round_no} is open any more", status=409)
        role_asks.ask(
            tx,
            actor_id,
            "card.withdraw",
            str(ticket["project_id"]),
            on=("ticket", str(ticket["id"])),
        )
        now = now_iso()
        for r in open_rows:
            tx.execute(
                "UPDATE ticket_grill SET withdrawn_at = ?, withdrawn_by = ?"
                " WHERE question_comment_id = ?",
                (now, actor_id, r["question_comment_id"]),
            )
        which = _positions([int(r["position"]) for r in open_rows])
        asked_by = "" if asker_id == actor_id else f" (asked by {asker_id})"
        lines = [
            f"{which}{asked_by} will not be answered or sent; the other rounds stay as they are."
        ]
        kept = sum(1 for r in open_rows if r["kept"])
        if kept:
            was = (
                "saved answer of this round was"
                if kept == 1
                else "saved answers of this round were"
            )
            lines.append(f"{kept} {was} not sent.")
        body, text = _envelope(_text("\n".join(lines), bold=f"Round {round_no} withdrawn: "))
        # routed as usual, but it is no reply: a person who withdraws a round while another one
        # waits on them keeps that wait (`held`); the asker is told by a delivery of its own
        note = comments.create_comment_in_tx(
            tx,
            ref,
            timestamp_action="card.withdraw",
            actor_id=actor_id,
            body=body,
            body_text=text,
            held=True,
        )
        _tell_asker(tx, get_ticket(tx, str(ticket["id"])), str(note["id"]), actor_id, asker_id)
        state = read(tx, ref)
        if state["total"] == state["answered"] and state["unsent"]:
            # every question left is answered: send them now, as the last answer would have, but
            # as no reply of the person (no Review ticket moves back, no other wait is touched)
            # in the name of who answered, but a write of the one who withdraws: when that would
            # wake somebody an external bot may not wake, the whole withdraw is refused and the
            # saved answers stay in the open round
            with external_limits.written_by(tx, actor_id):
                fresh = get_ticket(tx, str(ticket["id"]))
                _send(tx, fresh, _answerer(tx, ticket), withdrawer=actor_id)
        else:
            _clear_own_wait(tx, ticket, actor_id, round_no)
        return read(tx, ref)


def _tell_asker(tx: Tx, ticket: sqlite3.Row, comment_id: str, actor_id: str, asker_id: str) -> None:
    """One delivery of the withdraw note (CL-813) or of a summary (CL-886) to the round's asker,
    by its exact id (never a parsed
    `@mention`, which grants no comment standing either): only when someone else withdrew, the
    asker still has standing on the ticket (its assignee, a member agent or the lead, an operator)
    and receives deliveries, the ticket is not held, and routing did not reach it already."""
    asker = load_party(tx, asker_id)
    if (
        asker_id == actor_id
        or ticket["held_at"] is not None
        or asker is None
        or asker.kind != "agent"
        or not asker.receives_deliveries
        or not (
            asker_id == ticket["assignee_id"]
            or waits._is_member_agent(tx, asker_id, ticket)
            or waits._is_operator(tx, asker_id)
        )
        or tx.query_one(
            "SELECT 1 FROM deliveries WHERE comment_id = ? AND recipient_id = ?",
            (comment_id, asker_id),
        )
    ):
        return
    event = tx.query_one(
        "SELECT seq FROM events WHERE type = 'comment.created' AND ticket_id = ?"
        " AND json_extract(payload, '$.commentId') = ?",
        (ticket["id"], comment_id),
    )
    assert event is not None  # emitted by create_comment_in_tx in this transaction
    create_deliveries(
        tx, int(event["seq"]), str(ticket["id"]), [Route(asker_id, "comment")], comment_id
    )


def _answerer(tx: Tx, ticket: sqlite3.Row) -> str:
    """The person who gave the answers waiting to be sent (the author of the first of them)."""
    row = tx.query_one(
        "SELECT a.author_id FROM ticket_grill g JOIN comments a ON a.id = g.answer_comment_id"
        " AND a.deleted_at IS NULL"
        " WHERE g.ticket_id = ? AND g.sent_at IS NULL AND g.withdrawn_at IS NULL"
        " ORDER BY g.position LIMIT 1",
        (ticket["id"],),
    )
    assert row is not None  # the caller saw an unsent answer in the same transaction
    return str(row["author_id"])


def _round_of_wait(tx: Tx, ticket: sqlite3.Row) -> int | None:
    """The round whose ask created the ticket's current wait, while nobody changed it since: the
    latest change of the wait is that ask's own history row, and its asker is still on record
    (migration 046 clears the asker on any other write of the wait). None: somebody else's."""
    latest = tx.query_one(
        "SELECT MAX(id) AS id FROM ticket_history WHERE ticket_id = ? AND field = 'waiting_on'",
        (ticket["id"],),
    )
    if latest is None or latest["id"] is None:
        return None
    row = tx.query_one(
        "SELECT round, asker_id FROM ticket_grill WHERE ticket_id = ? AND wait_history_id = ?"
        " LIMIT 1",
        (ticket["id"], latest["id"]),
    )
    if row is None or row["asker_id"] != ticket["waiting_asker_id"]:
        return None
    return int(row["round"])


def _clear_own_wait(tx: Tx, ticket: sqlite3.Row, actor_id: str, round_no: int) -> None:
    """No open question is left: the wait on a person goes, but only a wait that THIS round's ask
    created (or the ask of a round that is withdrawn as well, so nothing of it is answered any
    more), unchanged since, and only when `waits.may_withdraw` lets the caller take it back. Any
    other wait is somebody else's and stays."""
    still_open = tx.query_one(
        "SELECT 1 FROM ticket_grill WHERE ticket_id = ? AND sent_at IS NULL"
        " AND withdrawn_at IS NULL LIMIT 1",
        (ticket["id"],),
    )
    fresh = get_ticket(tx, str(ticket["id"]))
    if still_open is not None or not waits.is_person(tx, fresh["waiting_on_id"]):
        return
    owner = _round_of_wait(tx, fresh)
    if owner is None:
        return
    if owner != round_no and tx.query_one(
        "SELECT 1 FROM ticket_grill WHERE ticket_id = ? AND round = ? AND sent_at IS NOT NULL",
        (ticket["id"], owner),
    ):
        return  # the round that put it was (partly) sent: not a withdrawn round's wait
    if waits.may_withdraw(tx, actor_id, fresh):
        waits.clear_withdrawn(tx, fresh, actor_id, action="card.withdraw")


def _send(tx: Tx, ticket: sqlite3.Row, actor_id: str, *, withdrawer: str | None = None) -> None:
    """Send the unsent answers in one summary comment of the person `actor_id`. With `withdrawer`
    (a withdraw sends what is left, CL-813) the summary is no reply of the person, so no Review
    ticket moves back and no wait is cleared by it. The wait moves to the asker only when there
    is none, or when it is a round's own (`_round_of_wait`) AND `waits.may_withdraw` lets the
    withdrawer take that wait back; otherwise it stays exactly as it is. The wait goes to the asker
    of the OLDEST round in the summary; every asker in it is told by a delivery (CL-886), but only
    that one holds the wait. Never to an asker that was taken out of the project since: then the
    ticket says so (`left_asker`), and it waits on nobody when no other asker is left."""
    reply = withdrawer is None
    rows = tx.query(
        "SELECT g.*, a.body_text AS answer FROM ticket_grill g"
        " JOIN comments a ON a.id = g.answer_comment_id AND a.deleted_at IS NULL"
        " WHERE g.ticket_id = ? AND g.sent_at IS NULL AND g.withdrawn_at IS NULL"
        " ORDER BY g.position",
        (ticket["id"],),
    )
    total = int(
        tx.query_one(  # type: ignore[index]
            "SELECT COUNT(*) AS n FROM ticket_grill WHERE ticket_id = ? AND withdrawn_at IS NULL",
            (ticket["id"],),
        )["n"]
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
        tx,
        str(ticket["id"]),
        # A withdrawal can send someone else's saved answers under their original author.
        timestamp_action="card.answer" if reply else "card.withdraw",
        actor_id=actor_id,
        body=body,
        body_text=text,
        held=not reply,
        mentions=False,  # it copies the person's words: a handle in an answer wakes nobody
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
    # CL-886: routing wakes the assignee only; every OTHER asker whose round is in this summary is
    # told once by its exact id (an asker of two rounds once, the assignee never twice)
    asked: dict[str, list[str]] = {}
    for r in rows:
        asked.setdefault(str(r["asker_id"]), []).append(str(r["question_comment_id"]))
    gone = [a for a, questions in asked.items() if left_asker.gone(tx, ticket, a, questions)]
    holder = next((a for a in asked if a not in gone), None)
    for asker_id in (a for a in asked if a not in gone):
        _tell_asker(tx, get_ticket(tx, str(ticket["id"])), str(summary["id"]), actor_id, asker_id)
    for asker_id in gone:
        left_asker.tell(tx, ticket, asker_id)
    fresh = get_ticket(tx, str(ticket["id"]))
    if withdrawer is not None:
        if fresh["waiting_on_id"] is None or (
            _round_of_wait(tx, fresh) is not None and waits.may_withdraw(tx, withdrawer, fresh)
        ):
            waits.set_wait(tx, fresh, actor_id, holder, False, card_action="card.withdraw")
        return
    # the person had the ball (their comment may have cleared the wait already): the agent has it
    if fresh["waiting_on_id"] in (None, actor_id):
        waits.set_wait(tx, fresh, actor_id, holder, False, card_action="card.answer")
