"""Removing a file that stands on a ticket or a report (CL-966): who may, where else it is shown,
and the removal itself.

`refusals` is the ONE answer to "may this caller remove this file now". The removal asks it inside
its own transaction, and the lists ask it for the button (`canRemove`): the page never guesses.
"""

import json
import logging
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.attachments import AttachmentUse, DeletedComment
from crewhub_loops.domain import role_asks
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso
from crewhub_loops.uploads import store

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Who:
    """The caller, as far as a removal asks."""

    id: str
    is_admin: bool


def who_of(principal: Principal) -> Who | None:
    """None: a key that only reads. It removes nothing, whoever it belongs to."""
    if principal.reader or principal.viewer or principal.builder_reader:
        return None
    return Who(principal.id, principal.is_admin)


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)


def refusals(reader: Reader, ids: Sequence[str], who: Who) -> dict[str, ApiError | None]:
    """For each file: why `who` may not remove it now, or None. Who may even see a chat's file or
    a draft is asked before this (`UploadService.get_visible`)."""
    out: dict[str, ApiError | None] = {
        i: ApiError("not_found", "Attachment not found") for i in ids
    }
    if not ids:
        return out
    for r in reader.query(
        "SELECT a.id, a.uploader_id, coalesce(tp.archived_at, rp.archived_at) AS archived"  # noqa: S608
        " FROM attachments a"
        " LEFT JOIN tickets t ON t.id = a.ticket_id LEFT JOIN projects tp ON tp.id = t.project_id"
        " LEFT JOIN reports r ON r.id = a.report_id LEFT JOIN projects rp ON rp.id = r.project_id"
        " LEFT JOIN report_comments c ON c.id = a.report_comment_id"
        f" WHERE a.id IN ({_marks(ids)}) AND a.deleted_at IS NULL AND a.purpose IS NULL"
        " AND r.deleted_at IS NULL AND c.deleted_at IS NULL",  # a deleted report hides its files
        tuple(ids),
    ):
        found: ApiError | None = None
        if r["uploader_id"] != who.id and not who.is_admin:
            found = ApiError("forbidden", "Only the uploader or an admin can delete this")
        elif r["archived"] is not None:
            found = ApiError("project_archived", "This project is archived")
        out[str(r["id"])] = found
    return out


@dataclass(frozen=True)
class _Text:
    comment_id: str | None  # None: the description of the ticket, or the report itself
    author_id: str | None
    body: str


def _texts(reader: Reader, *, ticket_id: str | None, report_id: str | None) -> list[_Text]:
    """What this ticket or report shows now and that names a file."""
    if ticket_id is not None:
        where, owner = "ticket_id", ticket_id
        own, comments = "SELECT body_json FROM tickets WHERE id = ?", "comments"
    else:
        where, owner = "report_id", str(report_id)
        own, comments = "SELECT body_json FROM reports WHERE id = ?", "report_comments"
    found = [_Text(None, None, str(r["body_json"] or "")) for r in reader.query(own, (owner,))]
    for r in reader.query(
        f"SELECT id, author_id, body_json FROM {comments} WHERE {where} = ?"  # noqa: S608
        " AND deleted_at IS NULL AND instr(body_json, 'at_') > 0 ORDER BY rowid",
        (owner,),
    ):
        found.append(_Text(str(r["id"]), str(r["author_id"]), str(r["body_json"])))
    return found


def _other_uses(reader: Reader, rows: Iterable[sqlite3.Row]) -> dict[str, list[_Text]]:
    """For each file: every text of its ticket or report that shows it, but not its own comment."""
    texts: dict[tuple[str | None, str | None], list[_Text]] = {}
    out: dict[str, list[_Text]] = {}
    for r in rows:
        place = (r["ticket_id"], r["report_id"])
        if place == (None, None):
            continue
        if place not in texts:
            texts[place] = _texts(reader, ticket_id=place[0], report_id=place[1])
        mine = r["comment_id"] or r["report_comment_id"]
        out[str(r["id"])] = [
            t
            for t in texts[place]
            if str(r["id"]) in t.body and (t.comment_id is None or t.comment_id != mine)
        ]
    return out


@dataclass(frozen=True)
class FileFacts:
    """What a list says about a file besides the file itself."""

    can_remove: bool = False
    deleted_comment: DeletedComment | None = None
    used_in: list[AttachmentUse] = field(default_factory=list)


def _deleted_comments(
    reader: Reader, rows: Iterable[sqlite3.Row], names: dict[str, str]
) -> dict[str, DeletedComment]:
    """By comment: who deleted it and when. Only a ticket keeps the files of a deleted comment."""
    ids = sorted({str(r["comment_id"]) for r in rows if r["comment_id"] is not None})
    if not ids:
        return {}
    gone = {
        str(r["id"]): (str(r["ticket_id"]), str(r["deleted_at"]))
        for r in reader.query(
            "SELECT id, ticket_id, deleted_at FROM comments"  # noqa: S608
            f" WHERE id IN ({_marks(ids)}) AND deleted_at IS NOT NULL",
            tuple(ids),
        )
    }
    out: dict[str, DeletedComment] = {}
    tickets = sorted({ticket for ticket, _ in gone.values()})
    if not tickets:
        return out
    for r in reader.query(
        "SELECT actor_id, old FROM ticket_history WHERE field = 'comment.deleted'"  # noqa: S608
        f" AND ticket_id IN ({_marks(tickets)})",
        tuple(tickets),
    ):
        comment_id = str(json.loads(r["old"])["commentId"])
        if comment_id in gone:
            by = _name(reader, str(r["actor_id"]), names)
            out[comment_id] = DeletedComment(by=by, at=gone[comment_id][1])
    return out


