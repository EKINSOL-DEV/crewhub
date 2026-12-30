"""Erasing the words of a request and removing its files (CL-856).

What stays is one line in `p_intake_removals`: who, when, and up to which message. No event is
added, so the version, the classes and every decision stay the same. A text and the name of a file
are overwritten in place with as many blank bytes, in the same write as the line. The bytes of a
file go after it (`uploads/intake_janitor.finish`), and the copies in the write-ahead file when that
is emptied (`domain/erase_traces.py`)."""

import json
import logging
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import intake_notices, write_journal
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.intake_files import BLANK_NAME
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.domain.intake_service import Intake

log = logging.getLogger(__name__)
ACTION = "intake.erase"
_LINE = (
    "INSERT INTO p_intake_removals (project_id, removal_id, request_id, what, through, file_id,"
    " storage_key, actor_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


@dataclass(frozen=True)
class Removal:
    by: str | None  # None: "a person", for a reader who may not know who
    at: str


@dataclass(frozen=True)
class Stayed:
    """What no erase can take away, because its place in the history is damaged: the rules of the
    tables ask for that place. The kind only. `name`: the name of a file whose own line is gone, so
    nobody knows with which request it was; only for whoever may erase."""

    text: bool = False
    files: int = 0
    name: bool = False


@dataclass(frozen=True)
class Removals:
    """`traces`: a copy can still stand in the files of the server, so nobody says it is gone."""

    erased: Removal | None
    files: tuple[Removal, ...]
    traces: bool = False
    failed: Literal["files", "words"] | None = None  # what somebody has to do something about
    stays: Stayed = Stayed()


@dataclass(frozen=True)
class EraseAt:
    project_id: str
    request_id: str
    revision: int
    files: int
    became: tuple[str, ...] = ()  # the requests that have the text of a reply of this one too
    came_from: str | None = None  # the request that has the text of this one too, as a reply


@dataclass(frozen=True)
class Damaged:
    """What can still be said of a request that cannot be read, for whoever may erase it."""

    key: str
    request_id: str
    gone: Removals
    erase: EraseAt | None  # None: nothing is left to erase
    ticket: bool  # it became a ticket, which has a copy of its own


def of_request(
    reader: Reader, project: str, request: str, *, known: Collection[str] | None = None
) -> Removals:
    """`known`: the only ones the reader is told the name of. None: everybody."""
    rows = reader.query(
        "SELECT r.what, r.created_at, r.actor_id, p.display_name AS name FROM p_intake_removals r"
        " LEFT JOIN principals p ON p.id = r.actor_id"
        " WHERE r.project_id = ? AND r.request_id = ? ORDER BY r.created_at, r.removal_id",
        (project, request),
    )
    said = [
        (
            r["what"],
            Removal(
                str(r["name"] or "") if known is None or r["actor_id"] in known else None,
                r["created_at"],
            ),
        )
        for r in rows
    ]
    texts = [removal for what, removal in said if what == "text"]
    return Removals(
        texts[-1] if texts else None,
        tuple(removal for what, removal in said if what == "file"),
        stays=stayed(reader, project, request) if said else Stayed(),
    )


# What was chosen for a reply of the requester, without words of its own
WORDLESS = ("ticket", "new_request")


def _became(reader: Reader, project: str, request: str) -> tuple[str, ...]:
    """The keys of the requests that replies of this one became, while they still have that text."""
    rows = reader.query(
        "SELECT DISTINCT p.key || '-' || r.number AS key, r.number FROM p_intake_history h"
        " JOIN p_intake_requests r ON r.project_id = h.project_id AND r.request_id ="
        " CASE WHEN json_valid(h.payload) THEN json_extract(h.payload, '$.request_id') END"
        " JOIN projects p ON p.id = h.project_id"
        " WHERE h.project_id = ? AND h.stream_id = ? AND h.kind = 'ask'"
        " AND NOT EXISTS (SELECT 1 FROM p_intake_removals gone WHERE gone.what = 'text'"
        " AND gone.project_id = r.project_id AND gone.request_id = r.request_id)"
        " ORDER BY r.number",
        (project, request),
    )
    return tuple(str(r["key"]) for r in rows)


def _came_from(reader: Reader, project: str, request: str) -> str | None:
    """The other way round: the key of the request whose reply this one is, while it still has the
    text of that reply."""
    row = reader.query_one(
        "SELECT p.key || '-' || r.number AS key FROM"
        " (SELECT project_id, json_extract(payload, '$.from.request_id') AS request_id,"
        "  json_extract(payload, '$.from.revision') AS revision FROM p_intake_history"
        "  WHERE project_id = ? AND stream_id = ? AND kind = 'submit' AND json_valid(payload)) made"
        " JOIN p_intake_requests r USING (project_id, request_id)"
        " JOIN projects p ON p.id = r.project_id"
        " WHERE NOT EXISTS (SELECT 1 FROM p_intake_removals gone WHERE gone.what = 'text'"
        " AND gone.project_id = r.project_id AND gone.request_id = r.request_id"
        " AND gone.through >= made.revision)",
        (project, request),
    )
    return None if row is None else str(row["key"])


def _wordless(reader: Reader, project: str, request: str) -> bool:
    """A message that always has words and has no line with them: that line can have come to name
    another request, so nobody is sure that the words are gone."""
    texts = reader.query(
        "SELECT revision, field FROM p_intake_texts WHERE project_id = ? AND request_id = ?",
        (project, request),
    )
    there = {(t["revision"], t["field"]) for t in texts}
    for row in reader.query(
        "SELECT revision, kind, payload FROM p_intake_history WHERE project_id = ?"
        " AND stream_id = ? AND typeof(revision) = 'integer'",
        (project, request),
    ):
        fields = store.TEXTS.get(row["kind"], {}).values()
        if all((row["revision"], field) in there for field in fields):
            continue
        try:
            payload = json.loads(row["payload"])
        except ValueError:
            return True
        if not isinstance(payload, dict) or not (
            payload.get("audience") in WORDLESS
            or (row["kind"] == "sensitive_review" and not payload.get("refused"))
        ):
            return True
    return False


def stayed(reader: Reader, project: str, request: str) -> Stayed:
    """Whatever still has words up to the message that was erased, or after the last one there is.
    When that cannot be read nobody is sure, and then something stayed."""
    try:
        row = reader.query_one(
            "SELECT (SELECT count(*) FROM p_intake_texts t WHERE t.project_id = ?1"
            " AND t.request_id = ?2 AND trim(t.text, ' ') != ''"
            " AND (t.revision > ?3 OR t.revision <= ?4)) AS texts,"
            " (SELECT count(*) FROM p_intake_files f WHERE f.project_id = ?1 AND f.request_id = ?2"
            " AND NOT EXISTS (SELECT 1 FROM p_intake_history h WHERE h.project_id = f.project_id"
            " AND h.stream_id = f.request_id AND h.revision = f.revision)) AS files",
            (
                project,
                request,
                store.last_revision(reader, project, request),
                store.erased_through(reader, project, request),
            ),
        )
        lost = _wordless(reader, project, request)
    except sqlite3.Error as exc:
        log.error("intake: what stayed of a request cannot be read (%s)", type(exc).__name__)
        row = None
    return Stayed(bool(row["texts"]) or lost, row["files"]) if row else Stayed(text=True)


def with_lost_name(reader: Reader, project: str, request: str, stays: Stayed) -> Stayed:
    """Only for whoever may erase here: it is about the project, not about this request. A name
    without the line of its file, or a sent file that stands with another request and not with a
    message of its sender from that moment: that line can have come from this request."""
    lost = reader.query_one(
        "SELECT 1 FROM p_intake_file_names n WHERE n.project_id = ?1"
        " AND trim(n.filename, ' ') != ''"
        " AND NOT EXISTS (SELECT 1 FROM p_intake_files f WHERE f.project_id = n.project_id"
        " AND f.file_id = n.file_id)"
        " UNION ALL SELECT 1 FROM p_intake_files f WHERE f.project_id = ?1"
        " AND f.request_id IS NOT NULL AND f.request_id IS NOT ?2"
        " AND NOT EXISTS (SELECT 1 FROM p_intake_history h WHERE h.project_id = f.project_id"
        " AND h.stream_id = f.request_id AND h.revision = f.revision AND h.actor_id = f.uploader_id"
        # both are written in one save: a minute is far more than that takes
        " AND abs(julianday(f.sent_at) - julianday(h.created_at)) * 1440 < 1) LIMIT 1",
        (project, request),
    )
    return replace(stays, name=lost is not None)


def for_eraser(reader: Reader, project: str, request: str, gone: Removals) -> Removals:
    if gone.erased is None and not gone.files:
        return gone
    return replace(gone, stays=with_lost_name(reader, project, request, gone.stays))


def here(service: "Intake", request_id: str, revision: int) -> EraseAt | None:
    """What the page needs for the button; None for whoever may not."""
    try:
        service.require(ACTION)
    except (ApiError, store.UnavailableError):
        return None
    files = len(_sent(service.tx, service.project_id, request_id))
    tx, project = service.tx, service.project_id
    became, came_from = _became(tx, project, request_id), _came_from(tx, project, request_id)
    return EraseAt(project, request_id, revision, files, became, came_from)


def damaged(service: "Intake", request_id: str, key: str) -> Damaged | None:
    """The button for a request that cannot be read, and what was erased of it. None for whoever
    may not. Read from the lines about it only, never from the history."""
    tx, project = service.tx, service.project_id
    last = store.last_revision(tx, project, request_id)
    at = here(service, request_id, last)
    if at is None or not last:
        return None
    ticket = tx.query_one(
        "SELECT 1 FROM tickets t JOIN p_intake_requests r ON r.project_id = t.project_id"
        " AND r.number = t.number WHERE r.project_id = ? AND r.request_id = ?",
        (project, request_id),
    )
    left = at.files or store.erased_through(tx, project, request_id) < last
    gone = for_eraser(tx, project, request_id, of_request(tx, project, request_id))
    return Damaged(key, request_id, gone, at if left else None, bool(ticket))


def erase_request(service: "Intake", request_id: str, revision: int, *, files: bool) -> Stayed:
    """Every text of the request up to the message that was read, and its files when asked. Returns
    what could not go."""
    tx, project, actor = service.tx, service.project_id, service.actor.id
    _read(service, request_id, revision)
    sent = _sent(tx, project, request_id) if files else []
    worded = store.erased_through(tx, project, request_id) < revision
    if not worded and not sent:
        raise store.ConflictError("Erased already")
    proposal = service.open_proposal(request_id) if worded else None
    with tx.savepoint():
        if worded:
            erase(tx, project, request_id, revision, actor)
        if proposal:
            intake_notices.proposal_erased(tx, project, request_id, actor, *proposal)
        for file_id in sent:
            try:
                with tx.savepoint():
                    remove_file(tx, project, request_id, file_id, actor)
            except sqlite3.IntegrityError:
                if not worded:
                    raise
                log.error("intake: a file of an erased request is damaged, it stays")
    stays = with_lost_name(tx, project, request_id, stayed(tx, project, request_id))
    if stays != Stayed():
        log.error("intake: something of an erased request stayed, its place is damaged: %s", stays)
    return stays


def remove_from(service: "Intake", request_id: str, file_id: str, revision: int) -> None:
    """One file of the request, whichever message it came with."""
    _read(service, request_id, revision)
    with service.tx.savepoint():
        remove_file(service.tx, service.project_id, request_id, file_id, service.actor.id)


def erase(tx: Tx, project: str, request: str, through: int, actor: str) -> None:
    line = uuid4().hex
    entry = Entry("p_intake_removals", "insert", project, line, actions=(ACTION,))
    with authorize(tx, (ACTION,), (entry,)):
        tx.execute(_LINE, (project, line, request, "text", through, None, None, actor, now_iso()))
    blank(tx, project, request, through)
    _recorded(tx)


def _recorded(tx: Tx) -> None:
    """Asked before and after: a record that stops halfway takes the whole erase back."""
    if not (tx.write_journal_on and write_journal.enabled()):
        raise ApiError("unavailable", "Erasing waits: changes cannot be recorded now")


def _read(service: "Intake", request_id: str, revision: int) -> None:
    """Bound to the version the person read: with a new message they look again first. It does not
    read the history: a damaged request can be erased too."""
    service.require(ACTION)
    _recorded(service.tx)
    last = store.last_revision(service.tx, service.project_id, request_id)
    if not last:
        raise ApiError("not_found", "Request not found")
    if type(revision) is not int or last != revision:
        raise store.ConflictError("Stale Intake request")


def _sent(tx: Reader, project: str, request: str) -> list[str]:
    rows = tx.query(
        "SELECT file_id FROM p_intake_files WHERE project_id = ? AND request_id = ?",
        (project, request),
    )
    return [str(r["file_id"]) for r in rows]


def remove_file(tx: Tx, project: str, request: str, file_id: str, actor: str) -> None:
    row = tx.query_one(
        "SELECT revision, storage_key FROM p_intake_files"
        " WHERE project_id = ? AND request_id = ? AND file_id = ?",
        (project, request, file_id),
    )
    if row is None:
        raise ApiError("not_found", "File not found")
    line, at, key = uuid4().hex, row["revision"], row["storage_key"]
    entries = (
        Entry("p_intake_removals", "insert", project, line, actions=(ACTION,)),
        Entry("p_intake_files", "delete", project, file_id, actions=(ACTION,)),
        Entry("p_intake_file_names", "update", file_id, actions=(ACTION,)),
    )
    with authorize(tx, (ACTION,), entries):
        tx.execute(_LINE, (project, line, request, "file", at, file_id, key, actor, now_iso()))
        tx.execute(
            "DELETE FROM p_intake_files WHERE project_id = ? AND file_id = ?", (project, file_id)
        )
        tx.execute(BLANK_NAME, (project, file_id))
    _recorded(tx)


def blank(tx: Tx, project: str, request: str, through: int) -> None:
    """In place: as many blank bytes, so the row does not move and leaves no copy."""
    entry = Entry("p_intake_texts", "update", request)
    with authorize(tx, (), (entry,), own_state=True):
        tx.execute(
            "UPDATE p_intake_texts"
            " SET text = replace(hex(zeroblob(length(CAST(text AS BLOB)))), '00', ' ')"
            " WHERE project_id = ? AND request_id = ? AND revision <= ?",
            (project, request, through),
        )


def unfinished(reader: Reader) -> list[tuple[str, str, int]]:
    """A line whose words are still there. The one write makes both, so there should be none."""
    return [
        (r["project_id"], r["request_id"], r["through"])
        for r in reader.query(
            "SELECT DISTINCT r.project_id, r.request_id, r.through FROM p_intake_removals r"
            " JOIN p_intake_texts t ON t.project_id = r.project_id"
            " AND t.request_id = r.request_id AND t.revision <= r.through"
            " WHERE r.what = 'text' AND trim(t.text, ' ') != ''"
        )
    ]
