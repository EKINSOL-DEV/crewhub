"""Durable participant chat. Text stays in messages; transport and events carry ids only."""

import json
import re
import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, delivery_wait
from crewhub_loops.domain.agent_access import is_human_admin, require_human_admin
from crewhub_loops.domain.agent_validation import key_like
from crewhub_loops.domain.common import Reader, clip, get_principal
from crewhub_loops.domain.features import (
    BUBBLES,
    DM_PER_HOUR,
    DM_PER_HOUR_DEFAULT,
    get_global_feature,
    require_global_feature,
)
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row
from crewhub_loops.ids import new_id
from crewhub_loops.richtext.markdown_out import doc_to_markdown
from crewhub_loops.richtext.profiles import IMAGE_SRC_RE, TICKET
from crewhub_loops.richtext.sanitize import Sanitized, sanitize_doc
from crewhub_loops.timeutil import iso_after, now_iso, parse_iso, utcnow
from crewhub_loops.uploads.bind import bind_dm

CLIENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$", re.ASCII)
ATTACHMENT_ID = re.compile(r"at_[0-9A-Z]{12}")  # the order the message names them in


def _gate(reader: Reader, owner_user_id: str) -> None:
    require_global_feature(reader, BUBBLES, owner_user_id=owner_user_id)


def _agent(reader: Reader, agent_id: str) -> None:
    row = get_principal(reader, agent_id)
    if row is None or row["kind"] != "agent":
        raise ApiError("not_found", "Agent not found")
    if row["agent_disabled"] or row["agent_role"] != "lead":
        raise ApiError("forbidden", "Chat requires an enabled lead")
    if row["agent_viewer"]:
        raise ApiError("forbidden", "A viewer only looks: it cannot be sent a message")


def _viewer(reader: Reader, actor_id: str) -> bool:
    """L1 (CrewHub World): an enabled external agent the owner made a VIEWER reads ONLY the chat
    where the person who made its key takes part (`VISIBLE_TO_MAKER`) and never speaks. Only the
    three reads ask this (`list_threads`, `list_messages`, `read_message`); `_participant`, `send`,
    `reply` and `mark_read` keep their own guards, so a delivery's privacy never depends on it."""
    row = reader.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ? AND viewer = 1 AND external = 1"
        " AND disabled = 0",
        (actor_id,),
    )
    return row is not None


# A message the key's maker takes part in: one the maker wrote, or an answer (`reply_to`) to one the
# maker wrote. A thread is one agent's conversation with ALL admins, so another admin's messages,
# and what the agent answered them, are not the maker's; an agent message that answers nobody
# (`reply_to` NULL) is not either. Bound: `:maker`. Used for the messages (alias `m`).
VISIBLE_TO_MAKER = (
    "(m.author_id = :maker OR m.reply_to IN"
    " (SELECT w.id FROM dm_messages w WHERE w.author_id = :maker))"
)
# The maker must still be an enabled human admin; else the key reads no chat.
MAKER_IS_ADMIN = (
    "EXISTS (SELECT 1 FROM users u WHERE u.principal_id = :maker AND u.role = 'admin'"
    " AND u.disabled = 0)"
)


def _maker_ok(reader: Reader, maker_id: str | None) -> bool:
    if maker_id is None:
        return False
    row = reader.query_one(f"SELECT {MAKER_IS_ADMIN} AS ok", {"maker": maker_id})  # noqa: S608
    return row is not None and bool(row["ok"])


def _participant(reader: Reader, actor_id: str, agent_id: str) -> None:
    if is_human_admin(reader, actor_id):
        return
    row = get_principal(reader, actor_id)
    if actor_id != agent_id or row is None or row["kind"] != "agent" or row["agent_disabled"]:
        raise ApiError("forbidden", "Thread participants only")


def require_delivery_participant(reader: Reader, row: sqlite3.Row, actor_id: str) -> None:
    """Ticket access stays unchanged. A DM delivery is private even to an operator."""
    if row["ticket_id"] is None and row["dm_message_id"] is not None:
        message = _message(reader, str(row["dm_message_id"]))
        _participant(reader, actor_id, str(message["agent_id"]))


