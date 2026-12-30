"""CL-233 step 3.0: a delivery to an agent is due although an old agent action is still open on its lane.

Until now the postman's read held a delivery while its recipient's lane had an unfinished action with an attempt (a restart
in progress). Nothing restarts through actions any more; `agent_actions` is a frozen table with no writers, and an old open
row would have held its lane's deliveries for ever. In memory: the real migrations, the real read."""

import sqlite3

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import deliveries
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated


def world(open_action: bool) -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")  # only the rows that matter, not the graph
    now = now_iso()
    with db.write() as conn:
        for pid, kind in ((OWNER_ID, "user"), ("boing", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 'persoonlijk', 'lead')"
        )
        conn.execute(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, state, created_at, updated_at)"
            " VALUES ('dl_1', 1, 'boing', 'tk_1', 'new_ticket', 'pending', ?, ?)",
            (now, now),
        )
        if open_action:
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind) VALUES ('la_boing', 'boing', 'persoonlijk', 'boing', 'codex')"
            )
            conn.execute(
                "INSERT INTO agent_actions (id, kind, lane_id, params, params_hash, expected_revision, state, requested_by,"
                f" attempt, created_at) VALUES ('aa_1', 'restart', 'la_boing', '{{}}', ?, 1, 'ambiguous', '{OWNER_ID}', 1, ?)",
                ("0" * 64, now),
            )
    return db


def due_ids(db: Database) -> list[str]:
    return [row["id"] for row in deliveries.list_deliveries(db, due=True)]


def test_a_delivery_is_due_with_or_without_an_old_open_action_on_its_lane() -> None:
    assert due_ids(world(open_action=False)) == ["dl_1"]
    with_open_action = world(open_action=True)
    open_rows = with_open_action.query_one(
        "SELECT count(*) FROM agent_actions WHERE finished_at IS NULL AND attempt >= 1"
    )[0]
    assert open_rows == 1  # the old road's row is really there (it used to hold the delivery)
    assert due_ids(with_open_action) == ["dl_1"]  # and the postman still sees the delivery
    with with_open_action.exclusive("a test world: the type of the handle") as conn:
        assert isinstance(conn, sqlite3.Connection)
