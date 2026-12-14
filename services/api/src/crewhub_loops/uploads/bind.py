"""Binding drafts to a ticket or comment (PLAN §2a "Binding").

Called by the ticket and comment services INSIDE their write transaction:

    uploads.bind(tx, ticket_id, comment_id, attachment_ids, principal)

Each id must exist, not be deleted, and be the caller's unbound draft or already on this ticket;
otherwise 400 `attachment_foreign` (one code for "unknown" and "someone else's": no oracle).
Drafts get `ticket_id`, `comment_id`, `bound_at` and an `attachment.added` history row. The
janitor deletes under the same `BEGIN IMMEDIATE` lock, so a row is bound or deleted, never both.
"""

from collections.abc import Iterable

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso


def bind(
    tx: Tx,
    ticket_id: str,
    comment_id: str | None,
    ids: Iterable[str],
    principal: Principal,
) -> list[str]:
    """Returns the ids that were newly bound (already-bound ones on this ticket are left alone)."""
    owner = tx.query_one("SELECT project_id FROM tickets WHERE id = ?", (ticket_id,))
    if owner is not None:
        require_active_project(tx, str(owner["project_id"]))
    bound: list[str] = []
    for attachment_id in dict.fromkeys(ids):  # unique, order kept
        row = tx.query_one(
            "SELECT ticket_id, uploader_id, filename, mime, size, dm_message_id, report_id,"
            " report_comment_id FROM attachments"
            " WHERE id = ? AND deleted_at IS NULL AND purpose IS NULL",
            (attachment_id,),
        )
        if (
            row is None
            or row["dm_message_id"] is not None
            or row["report_id"] is not None
            or row["report_comment_id"] is not None
        ):  # a chat message's or a report's file: never a ticket's
            raise ApiError("attachment_foreign", "Unknown attachment", {"id": attachment_id})
        if row["ticket_id"] == ticket_id:
            continue
        if row["ticket_id"] is not None or row["uploader_id"] != principal.id:
            raise ApiError(
                "attachment_foreign", "Attachment belongs to someone else", {"id": attachment_id}
            )
        tx.execute(
            "UPDATE attachments SET ticket_id = ?, comment_id = ?, bound_at = ? WHERE id = ?",
            (ticket_id, comment_id, now_iso(), attachment_id),
        )
        tx.add_history(
            ticket_id,
            principal.id,
            "attachment.added",
            None,
            {
                "id": attachment_id,
                "filename": row["filename"],
                "mime": row["mime"],
                "size": row["size"],
                "commentId": comment_id,
            },
        )
        bound.append(attachment_id)
    return bound


def bind_dm(tx: Tx, message_id: str, ids: Iterable[str], uploader_id: str) -> list[str]:
    """Bind the caller's unbound drafts to a chat message, inside the send/reply transaction
    (CL-179). Each id must exist, not be deleted, and be the caller's own draft (no ticket, no
    message yet); otherwise 400 `attachment_foreign` (one code for "unknown" and "someone
    else's"). Returns the ids bound."""
    bound: list[str] = []
    for attachment_id in dict.fromkeys(ids):
        row = tx.query_one(
            "SELECT ticket_id, uploader_id, dm_message_id, report_id, report_comment_id"
            " FROM attachments WHERE id = ? AND deleted_at IS NULL AND purpose IS NULL",
            (attachment_id,),
        )
        if (
            row is None
            or row["ticket_id"] is not None
            or row["dm_message_id"] is not None
            or row["report_id"] is not None
            or row["report_comment_id"] is not None
            or row["uploader_id"] != uploader_id
        ):
            raise ApiError("attachment_foreign", "Unknown attachment", {"id": attachment_id})
        tx.execute(
            "UPDATE attachments SET dm_message_id = ?, bound_at = ? WHERE id = ?",
            (message_id, now_iso(), attachment_id),
        )
        bound.append(attachment_id)
    return bound


def bind_report(
    tx: Tx,
    report_id: str,
    comment_id: str | None,
    ids: Iterable[str],
    uploader_id: str,
    *,
    cap: int,
) -> list[str]:
    """Bind the caller's unbound drafts to a report (its body, `comment_id` None) or to one of its
    comments, inside the write transaction (CL-498). Each id must exist, not be deleted, and be the
    caller's own draft (owned by no ticket, comment, message or report yet), or already be on this
    report (body) or this comment; otherwise 400 `attachment_foreign` (one code for "unknown" and
    "someone else's"). A comment's file carries the report id too, so it is read with the report.
    `cap` holds over the object's whole life: the files already on it plus the new ones (body
    references and `attachmentIds` together, every create and every edit); more is a 400.
    Returns the ids newly bound."""
    bound: list[str] = []
    for attachment_id in dict.fromkeys(ids):
        row = tx.query_one(
            "SELECT ticket_id, comment_id, uploader_id, dm_message_id, report_id, report_comment_id"
            " FROM attachments WHERE id = ? AND deleted_at IS NULL AND purpose IS NULL",
            (attachment_id,),
        )
        if row is None or row["ticket_id"] is not None or row["dm_message_id"] is not None:
            raise ApiError("attachment_foreign", "Unknown attachment", {"id": attachment_id})
        if (
            comment_id is None
            and row["report_id"] == report_id
            and row["report_comment_id"] is None
        ):
            continue
        if comment_id is not None and row["report_comment_id"] == comment_id:
            continue
        if (
            row["comment_id"] is not None
            or row["report_id"] is not None
            or row["report_comment_id"] is not None
            or row["uploader_id"] != uploader_id
        ):
            raise ApiError("attachment_foreign", "Unknown attachment", {"id": attachment_id})
        bound.append(attachment_id)
    if comment_id is None:
        held = tx.query_one(
            "SELECT count(*) AS n FROM attachments WHERE report_id = ?"
            " AND report_comment_id IS NULL AND deleted_at IS NULL",
            (report_id,),
        )
    else:
        held = tx.query_one(
            "SELECT count(*) AS n FROM attachments WHERE report_comment_id = ?"
            " AND deleted_at IS NULL",
            (comment_id,),
        )
    if (int(held["n"]) if held is not None else 0) + len(bound) > cap:
        raise ApiError(
            "validation_error",
            f"At most {cap} files on one {'report' if comment_id is None else 'comment'}",
            {"field": "attachmentIds", "max": cap},
        )
    for attachment_id in bound:
        tx.execute(
            "UPDATE attachments SET report_id = ?, report_comment_id = ?, bound_at = ?"
            " WHERE id = ?",
            (report_id, comment_id, now_iso(), attachment_id),
        )
    return bound