def delivery_visibility_sql() -> str:
    """Delivery-list predicate; filters before LIMIT, with the viewer bound twice."""
    return (
        "(ticket_id IS NOT NULL OR report_id IS NOT NULL OR scheduled_run_id IS NOT NULL"
        " OR EXISTS (SELECT 1 FROM dm_messages m"
        " JOIN dm_threads dt ON dt.id = m.thread_id WHERE m.id = dm_message_id"
        " AND (dt.agent_id = :viewer OR EXISTS (SELECT 1 FROM users u"
        " WHERE u.principal_id = :viewer AND u.role = 'admin' AND u.disabled = 0))))"
    )


def _thread(reader: Reader, agent_id: str) -> sqlite3.Row | None:
    return reader.query_one("SELECT * FROM dm_threads WHERE agent_id = ?", (agent_id,))


def ensure_thread(tx: Tx, agent_id: str) -> sqlite3.Row:
    """The agent's thread, made when it is missing."""
    thread = _thread(tx, agent_id)
    if thread is None:
        now = now_iso()
        tx.execute(
            "INSERT INTO dm_threads(id, agent_id, created_at, last_message_at) VALUES (?, ?, ?, ?)",
            (new_id("dt_"), agent_id, now, now),
        )
        thread = _thread(tx, agent_id)
    assert thread is not None
    return thread


def _message(reader: Reader, message_id: str) -> sqlite3.Row:
    row = reader.query_one(
        "SELECT m.*, t.agent_id, m.rowid AS ordinal FROM dm_messages m JOIN dm_threads t ON "
        "t.id = m.thread_id WHERE m.id = ?",
        (message_id,),
    )
    if row is None:
        raise ApiError("not_found", "Message not found")
    return row


def _name_the_attachments(node: object, rows: dict[str, sqlite3.Row]) -> None:
    """Put the file name back into the message the reader gets (CL-179): a stored node is the
    attachment's reference only. A file node gets `name`, `size`, `mime`, an image its `alt`, from
    the attachment row of this message (the same row `attachments` lists)."""
    if isinstance(node, list):
        for child in node:
            _name_the_attachments(child, rows)
    elif isinstance(node, dict):
        attrs = node.get("attrs")
        if isinstance(attrs, dict) and node.get("type") in ("image", "fileAttachment"):
            found = IMAGE_SRC_RE.fullmatch(str(attrs.get("src", "")))
            row = rows.get(str(attrs.get("attachmentId") or (found.group(1) if found else "")))
            if row is not None and node["type"] == "image":
                attrs["alt"] = row["filename"]
            elif row is not None:
                attrs.update(name=row["filename"], size=row["size"], mime=row["mime"])
        _name_the_attachments(node.get("content"), rows)


def message_out(reader: Reader, row: sqlite3.Row) -> dict[str, Any]:
    delivery = reader.query_one("SELECT * FROM deliveries WHERE id = ?", (row["delivery_id"],))
    author = get_principal(reader, str(row["author_id"]))
    assert author is not None
    body = json.loads(row["body"])
    if "doc" not in body:
        # a bare document without its envelope: the system line of a consumed delegation was
        # stored that way until 7/10 (delegations.system_line), and reading the thread was a 500
        body = {"v": 1, "profile": TICKET.name, "doc": body}
    attachments = reader.query(
        "SELECT id, filename, mime, size, width, height FROM attachments"
        " WHERE dm_message_id = ? AND deleted_at IS NULL",
        (row["id"],),
    )
    order = {at: i for i, at in enumerate(dict.fromkeys(ATTACHMENT_ID.findall(row["body"])))}
    attachments = sorted(attachments, key=lambda a: (order.get(a["id"], len(order)), a["id"]))
    _name_the_attachments(body.get("doc"), {a["id"]: a for a in attachments})
    return {
        "id": row["id"],
        "threadId": row["thread_id"],
        "author": {
            "id": author["id"],
            "kind": author["kind"],
            "displayName": author["display_name"],
        },
        "body": body,
        "bodyMarkdown": doc_to_markdown(body["doc"]),
        "bodyText": row["body_text"],
        "attachments": [
            {
                "id": a["id"],
                "name": a["filename"],
                "mime": a["mime"],
                "size": a["size"],
                "width": a["width"],
                "height": a["height"],
                "url": f"/api/attachments/{a['id']}/raw",
            }
            for a in attachments
        ],
        "replyTo": row["reply_to"],
        "clientId": row["client_id"],
        "createdAt": row["created_at"],
        "deliveryId": row["delivery_id"],
        "deliveryState": None if delivery is None else delivery["state"],
        "deliveryError": None if delivery is None else delivery["last_error"],
        "deliveryWait": delivery_wait.for_sender(reader, delivery, utcnow()),
        "answeredAt": row["answered_at"],
        "kind": row["kind"],
        "state": "answered"
        if row["answered_at"]
        else "delivered"
        if row["reply_to"] is not None
        or row["kind"] is not None
        or (delivery is not None and delivery["state"] == "forwarded")
        else "queued",
    }


