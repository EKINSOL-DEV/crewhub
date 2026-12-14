"""CL-554 (in memory): an agent's OWN start rows (its `lead_start_requests` rows, whose two first-key columns are the first-key registration, and its lane row) are not history for a remove: they go in the
same transaction. Any other row that points at the agent still refuses with the history sentence and nothing is deleted; a request ANOTHER principal made (`requested_by`) stays history."""

from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.agents import remove_agent
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def test_a_leads_own_start_rows_go_with_it_and_any_other_history_refuses_and_deletes_nothing() -> (
    None
):
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        for number, name in enumerate(("wiz", "talker", "asker", "target"), 1):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
            conn.execute(
                "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, revoked_at) VALUES (?, ?, ?, ?, ?)",
                (f"fp-{name}", name, name * 22, now, now),
            )
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, desired_model, lifecycle, sort)"
                " VALUES (?, ?, 's', ?, 'codex', ?, 'w1', ?, 'gpt-6.1-sol', 'fixed', ?)",
                (f"ln_{name}", name, name, f"w1:p{number}", agent_home() + "/work", number),
            )
        for name in (
            "wiz",
            "talker",
            "target",
        ):  # the wizard click: a request with its first-key registration
            conn.execute(
                "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at, answered_at, answer, first_key_until, first_key_used_at)"
                f" VALUES (?, ?, '{OWNER_ID}', ?, ?, 'ok', ?, ?)",
                (f"ls_{name}", name, now, now, now, now),
            )
        # ANOTHER principal's request that names `asker` only as the requester: history of `asker`
        conn.execute(
            "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at, answered_at, answer) VALUES ('ls_by_asker', 'target', 'asker', ?, ?, 'ok')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'x.y', 'talker', '{}')",
            (now,),
        )
    state = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(owner_user_id=OWNER_ID))

    def rows(name: str) -> dict[str, int]:
        count = lambda sql: db.query_one(sql, (name,))["n"]  # noqa: E731
        return {
            "agent": count("SELECT COUNT(*) AS n FROM agents WHERE principal_id = ?"),
            "requests": count("SELECT COUNT(*) AS n FROM lead_start_requests WHERE agent_id = ?"),
            "lane": count("SELECT COUNT(*) AS n FROM agent_lanes WHERE agent_id = ?"),
            "principal": count("SELECT COUNT(*) AS n FROM principals WHERE id = ?"),
        }

    # only its own start rows: removed, and the rows are gone (the principal too: nothing points at it any more)
    assert rows("wiz") == {"agent": 1, "requests": 1, "lane": 1, "principal": 1}
    done = remove_agent("wiz", OWNER, state)  # type: ignore[arg-type]
    assert "start requests" in done["removed"] and "lane" in done["removed"]  # type: ignore[operator]
    assert rows("wiz") == {"agent": 0, "requests": 0, "lane": 0, "principal": 0}
    # one more row of history (an event it caused): refused with today's sentence, NOTHING deleted (not even its own start rows)
    before = rows("talker")
    with pytest.raises(ApiError) as refused:
        remove_agent("talker", OWNER, state)  # type: ignore[arg-type]
    assert refused.value.status == 409 and "history" in refused.value.message
    assert rows("talker") == before == {"agent": 1, "requests": 1, "lane": 1, "principal": 1}
    # a request another principal made that names this agent (requested_by) keeps the refusal, and the request stays
    with pytest.raises(ApiError) as named:
        remove_agent("asker", OWNER, state)  # type: ignore[arg-type]
    assert named.value.status == 409 and "history" in named.value.message
    assert (
        db.query_one("SELECT 1 FROM lead_start_requests WHERE id = 'ls_by_asker'") is not None
        and rows("asker")["agent"] == 1
    )
