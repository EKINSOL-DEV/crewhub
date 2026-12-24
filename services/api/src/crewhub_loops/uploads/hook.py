"""The T2b `AttachmentHook` backed by the `attachments` table (PLAN §2a "Nodes").

    hook = attachment_hook(db, principal_id, ticket_id)   # ticket_id None = ticket not created yet
    sanitize_envelope(raw, hook=hook)

An attachment node may name a row that exists, is not deleted, and is either the caller's own
unbound draft or already on this ticket. The trusted attrs come from the row, so a stale or
foreign `src`, `width`, `height`, `name`, `size` or `mime` never persists.
"""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.richtext.profiles import IMAGE_SRC_RE
from crewhub_loops.richtext.sanitize import (
    AttachmentHook,
    AttachmentRef,
    RichTextError,
    to_api_error,
)
from crewhub_loops.uploads.sniff import IMAGE_MIMES


def _named(body_json: str | None) -> set[str]:
    """The files a stored text shows: its nodes, not an id that stands in the words."""
    found: set[str] = set()
    nodes = [json.loads(body_json)["doc"]] if body_json else []
    while nodes:
        node = nodes.pop()
        attrs = node.get("attrs") or {}
        if node.get("type") == "fileAttachment":
            found.add(str(attrs.get("attachmentId")))
        elif src := IMAGE_SRC_RE.fullmatch(str(attrs.get("src"))):
            found.add(src[1])
        nodes.extend(node.get("content") or [])
    return found


class RemovedFiles:
    """The removed files a text that is being saved still shows (CL-966). The hook lets one through
    only when it belonged to the same place, and notes it here; `check` runs inside the write, on
    the text as it is stored at that moment: it must show that file already. So a text can be saved
    after a file in it was removed, and nobody can put a removed file into a text."""

    def __init__(self) -> None:
        self.ids: list[str] = []

    def check(self, tx: Reader, stored: sqlite3.Row) -> None:
        named = _named(stored["body_json"]) if self.ids else set()
        for attachment_id in self.ids:
            if attachment_id not in named:
                raise to_api_error(
                    RichTextError(f"attachment[{attachment_id}]", "attachment_unknown")
                )

    def without(self, ids: Iterable[str]) -> list[str]:
        """What is left to bind: a removed file is not bound again."""
        return [i for i in ids if i not in self.ids]


def attachment_hook(
    db: Database, principal_id: str, ticket_id: str | None, removed: RemovedFiles | None = None
) -> AttachmentHook:
    def hook(ref: AttachmentRef) -> Mapping[str, Any]:
        row = db.query_one(
            "SELECT ticket_id, uploader_id, filename, mime, size, width, height, dm_message_id,"
            " report_id, report_comment_id, deleted_at FROM attachments"
            " WHERE id = ? AND purpose IS NULL",
            (ref.attachment_id,),
        )
        path = f"attachment[{ref.attachment_id}]"
        if row is None:
            raise RichTextError(path, "attachment_unknown")
        if row["deleted_at"] is not None:
            if removed is None or ticket_id is None or row["ticket_id"] != ticket_id:
                raise RichTextError(path, "attachment_unknown")
            removed.ids.append(ref.attachment_id)
        if row["dm_message_id"] is not None:  # a chat message's file is never a ticket's (CL-179)
            raise RichTextError(path, "attachment_foreign")
        if row["report_id"] is not None or row["report_comment_id"] is not None:
            raise RichTextError(path, "attachment_foreign")  # nor a report's (CL-498)
        own_draft = row["ticket_id"] is None and row["uploader_id"] == principal_id
        on_ticket = ticket_id is not None and row["ticket_id"] == ticket_id
        if not (own_draft or on_ticket):
            raise RichTextError(path, "attachment_foreign")
        if ref.kind == "image":
            if row["mime"] not in IMAGE_MIMES or row["width"] is None or row["height"] is None:
                raise RichTextError(path, "attachment_not_image")
            return {
                "src": f"/api/attachments/{ref.attachment_id}/raw",
                "width": row["width"],
                "height": row["height"],
            }
        return {"name": row["filename"], "size": row["size"], "mime": row["mime"]}

    return hook


