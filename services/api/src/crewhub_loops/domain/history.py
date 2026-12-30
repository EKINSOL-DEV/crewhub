"""`ticket_history` reads (writes go through `Tx.add_history`)."""

import json
import sqlite3
from typing import Any

from crewhub_loops.domain.common import Reader, decode_cursor, encode_cursor
from crewhub_loops.domain.milestones import milestone_key
from crewhub_loops.domain.tickets import get_ticket


def _loads(value: str | None) -> Any:
    return None if value is None else json.loads(value)


def list_history(
    reader: Reader,
    ref: str,
    *,
    limit: int = 50,
    cursor: str | None = None,
    hide_answers: bool = False,
) -> tuple[list[sqlite3.Row], list[tuple[Any, Any]], str | None]:
    """Newest first. Returns (rows, decoded (old, new) pairs, next cursor). `hide_answers` (a reader
    key, CL-313): the edit and delete lines of a comment that is hidden from that key
    (`comments.reader_hidden_ids`, the SAME function the comments use) are left out, as is any
    whose own text starts like the answers comment."""
    ticket = get_ticket(reader, ref)
    after = decode_cursor(cursor, 1)
    params: list[object] = [ticket["id"]]
    where = "ticket_id = ?"
    if after is not None:
        where += " AND id < ?"
        params.append(int(after[0]))
    rows = reader.query(
        f"SELECT * FROM ticket_history WHERE {where} ORDER BY id DESC LIMIT ?",  # noqa: S608
        (*params, limit + 1),
    )
    page = rows[:limit]
    next_cursor = encode_cursor([page[-1]["id"]]) if len(rows) > limit else None
    values = [(_loads(r["old"]), _loads(r["new"])) for r in page]
    if hide_answers:
        from crewhub_loops.domain.comments import hides_answer_text, reader_hidden_ids

        hidden = reader_hidden_ids(reader, str(ticket["id"]))
        keep = [
            not (
                r["field"] in ("comment.edited", "comment.deleted", "comment.erased")
                and any(
                    isinstance(v, dict)
                    and (v.get("commentId") in hidden or hides_answer_text(v.get("text")))
                    for v in pair
                )
            )
            for r, pair in zip(page, values, strict=True)
        ]
        page = [r for r, k in zip(page, keep, strict=True) if k]
        values = [v for v, k in zip(values, keep, strict=True) if k]
    return page, _milestone_refs(reader, page, values), next_cursor


def _milestone_refs(
    reader: Reader, rows: list[sqlite3.Row], values: list[tuple[Any, Any]]
) -> list[tuple[Any, Any]]:
    """A `milestone` row stores milestone ids; the reader gets `{id, key, title}` (one query)."""
    ids = sorted(
        {
            v
            for r, pair in zip(rows, values, strict=True)
            if r["field"] == "milestone"
            for v in pair
            if isinstance(v, str)
        }
    )
    if not ids:
        return values
    marks = ", ".join("?" for _ in ids)
    refs = {
        str(m["id"]): {
            "id": m["id"],
            "key": milestone_key(str(m["project_key"]), int(m["number"])),
            "title": m["title"],
        }
        for m in reader.query(
            "SELECT m.id, m.number, m.title, p.key AS project_key FROM milestones m"  # noqa: S608
            f" JOIN projects p ON p.id = m.project_id WHERE m.id IN ({marks})",
            tuple(ids),
        )
    }
    return [
        (refs.get(o, o), refs.get(n, n)) if r["field"] == "milestone" else (o, n)
        for r, (o, n) in zip(rows, values, strict=True)
    ]
