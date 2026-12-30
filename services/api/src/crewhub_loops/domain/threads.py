"""CL-969: Threads. Per project a list of conversations: a title, and messages of people, the lead
and an outside agent, short enough to be read aloud.

A message is INFORMATION OR A QUESTION, never an order and never a yes: it lives in tables of its
own, and nothing that confirms, approves or answers a card reads them. Its author is who the key or
the login says, never what the text says. The text stands in `threads` and `thread_messages` and
nowhere else (no event, no notice, no audit, no log), so that an admin can erase it.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import external_limits, plugins, role_asks, thread_notices
from crewhub_loops.domain.common import Reader, decode_cursor, encode_cursor, strip_control
from crewhub_loops.domain.project_access import is_restricted
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.reports import refuse_key_like
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import INSERT, UPDATE, authorize, one_row
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.richtext.profiles import TICKET
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.api.bus import Bus
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.db.connection import Database

ID = "threads"  # the built-in plugin that holds the page and the switch of each project
ACTION = "comment.create"  # who may comment in a project may write in its threads
TITLE_MAX, SPOKEN_MAX = 100, 300
LONGER_MAX, LONGER_MAX_BYTES = TICKET.max_text, TICKET.max_bytes  # as a comment
LIST_MAX = MESSAGES_MAX = 100
CLOSED = "Not saved. This thread is closed. A person or the lead of this project can open it again."
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class Said:
    """What somebody writes, checked and cleaned (`said`)."""

    spoken: str
    longer: str
    client_id: str


# -- the texts ------------------------------------------------------------------------------------


def _refused(sentence: str, field: str) -> ApiError:
    return ApiError("validation_error", f"Not saved. {sentence}", {"field": field})


def _one_line(text: str) -> str:
    return " ".join(strip_control(text).split())


def _lines(text: str) -> str:
    """The longer text keeps its lines and tabs; every other control and format character goes."""
    kept = "\n".join(text.splitlines())
    return "".join(c for c in kept if c in "\n\t" or unicodedata.category(c)[0] != "C").strip()


def _title(text: str) -> str:
    title = _one_line(text)
    if not 1 <= len(title) <= TITLE_MAX:
        raise _refused(f"A title has 1 to {TITLE_MAX} characters.", "title")
    refuse_key_like(title, "title")
    return title


def said(spoken: str, longer: str, client_id: str) -> Said:
    if not CLIENT_ID.fullmatch(client_id):
        raise ApiError("validation_error", "Invalid clientId")
    short, rest = _one_line(spoken), _lines(longer)
    if not short:
        raise ApiError("validation_error", "A message needs a body")
    if len(short) > SPOKEN_MAX:
        raise _refused(
            f"The spoken text may have at most {SPOKEN_MAX} characters. Put the rest in the longer"
            " text.",
            "spoken",
        )
    if len(rest) > LONGER_MAX:
        raise _refused(f"The longer text may have at most {LONGER_MAX:,} characters.", "longer")
    if len(rest.encode()) > LONGER_MAX_BYTES:  # fewer characters that take more bytes each
        raise ApiError("payload_too_large", "Not saved. The longer text is too large.")
    refuse_key_like(short, "spoken")
    refuse_key_like(rest, "longer")
    return Said(short, rest, client_id)


# -- who, and where -------------------------------------------------------------------------------


def is_on(reader: Reader, project_id: str) -> bool:
    return plugins.state_of(reader, project_id, ID)[0]


def off(*, saving: bool = False) -> ApiError:
    lost = "Not saved. " if saving else ""
    return ApiError("feature_off", f"{lost}Threads is off in this project.", {"feature": ID})


def may_read(reader: Reader, principal: Principal, project_id: str) -> bool:
    """A person who is not restricted to Intake, or an agent of the project: a member, its lead or
    an operator (`judge`, the one rule), wherever the switch of the write boundary stands. A tie
    with one ticket opens no thread."""
    if principal.kind == "user":
        return not (principal.restricted or is_restricted(reader, principal.id))
    from crewhub_loops.auth.write_boundary import (
        judge,  # noqa: PLC0415 - the auth layer imports the domain
    )

    return (
        principal.kind == "agent"
        and judge(reader, principal, project_id, None, comment_only=False).allowed
    )


def _open_to(
    reader: Reader, principal: Principal, project_id: str, missing: str, *, saving: bool = False
) -> None:
    """First whether it is there for this reader, only then whether Threads is on."""
    if not may_read(reader, principal, project_id):
        raise ApiError("not_found", f"{missing} not found")
    if not is_on(reader, project_id):
        raise off(saving=saving)


def get_thread(
    reader: Reader, principal: Principal, thread_id: str, *, saving: bool = False
) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM threads WHERE id = ?", (thread_id,))
    if row is None:
        raise ApiError("not_found", "Thread not found")
    _open_to(reader, principal, str(row["project_id"]), "Thread", saving=saving)
    return row


# -- writing --------------------------------------------------------------------------------------


def _sent_before(
    tx: Tx, actor_id: str, message: Said, project_id: str, thread_id: str | None
) -> str | None:
    """The thread of the message that this sender already sent under this id, or None. `thread_id`:
    where it goes now; None for a thread that it opens in this project. An id that was used anywhere
    else is refused in the same words, whether or not the sender can still see that thread."""
    row = tx.query_one(
        "SELECT m.*, t.project_id FROM thread_messages m JOIN threads t ON t.id = m.thread_id"
        " WHERE m.author_id = ? AND m.client_id = ?",
        (actor_id, message.client_id),
    )
    if row is None:
        return None
    there = row["project_id"] == project_id and (
        row["number"] == 1 if thread_id is None else row["thread_id"] == thread_id
    )
    same = row["erased_at"] is not None or (row["spoken"], row["longer"]) == (
        message.spoken,
        message.longer,
    )
    if not there or not same:
        raise ApiError("conflict", "clientId already identifies another message")
    return str(row["thread_id"])


def _may_write(tx: Tx | ReadTx, principal: Principal, project_id: str) -> sqlite3.Row | None:
    """The questions before anything is saved: the roles, and whom it would wake. The project whose
    lead hears of it, or None: an answer of the lead itself wakes nobody, so no two agents can keep
    each other going. A sender that may not wake the lead is refused whole. A window that only
    reads asks the same, and nothing of it is counted."""
    project = require_active_project(tx, project_id)
    if isinstance(tx, Tx):
        role_asks.ask(tx, principal.id, "comment.create", project_id)
    elif not role_asks.would_allow(tx, principal.id, ACTION, project_id):
        raise role_asks.no_role(ACTION)
    if project["lead_id"] == principal.id:
        return None
    if isinstance(tx, Tx):
        external_limits.may_wake(tx, principal.id, str(project["lead_id"]))
    else:
        external_limits.ask_wake(tx, principal.id, str(project["lead_id"]))
    return project


def ask_read(reader: Reader, principal: Principal, project_id: str) -> None:
    """What the list of threads of a project asks first. A no is the refusal it would give."""
    _open_to(reader, principal, project_id, "Project")


def ask_write(reader: ReadTx, principal: Principal, project_id: str) -> None:
    """What a new thread and a message ask before anything is saved, for who only wants to know.
    Nobody is woken. A no is the refusal the write would give."""
    _open_to(reader, principal, project_id, "Project", saving=True)
    _may_write(reader, principal, project_id)


def _new_thread(tx: Tx, author_id: str, project_id: str, title: str) -> str:
    thread_id, now = new_id(PREFIXES["thread"]), now_iso()
    with authorize(tx, (ACTION,), one_row("threads", INSERT, thread_id)):
        tx.execute(
            "INSERT INTO threads (id, project_id, title, author_id, created_at, last_message_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (thread_id, project_id, title, author_id, now, now),
        )
    return thread_id


def _message(tx: Tx, principal: Principal, thread: sqlite3.Row, message: Said) -> None:
    """The next message of the thread. Its event asks whether there is room in the hour."""
    thread_id, now = str(thread["id"]), now_iso()
    last = tx.query_one(
        "SELECT COALESCE(max(number), 0) AS n FROM thread_messages WHERE thread_id = ?",
        (thread_id,),
    )
    assert last is not None
    number = int(last["n"]) + 1
    rows = (
        *one_row("thread_messages", INSERT, thread_id, key=str(number)),
        *one_row("threads", UPDATE, thread_id, "last_message_at"),
    )
    with authorize(tx, (ACTION,), rows):
        tx.execute(
            "INSERT INTO thread_messages (thread_id, number, author_id, client_id, spoken, longer,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                thread_id,
                number,
                principal.id,
                message.client_id,
                message.spoken,
                message.longer,
                now,
            ),
        )
        tx.execute("UPDATE threads SET last_message_at = ? WHERE id = ?", (now, thread_id))
    tx.emit(
        "thread.written",
        actor_id=principal.id,
        project_id=str(thread["project_id"]),
        payload={"threadId": thread_id, "number": number},
    )


def open_thread(
    db: Database, bus: Bus | None, slug: str, principal: Principal, *, title: str, message: Said
) -> str:
    """A new thread with its first message; the id. Sent again: the thread that is there."""
    with write_tx(db, bus) as tx:
        project_id = str(get_project(tx, slug)["id"])
        _open_to(tx, principal, project_id, "Project", saving=True)
        name = _title(title)
        before = _sent_before(tx, principal.id, message, project_id, None)
        if before is not None:
            return before
        wakes = _may_write(tx, principal, project_id)
        thread_id = _new_thread(tx, principal.id, project_id, name)
        _message(tx, principal, get_thread(tx, principal, thread_id), message)
        if wakes is not None:
            thread_notices.wake_lead(tx, wakes)
        return thread_id


def write(
    db: Database, bus: Bus | None, thread_id: str, principal: Principal, *, message: Said
) -> None:
    with write_tx(db, bus) as tx:
        thread = get_thread(tx, principal, thread_id, saving=True)
        project_id = str(thread["project_id"])
        if _sent_before(tx, principal.id, message, project_id, thread_id) is not None:
            return
        if thread["closed_at"] is not None:
            require_active_project(tx, project_id)  # in the archive nobody can open it again
            raise ApiError("conflict", CLOSED)
        wakes = _may_write(tx, principal, project_id)
        _message(tx, principal, thread, message)
        if wakes is not None:
            thread_notices.wake_lead(tx, wakes)


def may_close(reader: Reader, principal: Principal, project_id: str) -> bool:
    """Of who may read the thread: a person, or the lead of the project. So never an outside agent:
    the database takes none as a lead."""
    if principal.kind == "user":
        return True
    lead = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    return lead is not None and lead["lead_id"] == principal.id


def can_close(db: Database, principal: Principal, project_id: str) -> bool:
    """Whether the page shows the button: what `close` asks, for a project of this reader."""
    with db.reading() as reader:
        project = reader.query_one("SELECT archived_at FROM projects WHERE id = ?", (project_id,))
        return (
            project is not None
            and project["archived_at"] is None
            and may_close(reader, principal, project_id)
            and role_asks.would_allow(reader, principal.id, "comment.create", project_id)
        )


def close(
    db: Database, bus: Bus | None, thread_id: str, principal: Principal, *, seen: int | None
) -> None:
    """Nobody writes in it until it is opened again; who may read it still can. `seen`: the last
    message that whoever closes it has seen; None opens the thread again. Closing a closed thread
    changes nothing."""
    with write_tx(db, bus) as tx:
        thread = get_thread(tx, principal, thread_id)
        project_id = str(thread["project_id"])
        if not may_close(tx, principal, project_id):
            raise ApiError(
                "forbidden",
                "Only a person or the lead of this project can close a thread or open it again.",
            )
        require_active_project(tx, project_id)
        role_asks.ask(tx, principal.id, "comment.create", project_id)
        if (thread["closed_at"] is None) == (seen is None):
            return
        if seen is not None and tx.query_one(
            "SELECT 1 FROM thread_messages WHERE thread_id = ? AND number > ?", (thread_id, seen)
        ):
            raise ApiError(
                "conflict",
                "Not closed. Somebody wrote in this thread in between. Read it first.",
            )
        _set_closed(tx, thread_id, None if seen is None else principal.id)
        changed(tx, principal.id, project_id, thread_id)


def _set_closed(tx: Tx, thread_id: str, by: str | None) -> None:
    row = one_row("threads", UPDATE, thread_id, "closed_at", "closed_by")
    with authorize(tx, (ACTION,), row):
        tx.execute(
            "UPDATE threads SET closed_at = ?, closed_by = ? WHERE id = ?",
            (now_iso() if by else None, by, thread_id),
        )


def changed(tx: Tx, actor_id: str, project_id: str, thread_id: str) -> None:
    """Something else than a new message: the open pages load the thread again. Nobody is told."""
    tx.emit(
        "thread.changed",
        actor_id=actor_id,
        project_id=project_id,
        payload={"threadId": thread_id},
    )


def mark_read(
    db: Database, thread_id: str, principal: Principal, *, read_from: int, read_to: int
) -> None:
    """This reader was shown the messages from this number up to and with that one. Never back,
    never further than what is there, and never past a message of somebody else it was not shown."""
    with write_tx(db) as tx:
        get_thread(tx, principal, thread_id)
        if not tx.query_one(
            "SELECT 1 FROM thread_messages WHERE thread_id = ? AND number = ?", (thread_id, read_to)
        ):
            raise ApiError("not_found", "Message not found")
        skipped = tx.query_one(
            "SELECT 1 FROM thread_messages WHERE thread_id = :thread AND number < :start"
            " AND author_id != :reader AND number > COALESCE((SELECT read_to FROM thread_reads"
            " WHERE thread_id = :thread AND reader_id = :reader), 0) LIMIT 1",
            {"thread": thread_id, "start": read_from, "reader": principal.id},
        )
        if skipped is not None:
            raise ApiError(
                "conflict",
                f"Not marked as read. There are unread messages before {read_from}.",
            )
        _mark(tx, thread_id, principal.id, read_to)


def _mark(tx: Tx, thread_id: str, reader_id: str, read_to: int) -> None:
    mark = (
        *one_row("thread_reads", INSERT, thread_id, key=reader_id),
        *one_row("thread_reads", UPDATE, thread_id, "read_to", "read_at", key=reader_id),
    )
    with authorize(tx, (), mark, own_state=True):
        tx.execute(
            "INSERT INTO thread_reads (thread_id, reader_id, read_to, read_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (thread_id, reader_id) DO UPDATE"
            " SET read_to = excluded.read_to, read_at = excluded.read_at"
            " WHERE excluded.read_to > read_to",
            (thread_id, reader_id, read_to, now_iso()),
        )


# -- reading --------------------------------------------------------------------------------------

# what this reader has not read: the messages of others after its mark
_UNREAD = (
    "(SELECT count(*) FROM thread_messages m WHERE m.thread_id = t.id AND m.author_id != :reader"
    " AND m.number > COALESCE((SELECT r.read_to FROM thread_reads r WHERE r.thread_id = t.id"
    " AND r.reader_id = :reader), 0))"
)


_COLUMNS = (
    f"t.*, p.slug AS project_slug, p.lead_id,"  # noqa: S608
    f" p.archived_at IS NOT NULL AS project_archived, {_UNREAD} AS unread,"  # noqa: S608
    " (SELECT max(m.number) FROM thread_messages m WHERE m.thread_id = t.id) AS messages,"
    " COALESCE((SELECT r.read_to FROM thread_reads r WHERE r.thread_id = t.id"
    " AND r.reader_id = p.lead_id), 0) AS lead_read_to,"
    " COALESCE((SELECT r.read_to FROM thread_reads r WHERE r.thread_id = t.id"
    " AND r.reader_id = :reader), 0) AS read_to,"
    " EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = t.author_id"
    " AND a.external = 1) AS started_outside"
)


def outside_reads(reader: Reader, project_id: str) -> bool:
    """Does an outside agent read along in this project? One that only reads the tickets (`reader`,
    `viewer`) has no way into Threads."""
    return (
        reader.query_one(
            "SELECT 1 FROM agent_projects ap JOIN agents a ON a.principal_id = ap.agent_id"
            " WHERE ap.project_id = ? AND a.external = 1 AND a.disabled = 0"
            " AND a.reader = 0 AND a.viewer = 0",
            (project_id,),
        )
        is not None
    )


def shown(reader: Reader, principal: Principal, thread_id: str) -> sqlite3.Row:
    """One thread as `list_threads` gives it."""
    get_thread(reader, principal, thread_id)
    row = reader.query_one(
        f"SELECT {_COLUMNS} FROM threads t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        " WHERE t.id = :id",
        {"reader": principal.id, "id": thread_id},
    )
    assert row is not None
    return row


def lead_told(reader: Reader, row: sqlite3.Row) -> bool:
    """Was a line about it typed for the lead after the last message? `row`: of `list_threads`."""
    told = thread_notices.last_told(reader, str(row["project_id"]), str(row["lead_id"]))
    return told is not None and told >= str(row["last_message_at"])


def of_reader(
    reader: Reader, principal: Principal, *, slug: str | None, unread: bool
) -> tuple[str, dict[str, Any]]:
    """The condition on `threads t`, with its values, for the threads of one project or of every
    project of this reader where Threads is on. `unread`: only those with something this reader has
    not read."""
    if slug is not None:
        project = get_project(reader, slug)
        _open_to(reader, principal, str(project["id"]), "Project")
        places = [str(project["id"])]
    else:
        places = [
            str(row["id"])
            for row in reader.query("SELECT id FROM projects WHERE archived_at IS NULL")
            if is_on(reader, str(row["id"])) and may_read(reader, principal, str(row["id"]))
        ]
    params: dict[str, Any] = {"reader": principal.id}
    params |= {f"p{i}": place for i, place in enumerate(places)}
    where = f"t.project_id IN ({', '.join(f':p{i}' for i in range(len(places)))})"
    return (f"{where} AND {_UNREAD} > 0" if unread else where), params


def list_threads(
    reader: Reader,
    principal: Principal,
    *,
    slug: str | None = None,
    unread: bool = False,
    closed: bool | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> tuple[list[sqlite3.Row], str | None]:
    """The threads of this reader (`of_reader`), the last active first; `closed`: only
    the closed ones, or only the open ones."""
    where, params = of_reader(reader, principal, slug=slug, unread=unread)
    if closed is not None:
        where += f" AND t.closed_at IS {'NOT ' if closed else ''}NULL"
    limit = min(max(limit, 1), LIST_MAX)
    params["more"] = limit + 1
    after = decode_cursor(cursor, 2)
    if after is not None:
        if not all(isinstance(part, str) for part in after):
            raise ApiError("validation_error", "Invalid cursor")
        params |= {"at": after[0], "id": after[1]}
        where += " AND (t.last_message_at, t.id) < (:at, :id)"
    rows = reader.query(
        f"SELECT {_COLUMNS}"  # noqa: S608
        " FROM threads t JOIN projects p ON p.id = t.project_id"
        f" WHERE {where} ORDER BY t.last_message_at DESC, t.id DESC LIMIT :more",
        params,
    )
    page = rows[:limit]
    more = len(rows) > limit
    return page, encode_cursor([page[-1]["last_message_at"], page[-1]["id"]]) if more else None


def rows_of(reader: Reader, principal: Principal, ids: list[str]) -> list[sqlite3.Row]:
    """These threads as `list_threads` gives them, in this order. Who may read them was asked."""
    params: dict[str, Any] = {"reader": principal.id} | {f"t{i}": x for i, x in enumerate(ids)}
    rows = reader.query(
        f"SELECT {_COLUMNS} FROM threads t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        f" WHERE t.id IN ({', '.join(f':t{i}' for i in range(len(ids)))})",
        params,
    )
    return sorted(rows, key=lambda row: ids.index(row["id"]))


def messages(
    reader: Reader, thread_id: str, *, after: int | None = None, limit: int = 50
) -> tuple[list[sqlite3.Row], bool]:
    """The messages after this number, in order, and whether there are more; without a number the
    last ones. Ask `get_thread` first: that is who may read. Reading marks nothing (`mark_read`)."""
    limit = min(max(limit, 1), MESSAGES_MAX)
    if after is None:
        last = reader.query_one(
            "SELECT max(number) AS n FROM thread_messages WHERE thread_id = ?", (thread_id,)
        )
        after = max(0, int(last["n"] or 0) - limit) if last is not None else 0
    rows = reader.query(
        "SELECT m.*, EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = m.author_id"
        " AND a.external = 1) AS outside FROM thread_messages m"
        " WHERE m.thread_id = ? AND m.number > ? ORDER BY m.number LIMIT ?",
        (thread_id, after, limit + 1),
    )
    return rows[:limit], len(rows) > limit