def dm_attachment_hook(
    db: Database, principal_id: str, thread_agent_id: str, client_id: str
) -> AttachmentHook:
    """The hook of a chat message (CL-179): the caller's own unbound draft, or one already on a
    message of THIS thread that the caller wrote under the same `clientId` (a retry of a send whose
    first answer was lost returns the stored message instead of failing).

    Unlike a ticket's, the stored node carries NO name: a file node is `{attachmentId}` and an image
    `{src, width, height}`. The message's key check therefore never sees a file name (a name such as
    `dekselmannetje-9d05e501-01M1AA3...stl` is one long run the check reads as a key), and nothing a
    client sends as a label or alt is stored; `domain/dm.py message_out` puts the name back from the
    attachment row when it reads the message (its thread's participants can read the row anyway)."""

    def hook(ref: AttachmentRef) -> Mapping[str, Any]:
        row = db.query_one(
            "SELECT a.ticket_id, a.uploader_id, a.filename, a.mime, a.size, a.width, a.height,"
            " a.dm_message_id, a.report_id, a.report_comment_id, m.author_id, m.client_id,"
            " dt.agent_id AS thread_agent"
            " FROM attachments a LEFT JOIN dm_messages m ON m.id = a.dm_message_id"
            " LEFT JOIN dm_threads dt ON dt.id = m.thread_id"
            " WHERE a.id = ? AND a.deleted_at IS NULL AND a.purpose IS NULL",
            (ref.attachment_id,),
        )
        path = f"attachment[{ref.attachment_id}]"
        if row is None:
            raise RichTextError(path, "attachment_unknown")
        own_draft = (
            row["ticket_id"] is None
            and row["dm_message_id"] is None
            and row["report_id"] is None
            and row["report_comment_id"] is None
            and row["uploader_id"] == principal_id
        )
        on_this_message = (
            row["dm_message_id"] is not None
            and row["thread_agent"] == thread_agent_id
            and row["author_id"] == principal_id
            and row["client_id"] == client_id
        )
        if not (own_draft or on_this_message):
            raise RichTextError(path, "attachment_foreign")
        if ref.kind == "image":
            if row["mime"] not in IMAGE_MIMES or row["width"] is None or row["height"] is None:
                raise RichTextError(path, "attachment_not_image")
            # `alt: None` drops the client's alt: the stored node is the reference and the size only
            return {
                "src": f"/api/attachments/{ref.attachment_id}/raw",
                "width": row["width"],
                "height": row["height"],
                "alt": None,
            }
        return {}  # a file node is the reference only: name, size and mime are read from the row

    return hook


def report_attachment_hook(
    db: Database,
    principal_id: str,
    *,
    report_id: str | None,
    comment_id: str | None = None,
    removed: RemovedFiles | None = None,
) -> AttachmentHook:
    """The hook of a report body (`comment_id` None) or of a report comment (CL-498): the caller's
    own unbound draft, or a file already on THIS report (for its body) or on THIS comment. A file
    of a ticket, a ticket comment, a chat message or another report is `attachment_foreign`, the
    same code as an unknown id (no oracle). The trusted attrs come from the row."""

    def hook(ref: AttachmentRef) -> Mapping[str, Any]:
        row = db.query_one(
            "SELECT ticket_id, comment_id, uploader_id, filename, mime, size, width, height,"
            " dm_message_id, report_id, report_comment_id, deleted_at"
            " FROM attachments WHERE id = ? AND purpose IS NULL",
            (ref.attachment_id,),
        )
        path = f"attachment[{ref.attachment_id}]"
        if row is None:
            raise RichTextError(path, "attachment_unknown")
        unowned = (
            row["ticket_id"] is None
            and row["comment_id"] is None
            and row["dm_message_id"] is None
            and row["report_id"] is None
            and row["report_comment_id"] is None
        )
        own_draft = unowned and row["uploader_id"] == principal_id
        if comment_id is not None:
            already = row["report_comment_id"] == comment_id
        else:
            already = (
                report_id is not None
                and row["report_id"] == report_id
                and row["report_comment_id"] is None
            )
        if row["deleted_at"] is not None:
            if removed is None or not already:
                raise RichTextError(path, "attachment_unknown")
            removed.ids.append(ref.attachment_id)
        if row["ticket_id"] is not None or row["dm_message_id"] is not None:
            raise RichTextError(path, "attachment_foreign")
        if not (own_draft or already):
            raise RichTextError(path, "attachment_foreign")
        if ref.kind == "image":
            if row["mime"] not in IMAGE_MIMES or row["width"] is None or row["height"] is None:
                raise RichTextError(path, "attachment_not_image")
            return {
                "src": f"/api/attachments/{ref.attachment_id}/raw",
                "width": row["width"],
                "height": row["height"],
            }
        return {"name": row["filename"], "size": row["size"], "mime": row["mime"]}

    return hook
