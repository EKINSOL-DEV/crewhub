"""Browser notifications (CL-13): per-user preferences and which events matter to a viewer.

Relevance is computed on read, on the viewer's own stream (`notify=1`): a stream row gets a
`notify` type when the event concerns them, they are not its actor, the type is switched on and
do-not-disturb is not active. The server decides, so a second device agrees. Nothing but the type
is added to the envelope (no bodies).
"""

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.notifications import NOTIFY_DEFAULTS, NOTIFY_TYPES, NotificationPrefs
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.agent_access import is_human_admin, is_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.lanes import is_coordinators_lane
from crewhub_loops.domain.routing import comment_mention_handles, extract_mention_handles
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

_UNSET: Any = object()


def _read_row(reader: Reader, user_id: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT notify_prefs, dnd_until FROM users WHERE principal_id = ?", (user_id,)
    )


def _resolve(row: sqlite3.Row | None) -> tuple[dict[str, bool], str | None]:
    types = dict(NOTIFY_DEFAULTS)
    dnd: str | None = None
    if row is not None:
        try:
            stored = json.loads(row["notify_prefs"]) if row["notify_prefs"] else {}
        except ValueError:
            stored = {}
        if isinstance(stored, dict):
            types.update({k: v for k, v in stored.items() if k in types and isinstance(v, bool)})
        until = row["dnd_until"]
        if until:
            try:
                if parse_iso(str(until)) > utcnow():
                    dnd = str(until)
            except (ValueError, OverflowError):
                dnd = None
    return types, dnd


def prefs_of(reader: Reader, user_id: str) -> tuple[dict[str, bool], str | None]:
    return _resolve(_read_row(reader, user_id))


def get_prefs(db: Database, user_id: str) -> NotificationPrefs:
    with db.reading() as reader:
        types, dnd = prefs_of(reader, user_id)
    return NotificationPrefs(types=types, dnd_until=dnd)  # type: ignore[arg-type]


DND_PAST = timedelta(minutes=5)
DND_MAX = timedelta(days=30)


def _valid_dnd(value: str) -> str:
    """A full ISO-8601 timestamp with an offset, from 5 minutes ago to 30 days ahead; else 400."""
    bad = ApiError(
        "validation_error", "dndUntil must be a timestamp with offset, up to 30 days ahead"
    )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise bad from None
    if parsed.tzinfo is None or parsed.utcoffset() is None or "T" not in value.upper():
        raise bad
    try:
        instant = parsed.astimezone(UTC)
    except (OverflowError, ValueError):
        raise bad from None
    now = utcnow()
    if not now - DND_PAST <= instant <= now + DND_MAX:
        raise bad
    return to_iso(instant)


def _store_types(tx: Tx, user_id: str, types: str) -> None:
    with authorize(tx, (), one_row("users", UPDATE, user_id, "notify_prefs"), own_state=True):
        tx.execute("UPDATE users SET notify_prefs = ? WHERE principal_id = ?", (types, user_id))


def _store_dnd(tx: Tx, user_id: str, until: str | None) -> None:
    with authorize(tx, (), one_row("users", UPDATE, user_id, "dnd_until"), own_state=True):
        tx.execute("UPDATE users SET dnd_until = ? WHERE principal_id = ?", (until, user_id))


def update_prefs(
    db: Database,
    user_id: str,
    *,
    types: dict[str, bool] | None = None,
    dnd_until: str | None = _UNSET,
) -> NotificationPrefs:
    """Merge `types` into the stored switches; set `dnd_until` (ISO, None = off) when given."""
    normalized: str | None = None
    if dnd_until is not _UNSET and dnd_until is not None:
        normalized = _valid_dnd(dnd_until)
    with write_tx(db) as tx:
        row = _read_row(tx, user_id)
        if row is None:
            raise ApiError("not_found", "User not found")
        if types:
            try:
                stored = json.loads(row["notify_prefs"]) if row["notify_prefs"] else {}
            except ValueError:
                stored = {}
            stored = {**(stored if isinstance(stored, dict) else {}), **types}
            _store_types(tx, user_id, json.dumps(stored, separators=(",", ":")))
        if dnd_until is not _UNSET:
            _store_dnd(tx, user_id, normalized)
    return get_prefs(db, user_id)


