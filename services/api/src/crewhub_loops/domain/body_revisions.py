"""CL-319: the previous text of a ticket description (`ticket_body_revisions`, migration 065).

One row per change of the description, written by `update_ticket` in the same transaction, holding
ONLY the previous TEXT: the envelope and its plain text. Reading it back: an image in an old body is
in the envelope by its attachment id (`/api/attachments/<id>/raw`); the revision does not copy or
pin the file, so it shows as long as the attachment exists, and a reader sees a broken image
reference (the id is still there) once it was deleted."""

import json
import sqlite3
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader, clip, snippet
from crewhub_loops.domain.tx import Tx, dumps
from crewhub_loops.richtext.markdown_out import doc_to_markdown
from crewhub_loops.timeutil import now_iso

LIST_LIMIT = 100


def keep(tx: Tx, ticket: sqlite3.Row, actor_id: str) -> None:
    """Called when the description REALLY changes: keeps what it was."""
    tx.execute(
        "INSERT INTO ticket_body_revisions (ticket_id, version, actor_id, ts, body_json, body_text)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            ticket["id"],
            ticket["version"],
            actor_id,
            now_iso(),
            ticket["body_json"],
            str(ticket["body_text"] or ""),
        ),
    )


def replace_body(
    tx: Tx, ticket: sqlite3.Row, actor_id: str, envelope: dict[str, Any], body_text: str
) -> bool:
    """The ONE place, besides `update_ticket` (which keeps through `keep` inside its own UPDATE),
    that overwrites a description: keeps the previous text in this transaction, writes the new one
    and leaves the ticket's history line (who, snippets). False when the text did not change.
    A source-text test fails when another statement writes `tickets.body_json` or `body_text`."""
    new_json = dumps(envelope)
    if new_json == ticket["body_json"]:
        return False
    keep(tx, ticket, actor_id)
    tx.execute(
        "UPDATE tickets SET body_json = ?, body_text = ? WHERE id = ?",
        (new_json, body_text, ticket["id"]),
    )
    tx.add_history(
        str(ticket["id"]),
        actor_id,
        "body",
        snippet(str(ticket["body_text"] or "")),
        snippet(body_text),
    )
    return True


def _who(reader: Reader, actor_id: str) -> dict[str, Any]:
    row = reader.query_one(
        "SELECT id, kind, display_name FROM principals WHERE id = ?", (actor_id,)
    )
    if row is None:
        return {"id": actor_id, "kind": "system", "displayName": actor_id}
    return {"id": row["id"], "kind": row["kind"], "displayName": row["display_name"]}


def list_revisions(reader: Reader, ticket_id: str, limit: int = LIST_LIMIT) -> list[dict[str, Any]]:
    """Newest first: id, the version the text had, who replaced it, when, a short excerpt."""
    rows = reader.query(
        "SELECT id, version, actor_id, ts, body_text FROM ticket_body_revisions"
        " WHERE ticket_id = ? ORDER BY id DESC LIMIT ?",
        (ticket_id, max(1, min(limit, LIST_LIMIT))),
    )
    return [
        {
            "id": r["id"],
            "version": r["version"],
            "changedBy": _who(reader, str(r["actor_id"])),
            "changedAt": r["ts"],
            "excerpt": clip(str(r["body_text"]), 200),
        }
        for r in rows
    ]


def get_revision(reader: Reader, ticket_id: str, revision_id: int) -> dict[str, Any]:
    row = reader.query_one(
        "SELECT id, version, actor_id, ts, body_json, body_text FROM ticket_body_revisions"
        " WHERE ticket_id = ? AND id = ?",
        (ticket_id, revision_id),
    )
    if row is None:
        raise ApiError("not_found", "Revision not found")
    plain = str(row["body_text"] or "")
    envelope: Any = None
    markdown = ""
    rendered = True
    if row["body_json"] is not None:
        try:  # a corrupt or odd stored envelope is never a 500: the plain text stands in
            envelope = json.loads(row["body_json"])
            doc = envelope.get("doc") if isinstance(envelope, dict) else None
            if not isinstance(doc, dict):
                raise ValueError("no document")
            markdown = doc_to_markdown(doc)
            if not markdown.strip() and plain.strip():  # a document that renders to nothing
                raise ValueError("nothing rendered")
        except Exception:  # noqa: BLE001 - whatever the renderer cannot walk
            envelope = None
            markdown = plain
            rendered = False
    return {
        "id": row["id"],
        "version": row["version"],
        "changedBy": _who(reader, str(row["actor_id"])),
        "changedAt": row["ts"],
        "body": envelope,
        "bodyMarkdown": markdown,
        "bodyText": plain,
        "rendered": rendered,
    }