def list_threads(
    reader: Reader,
    actor_id: str,
    *,
    owner_user_id: str,
    maker_id: str | None = None,
    own_only: bool = False,
) -> list[dict[str, Any]]:
    """`own_only` (CL-494 step 4): the request came through CrewHub World's own origin: the
    signed-in person (`maker_id`) reads like a viewer key made by them, only their own
    conversation, never another admin's."""
    _gate(reader, owner_user_id)
    admin = is_human_admin(reader, actor_id)
    viewer = own_only or (not admin and _viewer(reader, actor_id))
    if not admin and not viewer:
        _participant(reader, actor_id, actor_id)
    if viewer:
        # F1: only the threads where the key's maker wrote at least one message
        # the times too come only from the messages the maker takes part in: another admin's
        # message must not move a thread up the list or set its `lastMessageAt`
        rows = (
            reader.query(
                "SELECT t.id, t.agent_id, min(m.created_at) AS created_at,"  # noqa: S608
                " max(m.created_at) AS last_message_at FROM dm_threads t"
                " JOIN dm_messages m ON m.thread_id = t.id"
                f" WHERE {VISIBLE_TO_MAKER}"
                " GROUP BY t.id HAVING sum(m.author_id = :maker) > 0"
                " ORDER BY last_message_at DESC, t.id",
                {"maker": maker_id},
            )
            if _maker_ok(reader, maker_id)
            else []
        )
    else:
        rows = reader.query(
            "SELECT * FROM dm_threads WHERE (? OR agent_id = ?) ORDER BY last_message_at DESC, id",
            (admin, actor_id),
        )
    # whose reading the `unreadCount` is about: the caller's; for a viewer (L1) the MAKER's, the
    # person whose chat it shows (a viewer never reads a message in loops' sense), counted over
    # the messages the maker takes part in only
    reads_of = str(maker_id) if viewer else actor_id
    out = []
    for row in rows:
        if viewer:
            unread = reader.query_one(
                f"SELECT count(*) AS n FROM dm_messages m WHERE m.thread_id = :thread"  # noqa: S608
                f" AND m.author_id != :maker AND {VISIBLE_TO_MAKER}"
                " AND m.rowid > COALESCE((SELECT c.rowid FROM dm_reads r JOIN dm_messages c ON"
                " c.id = r.last_read_message_id WHERE r.user_id = :maker"
                " AND r.thread_id = :thread), 0)",
                {"thread": row["id"], "maker": reads_of},
            )
        else:
            unread = reader.query_one(
                "SELECT count(*) AS n FROM dm_messages m WHERE m.thread_id = ?"
                " AND m.author_id != ? AND m.rowid > COALESCE((SELECT c.rowid FROM dm_reads r"
                " JOIN dm_messages c ON c.id = r.last_read_message_id WHERE r.user_id = ?"
                " AND r.thread_id = ?), 0)",
                (row["id"], reads_of, reads_of, row["id"]),
            )
        assert unread is not None
        out.append(
            {
                "id": row["id"],
                "agentId": row["agent_id"],
                "createdAt": row["created_at"],
                "lastMessageAt": row["last_message_at"],
                "unreadCount": unread["n"],
            }
        )
    return out