def _name(reader: Reader, principal_id: str, names: dict[str, str]) -> str:
    if principal_id not in names:
        row = reader.query_one("SELECT display_name FROM principals WHERE id = ?", (principal_id,))
        names[principal_id] = principal_id if row is None else str(row["display_name"])
    return names[principal_id]


def facts(reader: Reader, rows: Sequence[sqlite3.Row], who: Who | None) -> dict[str, FileFacts]:
    """For the files of one answer. `rows`: whole rows of `attachments`. Where else a file is shown
    is told only to who may remove it: a key that only reads can have comments hidden from it."""
    names: dict[str, str] = {}
    refused = {} if who is None else refusals(reader, [str(r["id"]) for r in rows], who)
    mine = [r for r in rows if who is not None and refused[str(r["id"])] is None]
    uses = _other_uses(reader, mine)
    gone = _deleted_comments(reader, rows, names)
    may = {str(r["id"]) for r in mine}
    return {
        str(r["id"]): FileFacts(
            can_remove=str(r["id"]) in may,
            deleted_comment=gone.get(str(r["comment_id"])),
            used_in=[
                AttachmentUse(kind="description")
                if u.comment_id is None
                else AttachmentUse(kind="comment", author=_name(reader, str(u.author_id), names))
                for u in uses.get(str(r["id"]), [])
            ],
        )
        for r in rows
    }


def files_of(
    reader: Reader, *, comment_id: str | None = None, report_comment_id: str | None = None
) -> list[sqlite3.Row]:
    """The files that came with this comment and are still there."""
    column = "comment_id" if comment_id is not None else "report_comment_id"
    return reader.query(
        f"SELECT * FROM attachments WHERE {column} = ? AND deleted_at IS NULL ORDER BY rowid",  # noqa: S608
        (comment_id or report_comment_id,),
    )


def _ask(tx: Tx, row: sqlite3.Row, who: Who) -> None:
    """The roles, in the project where the file hangs. A draft or a file of a chat has none."""
    home = tx.query_one(
        "SELECT COALESCE(t.project_id, r.project_id) AS project_id FROM attachments a"
        " LEFT JOIN tickets t ON t.id = a.ticket_id LEFT JOIN reports r ON r.id = a.report_id"
        " WHERE a.id = ?",
        (row["id"],),
    )
    if home is not None and home["project_id"] is not None:
        project = str(home["project_id"])
        role_asks.ask(tx, who.id, "attachment.delete", project, on=("attachment", str(row["id"])))
    elif row["ticket_id"] is None and row["report_id"] is None:
        role_asks.asks_nothing(tx, "loose file" if row["dm_message_id"] is None else "chat file")


def remove_in_tx(tx: Tx, rows: Sequence[sqlite3.Row], who: Who) -> list[str]:
    """Remove these files, or none: each is asked its own right first. A ticket's file leaves a
    line in the history. Returns what `drop` takes from the disk once this is committed."""
    refused = refusals(tx, [str(r["id"]) for r in rows], who)
    for refusal in refused.values():
        if refusal is not None:
            raise refusal
    for r in rows:
        _ask(tx, r, who)
    for r in rows:
        tx.execute("UPDATE attachments SET deleted_at = ? WHERE id = ?", (now_iso(), r["id"]))
        if r["ticket_id"] is not None:
            tx.add_history(
                str(r["ticket_id"]),
                who.id,
                "attachment.removed",
                {
                    "id": r["id"],
                    "filename": r["filename"],
                    "mime": r["mime"],
                    "size": r["size"],
                    "commentId": r["comment_id"],
                },
                None,
            )
    return [str(r["storage_key"]) for r in rows]


def remove_with_comment(tx: Tx, rows: Sequence[sqlite3.Row], who: Who) -> list[str]:
    """`remove_in_tx` for the files that go along with their comment: one that another text shows
    too stays."""
    uses = _other_uses(tx, rows)
    return remove_in_tx(tx, [r for r in rows if not uses.get(str(r["id"]))], who)


def remove_with_report_comment(tx: Tx, report_comment_id: str) -> list[str]:
    """Every file of a report's comment, by the right to delete that comment: from then on nobody
    can open one of them, also where another text shows it, and nobody could remove it."""
    rows = files_of(tx, report_comment_id=report_comment_id)
    for r in rows:
        tx.execute("UPDATE attachments SET deleted_at = ? WHERE id = ?", (now_iso(), r["id"]))
    return [str(r["storage_key"]) for r in rows]


def drop(root: Path, keys: Iterable[str]) -> None:
    """Take the bytes from the disk, after the commit. The files are gone for everybody by then: one
    that cannot be taken now is no fault for the caller, and the hourly clean-up takes it later."""
    for key in keys:
        try:
            store.remove(root, key)
        except OSError as exc:
            log.warning("a removed file is still on the disk (%s)", type(exc).__name__)
