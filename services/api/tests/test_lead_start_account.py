"""CL-235: a restarted claude lead comes back on ITS account: the lead-start request the host reads carries the account's config directory (from the lane's desired account), never claude's default."""

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import lead_starts
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


def test_the_lead_start_request_carries_the_lanes_account_directory_for_claude_only() -> None:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'N', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES ('hs_TEST', 'test', 1, ?)",
            (now,),
        )  # CL-768: THE local host, with a live key
        conn.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES ('fp-t', 'hs_TEST', 'digest-t', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO claude_accounts (id, label, config_dir) VALUES (9, 'two', '/home/tester/.claude-nine')"
        )
        for name, kind, account in (("loop-lead", "claude", 9), ("cx-lead", "codex", None)):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, cwd, desired_model, desired_effort, desired_account)"
                " VALUES (?, ?, 's', ?, ?, 'w1:p1', '/home/tester/x', 'm', 'low', ?)",
                ("la_" + name, name, name, kind, account),
            )
    lead_starts.request_start(db, "loop-lead", OWNER_ID)
    lead_starts.request_start(db, "cx-lead", OWNER_ID)
    got = {r["agent"]: r["lane"] for r in lead_starts.open_for_host(db, "hs_TEST")}
    assert got["loop-lead"]["claude_config_dir"] == "/home/tester/.claude-nine"
    assert got["cx-lead"]["claude_config_dir"] is None
