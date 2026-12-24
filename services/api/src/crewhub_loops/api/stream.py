"""Event queries and the NDJSON stream loop (PLAN §3).

`fetch_events` reads `events` rows as envelopes; `stream_events` is the long-lived loop behind
`GET /api/events/stream`: replay in batches, then wait on the bus or a 5 s recheck, heartbeats that
never run ahead of what was sent, principal revalidation and a hard end after 300 s.
"""

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import anyio.to_thread
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.cursor import CursorBox
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.event_visibility import Viewer, reads_history, sent_payload, stream_clause
from crewhub_loops.domain.event_visibility import event_visibility_sql as event_visibility_sql
from crewhub_loops.domain.notifications import (
    ACCESS_RESTRICTION,
    COORDINATOR_BLOCKED,
    INTAKE,
    PLUGIN_LEFT_OUT,
    admin_plugin_notices,
    intake_notices,
    owner_access_notices,
    owner_notices,
    relevance,
)
from crewhub_loops.settings import Settings
from crewhub_loops.shutdown import WorkersClosedError
from crewhub_loops.timeutil import now_iso

BATCH = 500

# ASGI scope key under which `serve.AbortingHttpProtocol` hands the connection's `transport.abort`.
ABORT_KEY = "chl.abort_transport"


@dataclass
class Timing:
    """Stream clock settings (seconds); tests shrink them on the module-level `TIMING`."""

    heartbeat: float = 15.0
    recheck: float = 5.0
    revalidate: float = 60.0
    max_age: float = 300.0
    send_timeout: float = 10.0  # one write to a stalled consumer may block this long
    clock: Callable[[], float] = field(default=time.monotonic)


TIMING = Timing()

# Stream admission (reserved before the response starts): a caller can not fill the server's
# connection budget (`serve.LIMIT_CONCURRENCY`, 256), which ordinary requests share.
MAX_STREAMS_PER_PRINCIPAL = 4
MAX_STREAMS_TOTAL = 64


class StreamLimiter:
    """Open-stream slots per principal and in total. Single event loop: no locking needed.

    CL-853 S3: also the registry that ENDS a principal's open streams at once (a marking): each
    stream keeps the principal's generation from when it opened and ends when it changes. `kick`
    runs in a write's `after_commit` (a worker thread); it only replaces one int in a dict, which a
    stream's check reads whole, and the commit's bus notification that follows wakes the stream."""

    def __init__(self) -> None:
        self.by_principal: dict[str, int] = {}
        self.total = 0
        self.generations: dict[str, int] = {}

    def generation(self, principal_id: str) -> int:
        return self.generations.get(principal_id, 0)

    def kick(self, principal_id: str) -> None:
        """End every stream of the principal that is open now (a later one is not touched)."""
        self.generations[principal_id] = self.generation(principal_id) + 1

    def acquire(self, principal_id: str) -> bool:
        if (
            self.total >= MAX_STREAMS_TOTAL
            or self.by_principal.get(principal_id, 0) >= MAX_STREAMS_PER_PRINCIPAL
        ):
            return False
        self.by_principal[principal_id] = self.by_principal.get(principal_id, 0) + 1
        self.total += 1
        return True

    def release(self, principal_id: str) -> None:
        count = self.by_principal.get(principal_id, 0)
        if count <= 0:
            return
        self.total -= 1
        if count == 1:
            del self.by_principal[principal_id]
        else:
            self.by_principal[principal_id] = count - 1