def list_messages(
    reader: Reader,
    agent_id: str,
    actor_id: str,
    *,
    owner_user_id: str,
    before: str | None = None,
    limit: int = 50,
    maker_id: str | None = None,
    own_only: bool = False,
) -> dict[str, Any]:
    _gate(reader, owner_user_id)
    viewer = own_only or (not is_human_admin(reader, actor_id) and _viewer(reader, actor_id))
    if not viewer:
        _participant(reader, actor_id, agent_id)
    _agent(reader, agent_id)
    thread = _thread(reader, agent_id)
    if thread is None or (viewer and not _maker_ok(reader, maker_id)):
        if viewer and before is not None:  # the same answer as a hidden id in a thread it can see
            raise ApiError("not_found", "Message not found")
        return {"messages": [], "nextCursor": None}
    boundary = 2**63 - 1
    if before is not None:
        if viewer:
            # one answer for a missing id, another thread's and a message the maker takes no
            # part in: nothing tells them apart
            found = reader.query_one(
                "SELECT m.rowid AS ordinal FROM dm_messages m WHERE m.id = :id"  # noqa: S608
                f" AND m.thread_id = :thread AND {VISIBLE_TO_MAKER}",
                {"id": before, "thread": thread["id"], "maker": maker_id},
            )
            if found is None:
                raise ApiError("not_found", "Message not found")
            boundary = found["ordinal"]
        else:
            cursor = _message(reader, before)
            if cursor["thread_id"] != thread["id"]:
                raise ApiError("validation_error", "Cursor belongs to another thread")
            boundary = cursor["ordinal"]
    if viewer:  # F1: only the messages the key's maker takes part in
        rows = reader.query(
            f"SELECT * FROM dm_messages m WHERE m.thread_id = :thread AND m.rowid < :boundary"  # noqa: S608
            f" AND {VISIBLE_TO_MAKER} ORDER BY m.rowid DESC LIMIT :limit",
            {"thread": thread["id"], "boundary": boundary, "maker": maker_id, "limit": limit + 1},
        )
    else:
        rows = reader.query(
            "SELECT * FROM dm_messages WHERE thread_id = ? AND rowid < ?"
            " ORDER BY rowid DESC LIMIT ?",
            (thread["id"], boundary, limit + 1),
        )
    more = len(rows) > limit
    page = rows[:limit]
    return {
        "messages": [message_out(reader, r) for r in reversed(page)],
        "nextCursor": page[-1]["id"] if more else None,
    }


def read_message(
    reader: Reader,
    message_id: str,
    actor_id: str,
    *,
    owner_user_id: str,
    maker_id: str | None = None,
    own_only: bool = False,
) -> dict[str, Any]:
    _gate(reader, owner_user_id)
    row = _message(reader, message_id)
    if own_only or (not is_human_admin(reader, actor_id) and _viewer(reader, actor_id)):
        # F1: a message the key's maker does not take part in is "not found", as for a stranger
        seen = _maker_ok(reader, maker_id) and reader.query_one(
            f"SELECT 1 FROM dm_messages m WHERE m.id = :id AND {VISIBLE_TO_MAKER}",  # noqa: S608
            {"id": message_id, "maker": maker_id},
        )
        if not seen:
            raise ApiError("not_found", "Message not found")
    else:
        _participant(reader, actor_id, str(row["agent_id"]))
    return message_out(reader, row)


