"""Prod bug of 7/10 (CL-235): the first delegation consumed through the CLI wrote its system line into the owner's chat with
the lead as a BARE document (no `{"v", "profile", "doc"}` envelope) and every read of that thread was a 500 (`KeyError: 'doc'`).
In memory: the real `delegations.system_line`, then the real reader; and a row stored the old way stays readable."""

import json

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import delegations, dm
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


def test_the_thread_is_readable_after_a_consumed_delegation_and_with_an_old_bare_line() -> None:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in ((OWNER_ID, "user"), ("ops-lead", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        if conn.execute("SELECT 1 FROM principals WHERE id = 'system'").fetchone() is None:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('system', 'system', 'system', ?)",
                (now,),
            )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('ops-lead', 'acme-ops', 'lead')"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('dt_1', 'ops-lead', ?, ?)",
            (now, now),
        )
        asked = {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": []}}
        conn.execute(
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
            f" VALUES ('dm_ask', 'dt_1', '{OWNER_ID}', ?, 'Create the lead x', 'c1', ?)",
            (json.dumps(asked), now),
        )
        bare = {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "old"}]}],
        }
        conn.execute(  # a line stored before the fix: the bare document
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
            " VALUES ('dm_old', 'dt_1', 'system', ?, 'old', 'c2', ?)",
            (json.dumps(bare), now),
        )
    grant = delegations.VerifiedDelegation("dg_1", "ops-lead", OWNER_ID, "dm_ask", "h", 1)
    with write_tx(db, None) as tx:
        delegations.system_line(tx, grant, "agents.create", "x")
    rows = db.query("SELECT * FROM dm_messages WHERE thread_id = 'dt_1' ORDER BY rowid")
    out = [dm.message_out(db, row) for row in rows]
    assert [m["author"]["id"] for m in out] == [OWNER_ID, "system", "system"]
    assert all("doc" in m["body"] for m in out)
    assert out[1]["bodyMarkdown"].strip() == "old"
    assert "did agents.create on x" in out[2]["bodyMarkdown"]
    stored = json.loads(rows[2]["body"])
    assert set(stored) == {"v", "profile", "doc"}  # what is written now is the envelope
