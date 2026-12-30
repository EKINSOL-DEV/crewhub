"""CL-654 step 4: who may see which events, for each kind of viewer, in the feed and in the stream, pinned.

One in-memory database with one event of EVERY type the contract knows, one of a type it does not, and the rows the rule reads (a chat between two people in each of two
threads, a lane alert for each of two leads, owner requests of two people, admin-only types, events of a project). Each viewer class reads the activity feed and the
stream; the visible `seq` lists below are the ones the rule gave on `main` BEFORE it began to return its own parameters (CL-654 step 4), so a change to what anyone may see
fails here, however the rule is written."""

import json
import re
from collections.abc import Iterable

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.contracts.events import EVENT_TYPES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import activity
from crewhub_loops.domain.event_visibility import Viewer, feed_clause, stream_clause
from owner_id import OWNER_ID
from world_db import migrated

TS = "2026-01-01T00:00:00.000Z"
# the viewer classes: the feed reads `viewer_id`; the stream reads the whole `Viewer`
VIEWERS = {
    "admin": Viewer(id=OWNER_ID),
    "lead": Viewer(id="boss"),
    "operator": Viewer(id="oper", operator=True),
    "viewer_key": Viewer(id="vwr", maker=OWNER_ID),
    "member": Viewer(id="bob"),
}
EXPECTED = {
    "admin": (  # (the feed, the stream)
        "1-12 16-17 20-28 86-87",
        "1-82 84-88 90 92",  # 78-81: project access and restriction (CL-853); 82: a plugin left out (CL-915); 83: Intake, for one person (CL-856); 84-85: Threads (CL-969)
    ),
    "lead": (  # (the feed, the stream)
        "1-12 20-28",
        "1-15 19-53 67-77 84-85 92",
    ),
    "operator": (  # (the feed, the stream)
        "1-10 20-28 86-87",
        "1-10 15 19-54 67-77 84-88 90 92",
    ),
    "viewer_key": (  # (the feed, the stream)
        "1-10 20-28",
        "1-12 15 19-51 67-77",
    ),
    "member": (  # (the feed, the stream)
        "1-10 20-28",
        "1-10 15 19-51 67-77 83-85 89",
    ),
}


def _ranges(seqs: Iterable[int]) -> str:
    """The seq numbers as ascending ranges, `1-28 78 79`: short to read, exact to compare."""
    parts: list[str] = []
    start = prev = None
    for n in sorted(seqs):
        if start is not None and n == prev + 1:
            prev = n
            continue
        if start is not None:
            parts.append(f"{start}-{prev}" if prev > start else str(start))
        start = prev = n
    if start is not None:
        parts.append(f"{start}-{prev}" if prev > start else str(start))
    return " ".join(parts)


def _database() -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.write() as conn:
        for pid, kind in (
            (OWNER_ID, "user"),
            ("ann", "user"),
            ("bob", "user"),
            ("boss", "agent"),
            ("oper", "agent"),
            ("vwr", "agent"),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, TS),
            )
        for uid, role in ((OWNER_ID, "admin"), ("ann", "admin"), ("bob", "member")):
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES (?, ?, ?)",
                (uid, role, TS),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boss', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_operator) VALUES ('oper', 's', 'lead', 1)"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, viewer, external) VALUES ('vwr', '', 'lead', 1, 1)"
        )
        for tid, agent in (("dt1", "boss"), ("dt2", "oper")):
            conn.execute(
                "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES (?, ?, ?, ?)",
                (tid, agent, TS, TS),
            )
        for mid, tid, author in (("dm_1", "dt1", OWNER_ID), ("dm_2", "dt2", "bob")):
            conn.execute(
                "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at) VALUES (?, ?, ?, '{}', 'hello', ?, ?)",
                (mid, tid, author, mid, TS),
            )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_X', 'acme-map', 'AM', 'Acme Map', 'boss', ?, ?)",
            (TS, TS),
        )
        conn.execute(  # Threads is on, and the viewer key's agent is a member there: it reads no thread all the same
            "INSERT INTO project_plugins VALUES ('pr_X', 'threads', 1, 1, ?, ?)",
            (TS, OWNER_ID),
        )
        conn.execute("INSERT INTO agent_projects VALUES ('vwr', 'pr_X', ?, ?)", (OWNER_ID, TS))
    return db


