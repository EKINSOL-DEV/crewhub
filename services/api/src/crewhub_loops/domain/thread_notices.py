"""CL-969: the lead hears that a message waits in Threads: one line of `system` in its chat,
delivered as every other. It names the command and no word of the message, nor of the title."""

from __future__ import annotations

import logging
import sqlite3

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.deliveries import THREADS_OVER
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import new_id

log = logging.getLogger(__name__)

WAKE = "tw_"  # the client id of the line: this, the project, and what makes it unique

# A message that this lead has not read, of somebody who may wake it NOW. Of an outside agent that
# is one that is on, still in the project, and has this lead on its list.
_WAITS = (
    "SELECT 1 FROM threads t JOIN thread_messages m ON m.thread_id = t.id"
    " JOIN projects p ON p.id = t.project_id"
    " WHERE t.project_id = :project AND p.lead_id = :lead AND p.archived_at IS NULL"
    " AND m.author_id != :lead AND m.number > COALESCE((SELECT r.read_to FROM thread_reads r"
    " WHERE r.thread_id = t.id AND r.reader_id = :lead), 0)"
    " AND NOT EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = m.author_id AND a.external = 1"
    " AND (a.disabled = 1"
    " OR NOT EXISTS (SELECT 1 FROM external_agent_wakes w WHERE w.agent_id = a.principal_id"
    " AND w.lead_id = :lead)"
    " OR NOT EXISTS (SELECT 1 FROM agent_projects ap WHERE ap.agent_id = a.principal_id"
    " AND ap.project_id = t.project_id))) LIMIT 1"
)


def _line(slug: str) -> str:
    return (
        f"A message waits in Threads of {slug}. Read it with: crewhub thread list --project {slug}"
        " --unread"
    )


def wake_lead(tx: Tx, project: sqlite3.Row) -> None:
    """No second line while one still has to be typed: the command reads all that waits. Once its
    typing has begun the lead may have read already, so a message from then on gets its own. It
    never stops the message: that is saved, and its sender sees that nobody was told yet."""
    from crewhub_loops.domain import dm  # noqa: PLC0415 - as in `intake_notices.wake_lead`

    text, lead = _line(str(project["slug"])), str(project["lead_id"])
    try:
        with tx.savepoint():
            if not tx.dispatch_open():
                return
            coming = tx.query_one(
                "SELECT 1 FROM deliveries d JOIN dm_messages m ON m.id = d.dm_message_id"
                " WHERE d.recipient_id = ? AND d.state IN ('pending', 'claimed')"
                " AND d.attempt_started_at IS NULL"
                " AND m.author_id = 'system' AND m.body_text = ?",
                (lead, text),
            )
            if coming is None:
                chat = dm.ensure_thread(tx, lead)
                dm.notice(tx, str(chat["id"]), text, new_id(f"{WAKE}{project['id']}_"))
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("threads: the lead could not be told that a message waits; it is saved")


def wake_over(tx: Tx, client_id: str, recipient: str) -> str | None:
    """Before that line goes out: is Threads still on there, is this still the lead, and is there
    still something to read for it? If not, or when that cannot be read, the code that ends it."""
    from crewhub_loops.domain import threads  # noqa: PLC0415 - it imports this module

    project = client_id.removeprefix(WAKE).rpartition("_")[0]
    try:
        with tx.savepoint():
            waits = threads.is_on(tx, project) and tx.query_one(
                _WAITS, {"project": project, "lead": recipient}
            )
            return None if waits else THREADS_OVER
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("threads: whether a line to the lead still holds cannot be read; it ends")
        return THREADS_OVER


def last_told(reader: Reader, project_id: str, lead_id: str) -> str | None:
    """When the newest line of this project that reached this lead was typed, or None. The lead was
    told of every message from before that moment."""
    row = reader.query_one(
        "SELECT max(d.attempt_started_at) AS at FROM dm_threads c JOIN dm_messages m"
        " ON m.thread_id = c.id JOIN deliveries d ON d.dm_message_id = m.id"
        " WHERE c.agent_id = ? AND m.author_id = 'system' AND m.client_id > ? AND m.client_id < ?"
        " AND d.recipient_id = c.agent_id AND d.state = 'forwarded'",
        (lead_id, f"{WAKE}{project_id}_", f"{WAKE}{project_id}`"),  # "`" comes right after "_"
    )
    return None if row is None or row["at"] is None else str(row["at"])