def _hourly_limit(tx: Tx, thread_id: str, actor_id: str) -> None:
    """CL-232: one author may send `dm_per_hour` messages (the owner's setting, default 120) in one
    thread per hour, both sides alike (the count is per author and thread). A refusal says the limit
    and, in `Retry-After` and in the error's detail, the seconds until the oldest counted message
    leaves the window and a send fits again (the reader's clock and zone are the client's business:
    no clock time here)."""
    limit = get_global_feature(tx, DM_PER_HOUR).value
    if type(limit) is not int:
        limit = DM_PER_HOUR_DEFAULT
    window = tx.query(
        "SELECT created_at FROM dm_messages WHERE thread_id = ? AND author_id = ?"
        " AND created_at >= ? ORDER BY created_at",
        (thread_id, actor_id, iso_after(-3600)),
    )
    if len(window) < limit:
        return
    leaves = parse_iso(str(window[len(window) - limit]["created_at"])).timestamp() + 3600
    seconds = max(1, int(leaves - utcnow().timestamp()) + 1)
    raise ApiError(
        "too_many_attempts",
        f"Chat limit reached: {limit} messages an hour in this thread",
        {"limit": limit, "retryAfterSeconds": seconds},
        status=429,
        headers={"Retry-After": str(seconds)},
    )


def _insert(
    tx: Tx,
    thread: sqlite3.Row,
    actor_id: str,
    sanitized: Sanitized,
    client_id: str,
    reply_to: str | None,
    kind: str | None = None,
) -> sqlite3.Row:
    """Store the message, bind its attachments (`sanitized.attachment_ids`, CL-179) in this same
    transaction, route it. A retry under the same `clientId` returns the stored message."""
    if not CLIENT_ID.fullmatch(client_id):
        raise ApiError("validation_error", "Invalid clientId")
    if sanitized.envelope is None or (
        not sanitized.body_text.strip() and not sanitized.attachment_ids
    ):  # a message may be attachments only (CL-179)
        raise ApiError("validation_error", "A message needs a body")
    encoded = dumps(sanitized.envelope)
    if key_like(encoded):
        raise ApiError("validation_error", "A message looks like a key", {"reason": "key_like"})
    existing = tx.query_one(
        "SELECT * FROM dm_messages WHERE thread_id = ? AND author_id = ? AND client_id = ?",
        (thread["id"], actor_id, client_id),
    )
    if existing is not None:
        if existing["body"] != encoded or existing["reply_to"] != reply_to:
            raise ApiError("conflict", "clientId already identifies another message")
        return existing
    _hourly_limit(tx, thread["id"], actor_id)
    message_id, now = new_id("dm_"), now_iso()
    tx.execute(
        "INSERT INTO dm_messages(id, thread_id, author_id, body, body_text, reply_to, "
        "client_id, created_at, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            message_id,
            thread["id"],
            actor_id,
            encoded,
            sanitized.body_text,
            reply_to,
            client_id,
            now,
            kind,
        ),
    )
    tx.execute("UPDATE dm_threads SET last_message_at = ? WHERE id = ?", (now, thread["id"]))
    bind_dm(tx, message_id, sanitized.attachment_ids, actor_id)
    seq = tx.emit(
        "dm.created",
        actor_id=actor_id,
        payload={"threadId": thread["id"], "messageId": message_id, "agentId": thread["agent_id"]},
    )
    if kind is not None:
        pass  # a notice for the owner: it is delivered to nobody
    elif reply_to is None:
        delivery_id = new_id("dl_")
        tx.execute(
            "INSERT INTO deliveries(id, event_seq, recipient_id, dm_message_id, reason, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 'dm', ?, ?)",
            (delivery_id, seq, thread["agent_id"], message_id, now, now),
        )
        tx.execute("UPDATE dm_messages SET delivery_id = ? WHERE id = ?", (delivery_id, message_id))
        tx.emit(
            "delivery.created",
            actor_id=actor_id,
            payload={
                "deliveryId": delivery_id,
                "recipientId": thread["agent_id"],
                "reason": "dm",
                "dmThreadId": thread["id"],
            },
        )
    else:
        tx.execute(
            "UPDATE dm_messages SET answered_at = COALESCE(answered_at, ?) WHERE id = ?",
            (now, reply_to),
        )
        tx.emit(
            "dm.answered",
            actor_id=actor_id,
            payload={
                "threadId": thread["id"],
                "messageId": reply_to,
                "agentId": thread["agent_id"],
            },
        )
    audit.record(
        tx,
        actor_id=actor_id,
        action="dm.terminal_wait" if kind else "dm.send" if reply_to is None else "dm.reply",
        target_id=message_id,
        outcome="created",
        evidence={
            "threadId": str(thread["id"]),
            "messageId": message_id,
            "recipientIds": []
            if kind
            else [str(thread["agent_id"])]
            if reply_to is None
            else [str(_message(tx, reply_to)["author_id"])],
        },
    )
    return _message(tx, message_id)