class BoundedStream(StreamingResponse):
    """A streaming response that can not be held open by its consumer.

    Every write is bounded by `send_timeout` (a stalled reader is dropped), the whole response by
    `max_age + send_timeout`, and `on_close` (the slot release) runs on completion, cancellation,
    client disconnect and error alike.
    """

    def __init__(self, *args: Any, on_close: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._on_close = on_close
        self._abort: Callable[[], None] | None = None

    async def stream_response(self, send: Send) -> None:
        timing = TIMING

        async def bounded(message: Any) -> None:
            async with asyncio.timeout(timing.send_timeout):
                await send(message)

        try:
            async with asyncio.timeout(timing.max_age + timing.send_timeout):
                await super().stream_response(bounded)
        except TimeoutError:
            # A graceful close would wait for the output a stalled reader never takes, so the
            # connection (and its share of the connection budget) would stay: abort it instead.
            if self._abort is not None:
                self._abort()
            return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self._abort = scope.get(ABORT_KEY)
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._on_close()


@dataclass(frozen=True)
class EventFilter:
    viewer_id: str | None = None  # mandatory at the HTTP boundary; absent means no chat
    maker_id: str | None = None  # a viewer key's maker: the one person whose chat it reads (F1)
    ticket_id: str | None = None  # `ticket=`: only this ticket's events
    own_chat: bool = False  # through the world's own origin: the person's own conversation only
    project: str | None = None
    types: tuple[str, ...] = ()
    for_me: str | None = None  # the caller's principal id when `for=me`
    notify_for: str | None = None  # a person's id when `notify=1`: envelopes get `notify` (CL-13)
    # CL-772: the process's live settings, only on a `notify=1` stream: the owner id is read from
    # them at each batch, never kept (in the desktop app it changes at the first account, CL-327).
    # Not in the sealed cursor's context: it decides `owner_notices` only.
    owner_settings: Settings | None = field(default=None, compare=False)
    operator: bool = False  # `Principal.is_operator`: sees every lane event (CL-82)


_SELECT = (
    "SELECT e.seq, e.ts, e.type, e.payload, p.slug, p.key AS pkey,"
    " t.id AS tid, t.key AS tkey, t.title, a.id AS aid, a.kind AS akind"
    " FROM events e"
    " LEFT JOIN projects p ON p.id = e.project_id"
    " LEFT JOIN tickets t ON t.id = e.ticket_id"
    " JOIN principals a ON a.id = e.actor_id"
    " WHERE @WHERE@ ORDER BY e.seq LIMIT :limit"
)
_RECIPIENTS = (
    "SELECT event_seq, recipient_id FROM deliveries"
    " WHERE event_seq IN (@MARKS@) ORDER BY recipient_id"
)


def _viewer(flt: EventFilter) -> Viewer:
    return Viewer(
        id=flt.viewer_id, maker=flt.maker_id, operator=flt.operator, own_chat=flt.own_chat
    )


def _where(after: int, flt: EventFilter) -> tuple[str, dict[str, Any]]:
    clauses = ["e.seq > :after"]
    params: dict[str, Any] = {"after": after}
    visible, rule_params = stream_clause(_viewer(flt))
    clauses.append(visible)
    params.update(rule_params)
    if flt.ticket_id is not None:
        clauses.append("e.ticket_id = :ticket")
        params["ticket"] = flt.ticket_id
    if flt.project is not None:
        clauses.append("p.slug = :project")
        params["project"] = flt.project
    if flt.types:
        names = {f"t{i}": name for i, name in enumerate(flt.types)}
        clauses.append("e.type IN (" + ", ".join(f":{n}" for n in names) + ")")
        params.update(names)
    if flt.for_me is not None:
        if "ticket.progress" not in flt.types:
            # status lines belong on the ticket page: a lane must not read its own back via `for=me`
            clauses.append("e.type != 'ticket.progress'")
        clauses.append(
            "(t.assignee_id = :me"
            " OR EXISTS (SELECT 1 FROM deliveries d"
            "            WHERE d.event_seq = e.seq AND d.recipient_id = :me)"
            " OR (e.type = 'delivery.created' AND json_extract(e.payload, '$.recipientId') = :me)"
            " OR EXISTS (SELECT 1 FROM deliveries d WHERE d.id = json_extract(e.payload,"
            " '$.deliveryId')"
            " AND d.dm_message_id IS NOT NULL AND d.recipient_id = :me)"
            " OR (e.type LIKE 'dm.%' AND json_extract(e.payload, '$.agentId') = :me)"
            " OR (e.type = 'lane.alert' AND json_extract(e.payload, '$.leadId') = :me))"
        )
        params["me"] = flt.for_me
    return " AND ".join(clauses), params


def _envelope(
    row: sqlite3.Row,
    recipients: list[str],
    notify: str | None,
    opens: str | None = None,
    *,
    history: bool,
) -> dict[str, Any]:
    payload = sent_payload(row, history=history)
    if row["type"] == "delivery.created" and isinstance(payload.get("recipientId"), str):
        recipients = sorted({*recipients, payload["recipientId"]})
    env: dict[str, Any] = {
        "v": 1,
        "seq": row["seq"],
        "ts": row["ts"],
        "type": row["type"],
        "project": None if row["slug"] is None else {"slug": row["slug"], "key": row["pkey"]},
        "ticket": None
        if row["tid"] is None
        else {"id": row["tid"], "key": row["tkey"], "title": row["title"]},
        "actor": {"id": row["aid"], "kind": row["akind"]},
        "recipientIds": recipients,
        "payload": payload,
    }
    if notify is not None:
        env["notify"] = notify
    if opens is not None:  # CL-774: only beside the owner's `coordinator_blocked`
        env["notifyAgentId"] = opens
    return env


def fetch_events(
    db: Database, *, after: int, limit: int, flt: EventFilter
) -> tuple[list[dict[str, Any]], int]:
    """Envelopes with `seq > after`, oldest first, at most `limit`, plus the CURSOR: the `seq` of
    the last envelope returned, else `after`. The cursor never passes an event the viewer may not
    see (CL-390: the global tail would show that hidden activity happened)."""
    where, params = _where(after, flt)
    # `where` is built from fixed fragments with named placeholders; values are always bound.
    sql = _SELECT.replace("@WHERE@", where)
    with db.reading() as reader:
        rows = reader.query(sql, {**params, "limit": limit})
        # through the world's own origin a person reads their conversation, not the installation
        history = bool(rows) and not flt.own_chat and reads_history(reader, flt.viewer_id)
        recipients: dict[int, list[str]] = {}
        if rows:
            marks = ", ".join("?" for _ in rows)
            for r in reader.query(
                _RECIPIENTS.replace("@MARKS@", marks), tuple(r["seq"] for r in rows)
            ):
                recipients.setdefault(r["event_seq"], []).append(r["recipient_id"])
        edits = not flt.types or "comment.updated" in flt.types
        notes = (
            relevance(reader, flt.notify_for, rows, edits_sent=edits)
            if flt.notify_for and rows
            else {}
        )
        opens: dict[int, str] = {}
        if flt.notify_for and rows:  # CL-772: the owner's ticketless notice (else nothing is read)
            owner = flt.owner_settings.owner_user_id if flt.owner_settings else None
            # CL-774: the notice carries the coordinator's id, the page its click opens
            opens = owner_notices(db, flt.notify_for, owner, rows)
            notes |= dict.fromkeys(opens, COORDINATOR_BLOCKED)
            # CL-853 S3: a marking or a conversion, the owner's ticketless notice too
            notes |= dict.fromkeys(
                owner_access_notices(db, flt.notify_for, owner, rows), ACCESS_RESTRICTION
            )
            # CL-915: the server started without an installed plugin, for every human admin
            notes |= dict.fromkeys(admin_plugin_notices(db, flt.notify_for, rows), PLUGIN_LEFT_OUT)
            notes |= dict.fromkeys(intake_notices(db, flt.notify_for, rows), INTAKE)  # CL-856
    events = [
        _envelope(
            r,
            recipients.get(r["seq"], []),
            notes.get(r["seq"]),
            opens.get(r["seq"]),
            history=history,
        )
        for r in rows
    ]
    return events, (int(events[-1]["seq"]) if events else after)


SEED_WINDOW = 10_000  # events a live stream's seed may look back over (CL-390)


def visible_tail(db: Database, flt: EventFilter, *, fallback: bool = True) -> int:
    """Where a live stream starts: the `seq` of the newest event the viewer MAY see among the most
    recent events, never the global tail (CL-390: that would show hidden activity). The look-back
    is BOUNDED so a log full of hidden events can not make this query long (it runs under the
    shared database lock): only rows above `low` are examined, `low` being the log's tail minus
    `SEED_WINDOW` rounded DOWN to a multiple of `SEED_WINDOW` (at most twice the window).
    No visible event above `low`: the seed is `low` itself. That can only replay visible events
    (there are none above it now) and never skips one; `low` moves once per `SEED_WINDOW` events
    of the whole log, so it tells nothing about a single hidden event. Visibility only: the
    project, type and `for` filters are not applied. (An index can not answer this exactly: the
    chat, lane, owner-request and admin rules read the payload and other tables.)"""
    row = db.query_one("SELECT COALESCE(MAX(seq), 0) AS tail FROM events")
    tail = 0 if row is None else int(row["tail"])
    low = max(0, tail - SEED_WINDOW) // SEED_WINDOW * SEED_WINDOW
    visible, rule_params = stream_clause(_viewer(flt))
    params: dict[str, Any] = {"low": low, "tail": tail, **rule_params}
    only = ""
    if flt.own_chat:  # through the world's origin: the forced chat types decide the seed too
        names = flt.types or ("dm.created", "dm.answered")
        params.update({f"t{i}": name for i, name in enumerate(names)})
        only = " AND e.type IN (" + ", ".join(f":t{i}" for i in range(len(names))) + ")"
    sql = (
        "SELECT e.seq FROM events e WHERE e.seq > :low AND e.seq <= :tail AND "  # noqa: S608 - fixed fragments
        + visible
        + only
        + " ORDER BY e.seq DESC LIMIT 1"
    )
    found = db.query_one(
        sql, params
    )  # `seq <= tail`: inserts between the two reads cannot widen the window
    if found is None:
        return low if fallback else 0  # CL-406: the sealed cursor never shows the rounded edge
    return int(found["seq"])


def encode(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"


def heartbeat(seq: int, cursor: str | None = None) -> bytes:
    """`seq` = the last envelope sent (never ahead of it). `cursor` (CL-406, only on a stream that
    can seal one): the opaque token for "everything up to now is judged"."""
    body: dict[str, Any] = {"v": 1, "type": "heartbeat", "seq": seq, "ts": now_iso()}
    if cursor is not None:
        body["cursor"] = cursor
    body["ts"] = body.pop("ts")  # `ts` stays last, as before
    return encode(body)


def current_tail(db: Database) -> int:
    """The log's newest `seq`. NEVER shown to a caller: it only becomes the unreadable `W` of a
    sealed cursor (CL-406)."""
    row = db.query_one("SELECT COALESCE(MAX(seq), 0) AS tail FROM events")
    return 0 if row is None else int(row["tail"])


def _page(db: Database, after: int, flt: EventFilter) -> list[dict[str, Any]]:
    return fetch_events(db, after=after, limit=BATCH, flt=flt)[0]


async def stream_events(
    db: Database,
    bus: Bus,
    *,
    after: int,
    flt: EventFilter,
    revalidate: Callable[[], None] | None,
    scan_from: int | None = None,
    box: CursorBox | None = None,
    ended: Callable[[], bool] | None = None,
) -> AsyncIterator[bytes]:
    """NDJSON lines until the caller disconnects, `revalidate` raises `ApiError`, `max_age`, or the
    server stops (`bus.closing`: the stream just ends, no error line).

    `last_sent` is the seq of the last envelope written (`after` before the first): the heartbeat
    carries it, so a client that stores it never skips an event. The version is read *before*
    each query: a commit after the query has already bumped it and `wait_change` returns at once.

    CL-406: `scan_from` (from a sealed cursor, `W`) is where the scanning starts, `after` (`S`)
    stays the public position: the heartbeat's `seq` is the last envelope sent or `after`, NEVER
    the scan position. With a `box` the heartbeat also carries a fresh sealed `cursor` for
    `(last_sent, scan)`: `scan` moves up to the tail read BEFORE an empty query (so an event
    committed meanwhile is above it and is found next time).

    CL-853 S3: `ended` (the limiter's kick) is checked before every event and every wait, like the
    deadlines: a marked person's stream ends at the commit's wake-up, not at the revalidation.
    """
    timing = TIMING
    clock = timing.clock
    started = last_beat = last_check = clock()
    last_sent = after
    scan = after if scan_from is None else max(after, scan_from)

    async def must_end() -> bool:
        """Deadlines, checked before every event and every wait (a slow consumer never skips
        them): the age limit and, every `revalidate` seconds, the caller's credentials."""
        nonlocal last_check
        if bus.closing:  # the server stops: end at once, a client reconnects with `after=<seq>`
            return True
        if ended is not None and ended():  # CL-853 S3: the principal was kicked (a marking)
            return True
        now = clock()
        if now - started >= timing.max_age:
            return True
        if revalidate is not None and now - last_check >= timing.revalidate:
            try:
                # Resolving the caller can also refresh a session's timestamp.
                await db.workers.run_sync(revalidate)
            except (ApiError, WorkersClosedError):
                return True
            last_check = clock()
        return False

    while True:
        if await must_end():
            return
        version = bus.version
        tail = await anyio.to_thread.run_sync(current_tail, db) if box is not None else 0
        events = await anyio.to_thread.run_sync(_page, db, scan, flt)
        if events:
            for env in events:
                if await must_end():
                    return
                yield encode(env)
                last_sent = scan = env["seq"]
            last_beat = clock()
            continue
        scan = max(scan, tail)  # nothing to see in (scan, tail]: judged
        now = clock()
        if now - last_beat >= timing.heartbeat:
            yield heartbeat(last_sent, None if box is None else box.seal(flt, last_sent, scan))
            last_beat = now
        deadlines = [
            timing.recheck,
            last_beat + timing.heartbeat - now,
            started + timing.max_age - now,
        ]
        if revalidate is not None:
            deadlines.append(last_check + timing.revalidate - now)
        await bus.wait_change(version, max(0.01, min(deadlines)))
