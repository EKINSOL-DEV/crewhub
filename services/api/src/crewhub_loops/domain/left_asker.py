"""CL-853: a person answered a card, and the agent that asked was taken out of the project since.

crewhub gives that agent nothing back, so nobody would go on with the answer. So it says so on the
ticket, once each time an agent leaves, and tells somebody who can take it over: the project's lead,
or the human admins of the project when that lead hears nothing any more. The line is crewhub's own:
it names nobody and gives nobody access (`write_boundary.mentions`)."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from crewhub_loops.domain import stood_then, takes_over, ties
from crewhub_loops.domain.common import create_deliveries
from crewhub_loops.domain.routing import Route
from crewhub_loops.domain.tx import Tx, dumps
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

LINE = (
    "The agent that asked this is no longer in this project, so it cannot go on with the answer."
    " Somebody of the project must take this over, or ask the agent again."
)


def gone(tx: Tx, ticket: sqlite3.Row, asker_id: str, questions: Sequence[str]) -> bool:
    """Taken out of the project after it asked these questions, and nobody asked it since."""
    project_id = str(ticket["project_id"])
    asked = max(
        str(row["created_at"])
        for question in questions
        for row in tx.query("SELECT created_at FROM comments WHERE id = ?", (question,))
    )
    return (
        stood_then.removed_since(tx, asker_id, project_id, asked)
        and not stood_then.could_work(tx, asker_id, project_id, now_iso())
        and ties.held(tx, asker_id, "comment.create", ("ticket", str(ticket["id"]))) is None
    )


def tell(tx: Tx, ticket: sqlite3.Row, asker_id: str) -> None:
    from crewhub_loops.domain.tickets import plain_doc  # noqa: PLC0415 - import cycle

    ticket_id = str(ticket["id"])
    said = tx.query_one(
        "SELECT ts FROM events WHERE ticket_id = ? AND type = 'comment.created'"
        " AND json_extract(payload, '$.askerLeft') = ? ORDER BY seq DESC LIMIT 1",
        (ticket_id, asker_id),
    )
    project_id = str(ticket["project_id"])
    if said is not None and not stood_then.removed_since(tx, asker_id, project_id, str(said["ts"])):
        return  # it did not leave again since
    comment_id = new_id(PREFIXES["comment"])
    tx.execute(
        "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json, body_text,"
        " created_at) VALUES (?, ?, ?, 'system', 'normal', ?, ?, ?)",
        (comment_id, ticket_id, comment_id, dumps(plain_doc(LINE)), LINE, now_iso()),
    )
    lead, people = None, []
    if not takes_over.quiet(tx, ticket):
        lead = takes_over.lead(tx, project_id, besides=asker_id)
        people = takes_over.admins(tx, project_id) if lead is None else []
    if lead is not None and lead.kind == "user":
        people = [lead.id]
    seq = tx.emit(
        "comment.created",
        actor_id="system",
        ticket_id=ticket_id,
        payload={
            "commentId": comment_id,
            "parentId": None,
            "askerLeft": asker_id,
            **({"tells": people} if people else {}),
        },
    )
    if lead is not None and lead.kind == "agent":
        create_deliveries(tx, seq, ticket_id, [Route(lead.id, "comment")], comment_id)