def _row(db: Database, kind: str, payload: dict | None = None, project: str | None = None) -> None:
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO events (ts, type, project_id, actor_id, payload) VALUES (?, ?, ?, '{OWNER_ID}', ?)",
            (TS, kind, project, json.dumps(payload or {})),
        )


def _fill(db: Database) -> None:
    for (
        kind
    ) in EVENT_TYPES:  # one of EACH type; the payload carries what the rule reads for its family
        payload: dict = {}
        if kind.startswith("dm."):
            payload = {"threadId": "dt1", "messageId": "dm_1"}
        elif kind == "lane.alert":
            payload = {"leadId": "boss"}
        elif kind == "owner-request.updated":
            payload = {"userId": OWNER_ID}
        elif kind == "intake.notice":
            payload = {"recipientId": "bob"}
        elif kind.startswith("delivery."):
            payload = {"dmThreadId": "dt1"}
        _row(
            db,
            kind,
            payload,
            project="pr_X"
            if kind.startswith(("ticket.", "comment.", "project.", "report.", "thread."))
            else None,
        )
    _row(db, "dm.created", {"threadId": "dt2", "messageId": "dm_2"})  # the second chat
    _row(db, "dm.answered", {"threadId": "dt2", "messageId": "dm_2"})
    _row(db, "lane.alert", {"leadId": "oper"})  # a lane alert of another lead
    _row(db, "owner-request.updated", {"userId": "bob"})  # an owner request of a member
    _row(db, "delivery.updated", {"dmThreadId": "dt2"})
    _row(db, "legacy.unknown")  # a type the contract does not know
    # a lane delivery (a wake) addressed to ONE viewer, the lead: admins and operators see it, its recipient sees it, nobody else does
    _row(db, "delivery.updated", {"laneAlertId": "la1", "deliveryId": "dl1"})
    with db.write() as conn:
        seq = conn.execute("SELECT MAX(seq) FROM events").fetchone()[0]
        conn.execute(
            "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session, episode_seq, kind, category, state, lead_id, ticket_basis, evidence, opened_at)"
            " VALUES ('la1', 1, 'h', 's', 'n', 'p', 'a', 1, 'blocked', 'c', 'open', 'boss', 'none', '{}', ?)",
            (TS,),
        )
        conn.execute(
            "INSERT INTO deliveries (id, event_seq, recipient_id, reason, lane_alert_id, created_at, updated_at) VALUES ('dl1', ?, 'boss', 'lane', 'la1', ?, ?)",
            (seq, TS, TS),
        )


def test_every_viewer_class_sees_exactly_these_events_in_the_feed_and_in_the_stream() -> None:
    # the rule returns its own parameters: every placeholder in its text is bound, none is a `?`
    for sql, params in (
        stream_clause(Viewer(id="v", maker="m", operator=True, own_chat=True)),
        feed_clause("v"),
    ):
        assert set(re.findall(r":([a-z_]+)", sql)) == set(params) and "?" not in sql
    db = _database()
    _fill(db)
    streams: dict[str, list[int]] = {}
    for name, viewer in VIEWERS.items():
        feed = _ranges(
            row["seq"] for row in activity.list_activity(db, limit=100, viewer_id=viewer.id)[0]
        )
        flt = EventFilter(
            viewer_id=viewer.id, maker_id=viewer.maker, operator=viewer.operator
        )  # the stream's own read, over every event
        seen = [event["seq"] for event in fetch_events(db, after=0, limit=1000, flt=flt)[0]]
        stream = _ranges(seen)
        assert (feed, stream) == EXPECTED[name], name
        streams[name] = seen
    # the lane delivery restriction, pinned by name: the recipient (the lead) sees the wake in the stream, a member does not, and an admin and an operator do
    wake = max(streams["admin"])  # the newest event: the lane delivery
    sees = {name: wake in seqs for name, seqs in streams.items()}
    assert sees == {
        "admin": True,
        "lead": True,
        "operator": True,
        "viewer_key": False,
        "member": False,
    }
