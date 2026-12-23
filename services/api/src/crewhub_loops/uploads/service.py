"""The uploads service: intake result → sniff → decode → files + row; reads, deletes, rate."""

import logging
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path

import anyio

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import role_asks
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, utcnow
from crewhub_loops.uploads import limits, store
from crewhub_loops.uploads.decode_worker import DecodeRefusedError, DecodeWorker
from crewhub_loops.uploads.intake import Received, receive_upload
from crewhub_loops.uploads.janitor import Janitor
from crewhub_loops.uploads.sniff import IMAGE_MIMES, INTAKE_MIMES, clean_filename, sniff_file

log = logging.getLogger(__name__)

_INLINE_CHUNK = 1 << 16


@dataclass(frozen=True)
class AttachmentRow:
    id: str
    ticket_id: str | None
    uploader_id: str
    filename: str
    mime: str
    size: int
    width: int | None
    height: int | None
    storage_key: str
    dm_message_id: str | None = None  # CL-179: bound to a chat message
    dm_agent_id: str | None = None  # the agent of that message's thread
    report_id: str | None = None  # CL-498: bound to a report (its body, or one of its comments)
    intake: bool = False  # CL-856: a file of an Intake request, in its own folder

    @property
    def url(self) -> str:
        return f"/api/attachments/{self.id}/raw"


def _row(r: sqlite3.Row) -> AttachmentRow:
    return AttachmentRow(
        id=r["id"],
        ticket_id=r["ticket_id"],
        uploader_id=r["uploader_id"],
        filename=r["filename"],
        mime=r["mime"],
        size=r["size"],
        width=r["width"],
        height=r["height"],
        storage_key=r["storage_key"],
        dm_message_id=r["dm_message_id"],
        dm_agent_id=r["dm_agent_id"],
        report_id=r["report_id"],
    )


class RateLimiter:
    """Upload attempts per principal in a sliding window, charged atomically before intake.

    In memory under one lock (one worker process): every authenticated attempt counts, a
    refused or failed one included, so bad images and decoder timeouts use up the quota too.
    """

    def __init__(
        self, limit: int, window: float = 3600.0, clock: Callable[[], float] | None = None
    ):
        self.limit = limit
        self.window = window
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._attempts: dict[str, deque[float]] = {}

    def charge(self, principal_id: str) -> bool:
        now = self.clock()
        with self._lock:
            attempts = self._attempts.setdefault(principal_id, deque())
            while attempts and now - attempts[0] >= self.window:
                attempts.popleft()
            if len(attempts) >= self.limit:
                return False
            attempts.append(now)
            return True


