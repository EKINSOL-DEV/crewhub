"""Erasing the words of a request and removing its files (CL-856).

What stays is one line in `p_intake_removals`: who, when, and up to which message. No event is
added, so the version, the classes and every decision stay the same. A text and the name of a file
are overwritten in place with as many blank bytes, in the same write as the line. The bytes of a
file go after it (`uploads/intake_janitor.finish`), and the copies in the write-ahead file when that
is emptied (`domain/erase_traces.py`)."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import write_journal
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.intake_files import BLANK_NAME
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.domain.intake_service import Intake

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
class Removals:
    """`traces`: a copy can still stand in the files of the server, so nobody says it is gone."""

    erased: Removal | None
    files: tuple[Removal, ...]
    traces: bool = False
    failed: Literal["files", "words"] | None = None  # what somebody has to do something about


@dataclass(frozen=True)
class EraseAt:
    project_id: str
    request_id: str
    revision: int
    files: int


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
        texts[-1] if texts else None, tuple(removal for what, removal in said if what == "file")
    )


def here(service: "Intake", request_id: str, revision: int) -> EraseAt | None:
    """What the page needs for the button; None for whoever may not."""
    try:
        service.require(ACTION)
    except (ApiError, store.UnavailableError):
        return None
    files = len(_sent(service.tx, service.project_id, request_id))
    return EraseAt(service.project_id, request_id, revision, files)


def erase_request(service: "Intake", request_id: str, revision: int, *, files: bool) -> None:
    """Every text of the request up to the message that was read, and its files when asked."""
    tx, project, actor = service.tx, service.project_id, service.actor.id
    _read(service, request_id, revision)
    sent = _sent(tx, project, request_id) if files else []
    worded = store.erased_through(tx, project, request_id) < revision
    if not worded and not sent:
        raise store.ConflictError("Erased already")
    with tx.savepoint():
        if worded:
            erase(tx, project, request_id, revision, actor)
        for file_id in sent:
            remove_file(tx, project, request_id, file_id, actor)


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
    """Bound to the version the person read: with a new message they look again first."""
    service.require(ACTION)
    _recorded(service.tx)
    events = service.kept(request_id)
    if type(revision) is not int or events[-1].revision != revision:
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