def _mentions(
    viewer: str, body_json: str | None, body_text: str | None, *, comment: bool = False
) -> bool:
    parsed = None
    if body_json:
        try:
            parsed = json.loads(body_json)
        except ValueError:
            parsed = None
    if comment:
        return viewer in comment_mention_handles(body_text or "", parsed)
    doc = parsed.get("doc") if isinstance(parsed, dict) else None
    return viewer in extract_mention_handles(body_text or "", doc)


def _last_naming(
    reader: Reader, viewer: str, ticket_ids: Sequence[str], edited: Sequence[sqlite3.Row]
) -> dict[str, int]:
    """`comment id -> seq` of the last edit that newly named `viewer`. Only that event tells of the
    mention, so a person who catches up on the comment and its edits hears of it once."""
    if not edited:
        return {}
    tm, cm = (", ".join("?" for _ in some) for some in (ticket_ids, edited))
    sql = (
        "SELECT seq, payload FROM events WHERE +type = 'comment.updated'"  # noqa: S608
        f" AND ticket_id IN ({tm}) AND json_extract(payload, '$.commentId') IN ({cm}) ORDER BY seq"
    )
    out: dict[str, int] = {}
    for row in reader.query(sql, (*ticket_ids, *(c["id"] for c in edited))):
        payload = json.loads(row["payload"])
        if viewer in (payload.get("newMentions") or []):
            out[str(payload["commentId"])] = int(row["seq"])
    return out


def relevance(
    reader: Reader, viewer: str, events: Sequence[sqlite3.Row], *, edits_sent: bool = True
) -> dict[int, str]:
    """`seq -> notify type` for the events (rows of `stream._SELECT`) that concern `viewer`.
    `edits_sent`: this reader also gets `comment.updated`, so an edit can tell of its own names."""
    types, dnd = prefs_of(reader, viewer)
    if dnd is not None or not any(types.values()):
        return {}
    out: dict[int, str] = {}
    candidates = [e for e in events if e["tid"] is not None and e["aid"] != viewer]
    if not candidates:
        return out
    payloads = {int(e["seq"]): json.loads(e["payload"]) for e in candidates}
    ids = sorted({e["tid"] for e in candidates})
    marks = ", ".join("?" for _ in ids)
    sql = (
        "SELECT id, created_by, assignee_id, waiting_on_id"  # noqa: S608
        f" FROM tickets WHERE id IN ({marks})"
    )
    tickets = {r["id"]: r for r in reader.query(sql, tuple(ids))}
    created = sorted({e["tid"] for e in candidates if e["type"] == "ticket.created"})
    bodies: dict[str, sqlite3.Row] = {}
    if created:  # a body is read only where it can matter: a new ticket
        bm = ", ".join("?" for _ in created)
        sql = f"SELECT id, body_json, body_text FROM tickets WHERE id IN ({bm})"  # noqa: S608
        bodies = {r["id"]: r for r in reader.query(sql, tuple(created))}
    comment_ids = [
        c
        for e in candidates
        if (
            e["type"] == "comment.created"
            or (e["type"] == "comment.updated" and payloads[int(e["seq"])].get("newMentions"))
        )
        and isinstance(c := payloads[int(e["seq"])].get("commentId"), str)
    ]
    comments: dict[str, sqlite3.Row] = {}
    if comment_ids:
        cm = ", ".join("?" for _ in comment_ids)
        sql = (
            "SELECT c.id, c.body_json, c.body_text, c.edited_at, c.author_id = 'system' OR EXISTS ("  # noqa: S608
            " SELECT 1 FROM grill_summaries g WHERE g.comment_id = c.id"
            " AND g.ticket_id = c.ticket_id) AS generated FROM comments c"
            f" WHERE c.kind = 'normal' AND c.deleted_at IS NULL AND c.id IN ({cm})"
        )
        comments = {r["id"]: r for r in reader.query(sql, tuple(comment_ids))}
    edited = [c for c in comments.values() if c["edited_at"]] if edits_sent else []
    named_last = _last_naming(reader, viewer, ids, edited)
    for e in candidates:
        ticket = tickets.get(e["tid"])
        if ticket is None:
            continue
        matched = _matches(viewer, e, payloads[int(e["seq"])], ticket, bodies, comments, named_last)
        chosen = next((t for t in NOTIFY_TYPES if t in matched and types[t]), None)
        if chosen is not None:
            out[int(e["seq"])] = chosen
    return out