class UploadService:
    def __init__(
        self, db: Database, root: Path, worker: DecodeWorker | None = None, janitor: bool = True
    ) -> None:
        self.db = db
        self.root = root
        self.worker = worker or DecodeWorker()
        self.rate = RateLimiter(limits.RATE_PER_HOUR)
        self.intake_rate = RateLimiter(limits.INTAKE_RATE_PER_HOUR)
        store.ensure_root(root)
        self.janitor = Janitor(db, root) if janitor else None
        if self.janitor is not None:
            self.janitor.start()

    def close(self, deadline: float | None = None) -> bool:
        """Stop both upload workers within one monotonic deadline, even if a sweep runs late."""
        options = {} if deadline is None else {"deadline": deadline}
        try:
            stopped = self.janitor is None or self.janitor.close(**options) is not False
        finally:
            # The decoder still needs its kill signal when the janitor used the whole budget.
            reaped = self.worker.close(**options) is not False
        return stopped and reaped

    # -- upload --------------------------------------------------------------------------------
    def count_attempt(self, principal: Principal, *, intake: bool = False) -> bool:
        """200 upload attempts per hour and principal; for Intake 30, counted apart."""
        return (self.intake_rate if intake else self.rate).charge(principal.id)

    def charge_attempt(self, principal: Principal, *, intake: bool = False) -> None:
        """`count_attempt` for a route, before the body is read."""
        if not self.count_attempt(principal, intake=intake):
            raise ApiError(
                "upload_rate", "Too many uploads this hour", headers={"Retry-After": "60"}
            )

    async def receive(self, stream: AsyncIterator[bytes], boundary: bytes) -> Received:
        return await receive_upload(stream, boundary, self.root)

    async def receive_intake(self, stream: AsyncIterator[bytes], boundary: bytes) -> Received:
        """CL-856: the same streaming intake, one file of at most 10 MB."""
        return await receive_upload(
            stream, boundary, self.root, max_file_bytes=limits.INTAKE_MAX_FILE_BYTES
        )

    async def receive_image(self, stream: AsyncIterator[bytes], boundary: bytes) -> Received:
        """CL-583/584: the same streaming intake, one file of at most 1 MB."""
        return await receive_upload(
            stream, boundary, self.root, max_file_bytes=limits.MAX_IMAGE_BYTES
        )

    def _root(self, row: AttachmentRow) -> Path:
        return store.intake_root(self.root) if row.intake else self.root

    async def store_intake(
        self,
        received: Received,
        add: Callable[[AttachmentRow], None],
        uploader: str,
        known: Callable[[], dict[str, int] | None],
    ) -> AttachmentRow:
        """CL-856: the same bytes on the same disk, for a file of an Intake request. `add` writes
        its row (`domain/intake_files.py`) or refuses; then no file is left. Only the first
        file ever (`known` is None) makes the folder and its mark: never a new one in the place of
        a disk that is not connected."""
        try:
            filename, mime, width, height = await self._inspect(received)
            if mime not in INTAKE_MIMES:
                raise ApiError("unsupported_media_type", "Send a picture, a PDF or a text file")
        except BaseException:
            store.discard(received.tmp)
            raise
        at_id, now = new_id(PREFIXES["attachment"]), utcnow()
        row = AttachmentRow(
            at_id,
            None,
            uploader,
            filename,
            mime,
            received.size,
            width,
            height,
            store.storage_key(at_id, now),
            intake=True,
        )

        def write() -> AttachmentRow:
            root = self._root(row)
            if (kept := known()) is None:
                store.ensure_root(root)
            elif not store.is_intake_root(root, kept):
                raise ApiError("unavailable", "The folder of the files is not there")
            if why := store.mark_intake(root):
                log.warning("Intake takes no file: its folder cannot be written (%s)", why)
                raise ApiError("unavailable", "The folder of the files cannot be written")
            final = store.commit(root, received.tmp, row.storage_key)
            try:
                add(row)
            except BaseException:
                store.discard(final)
                raise
            return row

        return await self.commit_file(received.tmp, write)

    async def store(self, principal: Principal, received: Received) -> AttachmentRow:
        """Sniff, decode (images), move into place and insert the row. Always consumes the temp
        file: on success it becomes the stored file, on any failure it is removed."""
        try:
            write = await self._prepare(principal, received)
        except BaseException:
            store.discard(received.tmp)
            raise
        return await self.commit_file(received.tmp, write, undo=self._forget)

    async def _prepare(
        self, principal: Principal, received: Received
    ) -> Callable[[], AttachmentRow]:
        filename, mime, width, height = await self._inspect(received)
        at_id = new_id(PREFIXES["attachment"])
        return lambda: self._finalize(principal, received, at_id, filename, mime, width, height)

    async def _inspect(self, received: Received) -> tuple[str, str, int | None, int | None]:
        """Its clean name, what it really is, and for a picture its size."""
        if received.size == 0:
            raise ApiError("validation_error", "The file is empty")
        filename = clean_filename(received.filename)
        mime = await anyio.to_thread.run_sync(sniff_file, received.tmp, filename)
        width = height = None
        if mime in IMAGE_MIMES:
            try:
                result = await anyio.to_thread.run_sync(self.worker.decode, received.tmp, mime)
            except DecodeRefusedError as exc:
                if exc.reason == "cannot_bound":  # the cause is in the log (once, by the worker)
                    raise ApiError(
                        "image_check_unavailable",
                        "Images cannot be checked on this system, so they cannot be uploaded here",
                    ) from None
                if exc.reason == "worker_unavailable":
                    log.error("uploads: the decode worker is unavailable")
                    raise ApiError("internal_error", "Image decoding is unavailable") from None
                raise ApiError(
                    "unsupported_media_type",
                    "The image was refused",
                    {"reason": exc.reason},
                ) from None
            width, height = result.width, result.height
        return filename, mime, width, height

    async def commit_file[T](
        self, tmp: Path, write: Callable[[], T], *, undo: Callable[[T], None] | None = None
    ) -> T:
        """One worker owns the rename and row. A disconnected request must not race it
        to unlink the temporary file, or let shutdown close the database before cleanup.
        For an attachment, undo a successful commit whose id the caller never received.
        """
        unit: Future[T] = Future()
        try:
            finish = self.db.workers.reserve()
        except BaseException:
            store.discard(tmp)
            raise

        def commit() -> None:
            if not unit.set_running_or_notify_cancel():
                return
            try:
                unit.set_result(write())
            except BaseException as exc:
                try:
                    store.discard(tmp)
                finally:
                    unit.set_exception(exc)

        def abandoned(job: Future[T]) -> None:
            try:
                if undo is not None and job.exception() is None:
                    # The callback can run on the event loop if the worker has already
                    # finished. Transfer the reservation before releasing our own.
                    context = copy_context()
                    try:
                        self.db.workers.start_daemon(
                            "upload-cleanup", lambda: context.run(undo, job.result())
                        )
                    except (RuntimeError, OSError):
                        # Do not retry SQLite on the event loop. The draft stays unbound
                        # and the existing janitor removes it after the usual expiry.
                        log.warning(
                            "Upload cleanup worker could not start, leaving draft to janitor"
                        )
            finally:
                finish()

        try:
            await anyio.to_thread.run_sync(commit)
        except BaseException:
            if unit.cancel():
                finish()
                store.discard(tmp)
            else:
                unit.add_done_callback(abandoned)
            raise
        finish()
        return unit.result()

    def _forget(self, row: AttachmentRow) -> None:
        """Undo a finished upload nobody will hear about."""
        with self.db.write() as conn:
            conn.execute("DELETE FROM attachments WHERE id = ?", (row.id,))
        store.remove(self.root, row.storage_key)

    def _finalize(
        self,
        principal: Principal,
        received: Received,
        at_id: str,
        filename: str,
        mime: str,
        width: int | None,
        height: int | None,
    ) -> AttachmentRow:
        now = utcnow()
        key = store.storage_key(at_id, now)
        final = store.commit(self.root, received.tmp, key)
        try:
            with self.db.write() as conn:
                conn.execute(
                    "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256,"
                    " width, height, storage_key, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        at_id,
                        principal.id,
                        filename,
                        mime,
                        received.size,
                        received.sha256,
                        width,
                        height,
                        key,
                        now_iso(),
                    ),
                )
        except BaseException:
            store.discard(final)
            raise
        return AttachmentRow(
            at_id, None, principal.id, filename, mime, received.size, width, height, key
        )

    # -- read / delete -------------------------------------------------------------------------
    def get(self, attachment_id: str, *, images: bool = False) -> AttachmentRow | None:
        """The live attachment, or None. A project's or an agent's PICTURE (`purpose`, CL-583/584)
        is not an attachment to the routes, the binders or `delete`; only `entity_images` asks."""
        r = self.db.query_one(
            "SELECT a.id, a.ticket_id, a.uploader_id, a.filename, a.mime, a.size, a.width,"
            " a.height, a.storage_key, a.dm_message_id, a.report_id, dt.agent_id AS dm_agent_id"
            " FROM attachments a LEFT JOIN dm_messages m ON m.id = a.dm_message_id"
            " LEFT JOIN dm_threads dt ON dt.id = m.thread_id"
            " WHERE a.id = ? AND a.deleted_at IS NULL AND (? = 1 OR a.purpose IS NULL)",
            (attachment_id, 1 if images else 0),
        )
        return None if r is None else _row(r)

    def get_visible(self, attachment_id: str, principal: Principal) -> AttachmentRow:
        """404 for a missing one AND for someone else's unbound draft. Every principal may read
        a ticket's attachment (PLAN §0 Q4: all users and agents see all projects). One bound to a
        chat message (CL-179) is readable only by that thread's participants: its agent and the
        human admins, like the message itself; anybody else gets the same 404."""
        row = self.get(attachment_id)
        if row is None:
            raise ApiError("not_found", "Attachment not found")
        if row.dm_message_id is not None:
            if not (principal.is_admin or principal.id == row.dm_agent_id):
                raise ApiError("not_found", "Attachment not found")
        elif row.report_id is not None:
            # CL-498: a report's file is read like a ticket's (every signed-in principal), until
            # its report or its comment is deleted: then it answers 404 like the report does
            gone = self.db.query_one(
                "SELECT 1 FROM attachments a JOIN reports r ON r.id = a.report_id"
                " LEFT JOIN report_comments c ON c.id = a.report_comment_id"
                " WHERE a.id = ? AND (r.deleted_at IS NOT NULL OR c.deleted_at IS NOT NULL)",
                (attachment_id,),
            )
            if gone is not None:
                raise ApiError("not_found", "Attachment not found")
        elif row.ticket_id is None and row.uploader_id != principal.id:
            raise ApiError("not_found", "Attachment not found")
        return row

    def delete(self, attachment_id: str, principal: Principal) -> None:
        row = self.get_visible(attachment_id, principal)
        if row.uploader_id != principal.id and not principal.is_admin:
            raise ApiError("forbidden", "Only the uploader or an admin can delete this")
        with write_tx(self.db) as tx:
            conn = tx.conn
            if row.ticket_id is not None:  # a bound attachment is ticket content
                archived = conn.execute(
                    "SELECT 1 FROM tickets t JOIN projects p ON p.id = t.project_id"
                    " WHERE t.id = ? AND p.archived_at IS NOT NULL",
                    (row.ticket_id,),
                ).fetchone()
                if archived is not None:  # checked in the write transaction, like every guard
                    raise ApiError("project_archived", "This project is archived")
            if row.report_id is not None:  # CL-498: a report's (or its comment's) file, same lock
                archived = conn.execute(
                    "SELECT 1 FROM reports r JOIN projects p ON p.id = r.project_id"
                    " WHERE r.id = ? AND p.archived_at IS NOT NULL",
                    (row.report_id,),
                ).fetchone()
                if archived is not None:
                    raise ApiError("project_archived", "This project is archived")
            home = tx.query_one(  # none: a draft of the caller, or a file of a chat
                "SELECT COALESCE(t.project_id, r.project_id) AS project_id, a.dm_message_id,"
                " COALESCE(a.ticket_id, a.report_id) AS hangs_on FROM attachments a"
                " LEFT JOIN tickets t ON t.id = a.ticket_id LEFT JOIN reports r"
                " ON r.id = a.report_id WHERE a.id = ? AND a.deleted_at IS NULL",
                (attachment_id,),
            )
            if home is not None and home["project_id"] is not None:
                role_asks.ask(
                    tx,
                    principal.id,
                    "attachment.delete",
                    str(home["project_id"]),
                    on=("attachment", attachment_id),
                )
            elif home is not None and home["hangs_on"] is None:
                role_asks.asks_nothing(
                    tx, "loose file" if home["dm_message_id"] is None else "chat file"
                )
            conn.execute(
                "UPDATE attachments SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                (now_iso(), attachment_id),
            )
        store.remove(self.root, row.storage_key)

    def ensure_readable(self, row: AttachmentRow) -> None:
        """404 before any header goes out when the file is gone from disk."""
        opened = store.open_read(self._root(row), row.storage_key)
        if opened is None:
            log.error("uploads: file of %s is missing on disk", row.id)
            raise ApiError("not_found", "Attachment not found")
        os.close(opened[0])

    async def read_chunks(self, row: AttachmentRow) -> AsyncIterator[bytes]:
        opened = store.open_read(self._root(row), row.storage_key)
        if opened is None:
            raise ApiError("not_found", "Attachment not found")
        fd, _ = opened
        try:
            while chunk := await anyio.to_thread.run_sync(os.read, fd, _INLINE_CHUNK):
                yield chunk
        finally:
            os.close(fd)


def setup(state: AppState) -> UploadService:
    """Create the uploads directory, sweep, start the janitor and register the service as
    `state.services["uploads"]`. Call in the lifespan after `setup_auth`; call `.close()` on
    the returned service (or `state.services["uploads"]`) before the database closes."""
    worker = DecodeWorker(watchdog=state.settings.decode_watchdog)
    service = UploadService(state.db, state.settings.uploads_dir, worker=worker)
    state.services["uploads"] = service
    return service
