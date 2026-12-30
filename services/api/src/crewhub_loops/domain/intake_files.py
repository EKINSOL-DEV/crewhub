"""The files of Intake messages (CL-856). A file is uploaded loose, for one project and by one
person, and joins the message it is sent with: who is shown the message reads its file, and only
through the route of the request."""

from collections.abc import Sequence
from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.timeutil import now_iso
from crewhub_loops.uploads import limits
from crewhub_loops.uploads.service import AttachmentRow

# In place, with as many blank bytes: the row does not move, so no copy of it stays in the database
BLANK_NAME = (
    "UPDATE p_intake_file_names"
    " SET filename = replace(hex(zeroblob(length(CAST(filename AS BLOB)))), '00', ' ')"
    " WHERE project_id = ? AND file_id = ?"
)
SEND = ("intake.submit", "intake.reply", "intake.note")  # the rights to send a message


@dataclass(frozen=True)
class File:
    id: str
    filename: str
    mime: str
    size: int
    url: str


def add(tx: Tx, project: str, uploader: str, action: str, row: AttachmentRow) -> None:
    """A loose file. One person holds a limited number of bytes, the sent files included."""
    held = tx.query_one(
        "SELECT coalesce(sum(size), 0) AS n FROM p_intake_files WHERE uploader_id = ?", (uploader,)
    )
    if held is None or held["n"] + row.size > limits.INTAKE_BYTES_PER_PERSON:
        raise ApiError("upload_full", "You have sent as many files as one person can")
    entries = (
        Entry("p_intake_files", "insert", project, row.id, actions=SEND),
        Entry("p_intake_file_names", "insert", row.id, actions=SEND),
    )
    with authorize(tx, (action,), entries):
        tx.execute(
            "INSERT INTO p_intake_files (file_id, project_id, uploader_id, filename, mime, size,"
            " sha256, storage_key, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                row.id,
                project,
                uploader,
                "-",  # the name stands where it can be erased
                row.mime,
                row.size,
                "-",  # nothing asks for the checksum, so it is not kept
                row.storage_key,
                now_iso(),
            ),
        )
        tx.execute(
            "INSERT INTO p_intake_file_names (project_id, file_id, filename) VALUES (?, ?, ?)",
            (project, row.id, row.filename),
        )


def join(
    tx: Tx,
    project: str,
    request: str,
    revision: int,
    ids: Sequence[str],
    uploader: str,
    action: str,
) -> None:
    """The person's own loose files of this project join the message this transaction has just
    written. Any other id is refused with one code: unknown, sent already or somebody else's."""
    wanted = list(dict.fromkeys(ids))
    if len(wanted) > limits.INTAKE_FILES_PER_MESSAGE:
        raise ApiError(
            "validation_error",
            f"At most {limits.INTAKE_FILES_PER_MESSAGE} files on one message",
            {"field": "attachmentIds", "max": limits.INTAKE_FILES_PER_MESSAGE},
        )
    for file_id in wanted:
        with authorize(
            tx, (action,), (Entry("p_intake_files", "update", project, file_id, actions=SEND),)
        ):
            joined = tx.execute(
                "UPDATE p_intake_files SET request_id = ?, revision = ?, sent_at = ?"
                " WHERE project_id = ? AND file_id = ? AND uploader_id = ? AND request_id IS NULL",
                (request, revision, now_iso(), project, file_id, uploader),
            )
        if joined.rowcount != 1:
            raise ApiError("attachment_foreign", "Unknown attachment", {"id": file_id})


def drop_loose(tx: Tx, project: str, file_id: str) -> None:
    """The row of a file nobody sent, once its bytes were set aside (the clean-up)."""
    gone = Entry("p_intake_files", "delete", project, file_id)
    unnamed = Entry("p_intake_file_names", "update", file_id)
    with authorize(tx, (), (gone, unnamed), own_state=True):
        tx.execute(
            "DELETE FROM p_intake_files"
            " WHERE project_id = ? AND file_id = ? AND request_id IS NULL",
            (project, file_id),
        )
        tx.execute(BLANK_NAME, (project, file_id))


def known(reader: Reader) -> dict[str, int] | None:
    """Where the files are that stay, and how large each is. None: no file was ever stored, also
    none that has to go."""
    rows = reader.query("SELECT storage_key, size FROM p_intake_files")
    kept = {str(r["storage_key"]): int(r["size"]) for r in rows}
    gone = "SELECT 1 FROM p_intake_removals WHERE storage_key IS NOT NULL LIMIT 1"
    return kept if kept or reader.query(gone) else None


def of_message(reader: Reader, project: str, request: str, revision: int) -> tuple[File, ...]:
    return tuple(
        _file(r, project, request)
        for r in reader.query(
            "SELECT f.file_id, n.filename, f.mime, f.size FROM p_intake_files f"
            " JOIN p_intake_file_names n ON n.project_id = f.project_id AND n.file_id = f.file_id"
            " WHERE f.project_id = ? AND f.request_id = ? AND f.revision = ?"
            " ORDER BY f.created_at, f.file_id",
            (project, request, revision),
        )
    )


def of_comment(reader: Reader, project: str, request: str, comment: str) -> tuple[File, ...]:
    """The files of a comment on the accepted ticket, for a request that shows its ticket."""
    return tuple(
        _file(r, project, request)
        for r in reader.query(
            "SELECT id, filename, mime, size FROM attachments WHERE comment_id = ?"
            " AND deleted_at IS NULL AND purpose IS NULL ORDER BY rowid",
            (comment,),
        )
    )


def _file(row: object, project: str, request: str) -> File:
    file_id, filename, mime, size = tuple(row)  # type: ignore[arg-type, var-annotated]
    url = f"/api/intake/{project}/requests/{request}/files/{file_id}"
    return File(file_id, filename, mime, size, url)


def stored(reader: Reader, project: str, file_id: str) -> AttachmentRow | None:
    """Where the bytes of a sent file are. The caller has decided already that it may be read."""
    r = reader.query_one(
        "SELECT f.uploader_id, n.filename, f.mime, f.size, f.storage_key FROM p_intake_files f"
        " JOIN p_intake_file_names n ON n.project_id = f.project_id AND n.file_id = f.file_id"
        " WHERE f.project_id = ? AND f.file_id = ? AND f.request_id IS NOT NULL",
        (project, file_id),
    )
    if r is None:
        return None
    return AttachmentRow(
        file_id,
        None,
        r["uploader_id"],
        r["filename"],
        r["mime"],
        r["size"],
        None,
        None,
        r["storage_key"],
        intake=True,
    )