COORDINATOR_BLOCKED = "coordinator_blocked"
BLOCKED_REMINDER = "blocked_reminder"  # the lane alert of a lane blocked for 10 minutes (CL-772)
# A lane alert emits `lane.alert` at EVERY change of its row; `state` tells them apart. Only the
# opening event says `open` (it woke someone) or `suppressed` (it woke nobody, as a lead-less
# lane's). A forward says `delivered`, an end says `resolved`. A cap summary re-opens a carrier row
# as `open` with the category `held back` (`lanes.HELD_CATEGORY`): that is no opening either.
OPENING_STATES = ("open", "suppressed")
HELD_CATEGORY = "held back"


def owner_notices(
    db: Database,
    viewer: str,
    owner_user_id: str | None,
    events: Sequence[sqlite3.Row],
) -> dict[int, str]:
    """CL-772: `seq -> the coordinator's agent id` for the `lane.alert` events of kind
    `blocked_reminder` whose lane is the coordinator's, on the reminder's OPENING event only (one
    notice per blocked stretch), when `viewer` is THE OWNER, the type is on and do-not-disturb
    is off. It has no ticket, so it is not a `relevance` row. Nothing is read unless the batch holds
    such an event: every other stream is answered exactly as before. The owner and the coordinator
    are read now, per call (the caller reads the owner id from the live settings at each batch:
    in the desktop app it changes at the first account, CL-327). "The coordinator's own lane" is
    decided by piece 3's own `lanes.is_coordinators_lane` with the alert's session and name, so the
    owner hears of exactly the lanes piece 3 withholds the coordinator's notice for.
    Each such event is marked `coordinator_blocked` by the caller, and the id is what a click on
    the notice opens (CL-774): the coordinator's own page, also for a lane bound to it under
    another name (the lane's name may be no agent's, or another agent's)."""
    if not owner_user_id:
        return {}
    named: dict[int, tuple[str, str]] = {}
    for event in events:
        if event["type"] != "lane.alert" or event["aid"] == viewer:
            continue
        payload = json.loads(event["payload"])
        if not isinstance(payload, dict) or payload.get("kind") != BLOCKED_REMINDER:
            continue
        if payload.get("state") not in OPENING_STATES or payload.get("category") == HELD_CATEGORY:
            continue
        session, name = payload.get("session"), payload.get("name")
        if isinstance(session, str) and session and isinstance(name, str) and name:
            named[int(event["seq"])] = (session, name)
    if not named or not is_owner(db, viewer, owner_user_id):
        return {}
    with db.reading() as reader:  # the stream page holds the lock already (reentrant)
        types, dnd = prefs_of(reader, viewer)
    if dnd is not None or not types.get(COORDINATOR_BLOCKED):
        return {}
    coordinator = coordinator_id(db)
    if coordinator is None:
        return {}
    return {
        seq: coordinator
        for seq, (session, name) in named.items()
        if is_coordinators_lane(db, session, name)
    }