def notice(tx: Tx, thread_id: str, text: str, client_id: str) -> sqlite3.Row:
    """CL-412: one message of `system` in the lead's thread, delivered to the lead like any chat
    message (a `dm` delivery). It informs and authorises nothing: the server's own checks decide
    what the lead's next call may do. A repeat under the same `client_id` is the stored message."""
    thread = tx.query_one("SELECT * FROM dm_threads WHERE id = ?", (thread_id,))
    assert thread is not None
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    sanitized = sanitize_doc({"type": "doc", "content": [paragraph]})
    return _insert(tx, thread, "system", sanitized, client_id, None)


TERMINAL_WAIT_SENTENCE = "I am waiting on something only my terminal can answer."
TERMINAL_WAIT_GAP_S = (
    600  # one such message per agent and chat in ten minutes: an agent cannot flood the owner
)


def _terminal_wait_thread(tx: Tx, actor_id: str) -> sqlite3.Row:
    """The chat the message goes to: an enabled LEAD's own chat; any other agent of a project (not a
    viewer, not external, not a probe) goes to the chat of the lead of its ONE live project.
    Anything else is refused: the message never lands in a chat the agent does not belong to."""
    agent = tx.query_one(
        "SELECT disabled, role, viewer, external FROM agents WHERE principal_id = ?", (actor_id,)
    )
    if (
        agent is None
        or agent["disabled"]
        or agent["viewer"]
        or agent["external"]
        or agent["role"] == "probe"
    ):
        raise ApiError("forbidden", "Only an enabled agent of a project may ask for its terminal")
    if agent["role"] == "lead":
        return ensure_thread(tx, actor_id)
    leads = {
        str(r["lead_id"])
        for r in tx.query(
            "SELECT p.lead_id FROM agent_projects ap JOIN projects p ON p.id = ap.project_id"
            " WHERE ap.agent_id = ? AND p.archived_at IS NULL",
            (actor_id,),
        )
    }
    if len(leads) != 1:
        raise ApiError(
            "conflict", "This agent belongs to no single project chat", {"reason": "no_single_chat"}
        )
    lead = next(iter(leads))
    _agent(tx, lead)  # the lead must be an enabled lead
    return ensure_thread(tx, lead)


def terminal_wait(
    db: Database, bus: Bus | None, actor_id: str, *, owner_user_id: str
) -> dict[str, Any]:
    """CL-532 slice G: an agent says it waits on something only its terminal can answer. The body is
    the SERVER's fixed sentence (never the agent's text: the request has no field), there is no link
    and no target; the web shows a 'View terminal' button for the message's AUTHOR (derived, never a
    field). At most one in `TERMINAL_WAIT_GAP_S` per AGENT, any chat (429 with Retry-After).
    Delivered to nobody."""
    with write_tx(db, bus) as tx:
        _gate(tx, owner_user_id)
        thread = _terminal_wait_thread(tx, actor_id)
        last = tx.query_one(
            "SELECT created_at FROM dm_messages WHERE author_id = ?"
            " AND kind = 'terminal_wait' AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
            (actor_id, iso_after(-TERMINAL_WAIT_GAP_S)),
        )
        if last is not None:
            seconds = max(
                1,
                int(
                    parse_iso(str(last["created_at"])).timestamp()
                    + TERMINAL_WAIT_GAP_S
                    - utcnow().timestamp()
                )
                + 1,
            )
            raise ApiError(
                "too_many_attempts",
                "You already asked for your terminal a moment ago: wait for the owner",
                {"retryAfterSeconds": seconds},
                status=429,
                headers={"Retry-After": str(seconds)},
            )
        paragraph = {
            "type": "paragraph",
            "content": [{"type": "text", "text": TERMINAL_WAIT_SENTENCE}],
        }
        sanitized = sanitize_doc({"type": "doc", "content": [paragraph]})
        row = _insert(
            tx,
            thread,
            actor_id,
            sanitized,
            "tw-" + new_id("")[:20].replace("_", ""),
            None,
            "terminal_wait",
        )
        return message_out(tx, row)


