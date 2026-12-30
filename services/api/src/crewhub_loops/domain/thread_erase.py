"""CL-969: an admin erases the text of a message in Threads, or the title of a thread, for good.

Who may is the rule of comments (`comment_erase.require`): an admin of crewhub, signed in on the
page. Nothing has to be deleted first, for Threads has no deleting. The text stands in `threads` and
`thread_messages` and nowhere else, so emptying that one row is all. What stays: who wrote it and
when, and who erased it and when. A text here never changes, so the only thing that can come in
between is that somebody erased it first."""

from __future__ import annotations

from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import comment_erase, erase_traces, role_asks, threads
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.api.bus import Bus
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.db.connection import Database

ACTION = "comment.erase_text"
ERASED = "Nothing was erased: this text was erased already. Look at it again first."


def _asked(tx: Tx, principal: Principal, thread_id: str) -> str:
    """The project, when this admin may erase there."""
    project_id = str(threads.get_thread(tx, principal, thread_id)["project_id"])
    require_active_project(tx, project_id)
    role_asks.ask(tx, principal.id, "comment.erase_text", project_id)
    return project_id


def _empty_message(tx: Tx, actor_id: str, thread_id: str, number: int) -> None:
    columns = ("spoken", "longer", "erased_at", "erased_by")
    row = one_row("thread_messages", UPDATE, thread_id, *columns, key=str(number))
    with authorize(tx, (ACTION,), row):
        tx.execute(
            "UPDATE thread_messages SET spoken = '', longer = '', erased_at = ?, erased_by = ?"
            " WHERE thread_id = ? AND number = ?",
            (now_iso(), actor_id, thread_id, number),
        )


def _empty_title(tx: Tx, actor_id: str, thread_id: str) -> None:
    columns = ("title", "title_erased_at", "title_erased_by")
    with authorize(tx, (ACTION,), one_row("threads", UPDATE, thread_id, *columns)):
        tx.execute(
            "UPDATE threads SET title = '', title_erased_at = ?, title_erased_by = ? WHERE id = ?",
            (now_iso(), actor_id, thread_id),
        )


def erase_message(
    db: Database, bus: Bus | None, thread_id: str, number: int, principal: Principal
) -> None:
    """The spoken and the longer text of one message together."""
    actor_id = comment_erase.require(principal)
    with write_tx(db, bus) as tx:
        project_id = _asked(tx, principal, thread_id)
        row = tx.query_one(
            "SELECT erased_at FROM thread_messages WHERE thread_id = ? AND number = ?",
            (thread_id, min(max(number, 0), 2**53)),  # what is longer fits in no column
        )
        if row is None:
            raise ApiError("not_found", "Message not found")
        if row["erased_at"] is not None:
            raise ApiError("conflict", ERASED)
        _empty_message(tx, actor_id, thread_id, number)
        threads.changed(tx, actor_id, project_id, thread_id)
        erase_traces.of(db).later()


def erase_title(db: Database, bus: Bus | None, thread_id: str, principal: Principal) -> None:
    actor_id = comment_erase.require(principal)
    with write_tx(db, bus) as tx:
        project_id = _asked(tx, principal, thread_id)
        if threads.get_thread(tx, principal, thread_id)["title_erased_at"] is not None:
            raise ApiError("conflict", ERASED)
        _empty_title(tx, actor_id, thread_id)
        threads.changed(tx, actor_id, project_id, thread_id)
        erase_traces.of(db).later()