def _matches(
    viewer: str,
    e: sqlite3.Row,
    payload: dict[str, Any],
    ticket: sqlite3.Row,
    bodies: dict[str, sqlite3.Row],
    comments: dict[str, sqlite3.Row],
    named_last: dict[str, int],
) -> set[str]:
    mine = viewer in (ticket["created_by"], ticket["assignee_id"])
    waiting = ticket["waiting_on_id"] == viewer
    found: set[str] = set()
    kind = e["type"]
    if kind == "ticket.created":
        if payload.get("assigneeId") == viewer:
            found.add("new_ticket")
        if waiting:
            found.add("waiting_on_me")
        body = bodies.get(str(e["tid"]))
        if body is not None and _mentions(viewer, body["body_json"], body["body_text"]):
            found.add("mention")
    elif kind == "ticket.updated":
        changed = payload.get("changed") or []
        if viewer in (payload.get("newMentions") or []):
            found.add("mention")
        if "assignee" in changed and ticket["assignee_id"] == viewer:
            found.add("new_ticket")
        if "waiting_on" in changed and (waiting or viewer in (payload.get("tells") or [])):
            found.add("waiting_on_me")  # or nobody else can take it over (`takes_over`)
    elif kind == "ticket.moved":
        # a Done ticket rejected (or taken back) keeps its column but is a status change (CL-89)
        if (
            payload.get("from") != payload.get("to")
            or payload.get("resolution")
            or payload.get("resolutionCleared")
        ):
            if mine:
                found.add("status_mine")
            if payload.get("to") == "review" and waiting:
                found.add("waiting_on_me")
    elif kind == "comment.created":
        comment = comments.get(str(payload.get("commentId")))
        if comment is not None:
            if mine or waiting:
                found.add("comment_on_mine")
            if viewer in (payload.get("tells") or []):
                found.add("waiting_on_me")  # they have to take the ticket over (`left_asker`)
            if (
                not comment["generated"]
                and comment["id"] not in named_last  # that edit tells it
                and _mentions(viewer, comment["body_json"], comment["body_text"], comment=True)
            ):
                found.add("mention")
    elif kind == "comment.updated":  # a changed answer names who it mentions for the first time
        comment = comments.get(str(payload.get("commentId")))
        if (
            comment is not None
            and named_last.get(comment["id"]) == int(e["seq"])
            and _mentions(viewer, comment["body_json"], comment["body_text"], comment=True)
        ):
            found.add("mention")
    elif kind == "ticket.progress" and payload.get("kind") in ("done", "question"):
        if ticket["created_by"] == viewer or waiting:
            found.add("agent_done_question")
    return found


ACCESS_RESTRICTION = "access_restriction"


def owner_access_notices(
    db: Database,
    viewer: str,
    owner_user_id: str | None,
    events: Sequence[sqlite3.Row],
) -> set[int]:
    """CL-853 S3 (§2.4): the `seq`s of the `restriction.updated` events (a person marked restricted
    or converted back) that THE OWNER hears of as a ticketless owner notice, like CL-772's: not the
    owner's own, the type on and do-not-disturb off. Nothing is read unless the batch holds such
    an event, so every other stream is answered exactly as before."""
    if not owner_user_id:
        return set()
    found = {
        int(e["seq"]) for e in events if e["type"] == "restriction.updated" and e["aid"] != viewer
    }
    if not found or not is_owner(db, viewer, owner_user_id):
        return set()
    with db.reading() as reader:  # the stream page holds the lock already (reentrant)
        types, dnd = prefs_of(reader, viewer)
    if dnd is not None or not types.get(ACCESS_RESTRICTION):
        return set()
    return found


PLUGIN_LEFT_OUT = "plugin_left_out"


def admin_plugin_notices(db: Database, viewer: str, events: Sequence[sqlite3.Row]) -> set[int]:
    """CL-915: the `seq`s of the `plugin.left_out` events, a ticketless notice for every human
    admin with the type on and do-not-disturb off. Nothing is read unless the batch holds one."""
    found = {int(e["seq"]) for e in events if e["type"] == "plugin.left_out"}
    if not found or not is_human_admin(db, viewer):
        return set()
    with db.reading() as reader:  # the stream page holds the lock already (reentrant)
        types, dnd = prefs_of(reader, viewer)
    return found if dnd is None and types.get(PLUGIN_LEFT_OUT) else set()


INTAKE = "intake"


def intake_notices(db: Database, viewer: str, events: Sequence[sqlite3.Row]) -> set[int]:
    """CL-856: the `seq`s of the `intake.notice` events for this person, with the type on and
    do-not-disturb off. Nothing is read unless the batch holds one."""
    found = {
        int(e["seq"])
        for e in events
        if e["type"] == "intake.notice" and json.loads(e["payload"]).get("recipientId") == viewer
    }
    if not found:
        return set()
    from crewhub_loops.domain import intake_notices as told  # noqa: PLC0415 - import cycle

    with db.reading() as reader:  # the stream page holds the lock already (reentrant)
        types, dnd = prefs_of(reader, viewer)
        found -= told.outdated(reader, [e for e in events if e["seq"] in found])
    return found if dnd is None and types.get(INTAKE) else set()