def send(
    db: Database,
    bus: Bus | None,
    agent_id: str,
    *,
    actor_id: str,
    sanitized: Sanitized,
    client_id: str,
    owner_user_id: str,
) -> dict[str, Any]:
    with write_tx(db, bus) as tx:
        _gate(tx, owner_user_id)
        require_human_admin(tx, actor_id)
        _agent(tx, agent_id)
        if not tx.dispatch_open():  # O1a: nothing would deliver it, so nothing is stored
            raise ApiError("dispatch_gated", "Agents are not connected yet")
        thread = ensure_thread(tx, agent_id)
        row = _insert(tx, thread, actor_id, sanitized, client_id, None)
        return message_out(tx, row)


def reply(
    db: Database,
    bus: Bus | None,
    message_id: str,
    *,
    actor_id: str,
    sanitized: Sanitized,
    client_id: str,
    owner_user_id: str,
) -> dict[str, Any]:
    with write_tx(db, bus) as tx:
        _gate(tx, owner_user_id)
        parent = _message(tx, message_id)
        if actor_id != parent["agent_id"]:
            raise ApiError("forbidden", "Only this thread agent may reply")
        _agent(tx, actor_id)
        require_human_admin(tx, str(parent["author_id"]))
        if parent["reply_to"] is not None:
            raise ApiError("validation_error", "Reply to a human message")
        thread = _thread(tx, actor_id)
        assert thread is not None
        return message_out(tx, _insert(tx, thread, actor_id, sanitized, client_id, message_id))


def mark_read(
    db: Database, agent_id: str, message_id: str, *, actor_id: str, owner_user_id: str
) -> None:
    with write_tx(db) as tx:
        _gate(tx, owner_user_id)
        require_human_admin(tx, actor_id)
        row = _message(tx, message_id)
        if row["agent_id"] != agent_id:
            raise ApiError("validation_error", "Read cursor belongs to another thread")
        tx.execute(
            "INSERT INTO dm_reads(user_id, thread_id, last_read_message_id) VALUES (?, ?, ?) ON "
            "CONFLICT(user_id, thread_id) DO UPDATE SET last_read_message_id = "
            "excluded.last_read_message_id WHERE (SELECT rowid FROM dm_messages WHERE id = "
            "excluded.last_read_message_id) > (SELECT rowid FROM dm_messages WHERE id = "
            "dm_reads.last_read_message_id)",
            (actor_id, row["thread_id"], message_id),
        )


def bubbles(reader: Reader, actor_id: str, *, owner_user_id: str) -> dict[str, Any]:
    _gate(reader, owner_user_id)
    require_human_admin(reader, actor_id)
    user = reader.query_one("SELECT pinned_bubbles FROM users WHERE principal_id = ?", (actor_id,))
    assert user is not None
    if user["pinned_bubbles"] is not None:
        pins = json.loads(user["pinned_bubbles"])
    else:
        pins = [
            r["principal_id"]
            for r in reader.query(
                "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
            )
        ]
    return {"pinnedAgentIds": pins}


def _store_pins(tx: Tx, user_id: str, pins: list[str]) -> None:
    with authorize(tx, IDENTITY, one_row("users", UPDATE, user_id, "pinned_bubbles")):
        tx.execute(
            "UPDATE users SET pinned_bubbles = ? WHERE principal_id = ?", (dumps(pins), user_id)
        )


