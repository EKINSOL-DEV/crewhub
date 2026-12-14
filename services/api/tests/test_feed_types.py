"""CL-654 step 2: the dashboard feed NAMES its rows (`contracts/events.py` FEED_TYPES). A type that is not listed there is not a feed row, whatever else the log holds."""

import json

import pytest

from crewhub_loops.contracts.events import EVENT_TYPES, FEED_TYPES
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import activity
from crewhub_loops.domain.activity import REPORT_ROWS, list_activity
from owner_id import OWNER_ID

TS = "2026-01-01T00:00:00.000Z"


def test_a_type_that_is_not_in_feed_types_is_not_a_feed_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Database(":memory:")
    migrate(db.conn)
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'n', ?), ('boss', 'agent', 'b', ?)",
            (TS, TS),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (TS,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boss', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('dt1', 'boss', ?, ?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_X', 'acme-map', 'AM', 'Acme Map', 'boss', ?, ?)",
            (TS, TS),
        )
        for kind in (
            *EVENT_TYPES,
            "future.thing",
        ):  # one event of every type the contract knows, and one it does not
            payload = {"threadId": "dt1"} if kind.startswith(("dm.", "delivery.")) else {}
            project = "pr_X" if kind.startswith(("ticket.", "comment.", "report.")) else None
            conn.execute(
                f"INSERT INTO events (ts, type, project_id, actor_id, payload) VALUES (?, ?, ?, '{OWNER_ID}', ?)",
                (TS, kind, project, json.dumps(payload)),
            )

    def shown() -> set[str]:
        return {row["type"] for row in list_activity(db, limit=100, viewer_id=OWNER_ID)[0]}

    rows = shown()
    # the owner reads exactly the named rows (a report row also needs a live report: CL-498's own rule, so those two are not in a database without one)
    assert rows == FEED_TYPES - set(REPORT_ROWS)
    # and these known types, plumbing and audit, are not feed rows (named here, not derived: the list must not move with FEED_TYPES)
    plumbing = {
        "delivery.created",
        "lane.alert",
        "host.reported",
        "project.created",
        "milestone.created",
        "ticket.progress",
        "agent.created",
    }
    assert not rows & plumbing
    assert "future.thing" not in rows  # a type nobody knows or listed is not one either
    # the feed filters on FEED_TYPES itself: take a row out of the set and it is gone, whatever else the log holds
    monkeypatch.setattr(activity, "FEED_TYPES", FEED_TYPES - {"ticket.created"})
    assert shown() == rows - {"ticket.created"}
