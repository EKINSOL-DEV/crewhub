"""CL-610.12: a lane whose session name looks like a key is still cleared when the host's listing no longer has
its pane. The audit refuses a key-shaped string, and that used to roll back the whole batch (the lane-watch then
dropped it and every later sweep failed the same way): the identifier stays whole, the audit entry says it was
key-shaped. In memory."""

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import lanes
from crewhub_loops.domain.agent_validation import key_like
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso


def test_a_lane_with_a_key_shaped_session_name_is_cleared_and_audited() -> None:
    for prefix in TOKEN_PREFIXES.values():
        db = Database(":memory:")
        migrate(db.conn)
        session = prefix + "abcdefgh"
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('lane-watch', 'agent', 'lane-watch', ?)",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO hosts (id, label, created_at) VALUES ('h1', 'lab', ?)", (now_iso(),)
            )
            conn.execute(
                "INSERT INTO agent_lanes (id, session, name, kind, pane, host_id) VALUES ('l1', ?, 'boing', 'codex', 'w1:p1', 'h1')",
                (session,),
            )
        with write_tx(db, None) as tx:
            lanes._clear_gone_pane(
                tx, "h1", session, "boing", "w1:p1", "lane-watch"
            )  # CL-714: the computer's id
        row = db.query_one("SELECT session, pane FROM agent_lanes WHERE id = 'l1'")
        assert (
            row["session"] == session and row["pane"] is None
        )  # whole in the lane; the pane is cleared
        entry = db.query_one("SELECT evidence FROM audit_entries WHERE action = 'lanes.pane_gone'")
        shaped = key_like(
            session
        )  # the audit's own rule: today three prefixes, all four once it reads the table
        assert (lanes.KEY_SHAPED in entry["evidence"]) is shaped
        assert (session in entry["evidence"]) is (not shaped)