def set_bubbles(
    db: Database, pins: list[str], *, actor_id: str, owner_user_id: str
) -> dict[str, Any]:
    with write_tx(db) as tx:
        _gate(tx, owner_user_id)
        require_human_admin(tx, actor_id)
        if len(pins) > 100 or len(set(pins)) != len(pins):
            raise ApiError("validation_error", "Invalid pins")
        for agent_id in pins:
            _agent(tx, agent_id)
        _store_pins(tx, actor_id, pins)
        return bubbles(tx, actor_id, owner_user_id=owner_user_id)


def pinned_by(reader: Reader, name: str) -> list[sqlite3.Row]:
    """The users who have this agent among their pinned chats. A stored value that is no list
    counts as none."""
    return reader.query(
        "SELECT principal_id, pinned_bubbles FROM users WHERE CASE WHEN json_valid(pinned_bubbles)"
        " THEN json_type(pinned_bubbles) = 'array' AND EXISTS"
        " (SELECT 1 FROM json_each(users.pinned_bubbles) p WHERE p.value = ?) ELSE 0 END",
        (name,),
    )


def unpin_removed_agent(tx: Tx, name: str) -> None:
    """The removal of an agent takes it out of everyone's pinned chats (CL-952), in the transaction
    of the removal. A stored value that is no list stays as it is and does not stop the removal."""
    for user in pinned_by(tx, name):
        pins = [pin for pin in json.loads(user["pinned_bubbles"]) if pin != name]
        _store_pins(tx, user["principal_id"], pins)


def summary(
    reader: Reader, agent_id: str, actor_id: str, *, owner_user_id: str, public_url: str
) -> dict[str, Any]:
    _gate(reader, owner_user_id)
    require_human_admin(reader, actor_id)
    _agent(reader, agent_id)
    comments = reader.query(
        "SELECT c.id, c.body_text, c.created_at, t.key FROM comments c JOIN tickets t ON t.id "
        "= c.ticket_id WHERE c.author_id = ? AND c.kind = 'normal' AND c.deleted_at IS NULL "
        "AND json_extract(c.body_json, '$.erased') IS NULL "
        "ORDER BY c.rowid DESC LIMIT 5",
        (agent_id,),
    )
    tickets = reader.query(
        "SELECT t.id, t.key, t.title, t.status FROM tickets t JOIN projects p ON p.id = "
        "t.project_id WHERE t.assignee_id = ? AND t.status != 'done' AND t.archived_at IS NULL"
        " AND p.archived_at IS NULL ORDER BY t.updated_at DESC, t.id",
        (agent_id,),
    )
    # CL-772 point 4: a question card this agent put to the person reading that is still open (a
    # `ticket ask` row with no answer, not withdrawn (CL-813), on an open ticket that waits on that
    # person): the chat's chip under a queued message points to it. Only the ticket's key: never the
    # question's words.
    question = reader.query_one(
        "SELECT t.key FROM ticket_grill g JOIN tickets t ON t.id = g.ticket_id"
        " JOIN projects p ON p.id = t.project_id WHERE g.asker_id = ?"
        " AND g.answer_comment_id IS NULL AND g.withdrawn_at IS NULL"
        " AND t.waiting_on_id = ? AND t.status != 'done'"
        " AND t.archived_at IS NULL AND t.held_at IS NULL AND p.archived_at IS NULL"
        " ORDER BY g.rowid DESC LIMIT 1",
        (agent_id, actor_id),
    )
    return {
        "openQuestion": None
        if question is None
        else {"ticketKey": question["key"], "url": f"{public_url.rstrip('/')}/t/{question['key']}"},
        "comments": [
            {
                "id": r["id"],
                "text": clip(str(r["body_text"] or ""), 140),
                "createdAt": r["created_at"],
                "ticketKey": r["key"],
                "url": f"{public_url.rstrip('/')}/t/{r['key']}#c-{r['id']}",
            }
            for r in comments
        ],
        "tickets": [dict(r) | {"url": f"{public_url.rstrip('/')}/t/{r['key']}"} for r in tickets],
    }
