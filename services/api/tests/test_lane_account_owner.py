"""CL-569 (in memory): the OWNER sets the account of any claude lane (the postman's, a builder's) with the same `lanes.account` audit row; an operator agent keeps the old rule (a lead's or an
operator's lane only) and is refused for the postman; another admin is not the owner; a non-claude lane is refused; the route passes the owner (the one person of CHL_OWNER_USER_ID)."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import agents
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_lane_account import OPERATOR, OWNER, world

ADMIN = Principal(id="other-admin", kind="user", display_name="o", via="session", role="admin")


def test_the_owner_sets_the_account_of_the_postman_and_a_builder_and_nobody_else_gets_that_widening() -> (
    None
):
    db = world()
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('other-admin', 'user', 'o', ?), ('postman', 'agent', 'p', ?), ('cw-b1', 'agent', 'b', ?), ('cr-codex', 'agent', 'c', ?)",
            (now, now, now, now),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?), ('other-admin', 'admin', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('postman', 's', 'probe'), ('cw-b1', 's', 'router'), ('cr-codex', 's', 'router')"
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd, desired_account, placement, lifecycle, sort) VALUES"
            " ('ln_p', 'postman', 's', 'postman', 'claude', '/home/x', 1, 'split', 'fixed', 3),"
            " ('ln_b', 'cw-b1', 's', 'cw-b1', 'claude', '/home/x', 1, 'split', 'fixed', 4),"
            " ('ln_c', 'cr-codex', 's', 'cr-codex', 'codex', '/home/x', NULL, 'split', 'fixed', 5)"
        )

    def account(name: str) -> object:
        return db.query_one("SELECT desired_account FROM agent_lanes WHERE agent_id = ?", (name,))[
            "desired_account"
        ]

    def audits() -> list[dict]:
        return [
            dict(r)
            for r in db.query(
                "SELECT actor_id, target_id, evidence FROM audit_entries WHERE action = 'lanes.account' ORDER BY id"
            )
        ]

    # the owner: the postman's and a builder's lane, each with its audit row (who, which lane, from which account to which)
    for name, lane in (("postman", "ln_p"), ("cw-b1", "ln_b")):
        done = agents.set_lane_account(
            db, None, actor=OWNER, name=name, account_id=2, owner_user_id=OWNER_ID
        )
        assert done["outcome"] == "changed" and account(name) == 2, name
        assert {
            "actor_id": OWNER_ID,
            "target_id": lane,
            "evidence": '{"from":1,"to":2,"revision":2}',
        } in audits(), name
    again = agents.set_lane_account(
        db, None, actor=OWNER, name="postman", account_id=2, owner_user_id=OWNER_ID
    )
    assert (
        again["outcome"] == "unchanged" and len(audits()) == 2
    )  # the account it already has: nothing written
    # an operator agent keeps today's rule: not the postman, not a builder; another human admin is not the owner; the owner's id unknown to the call widens nothing
    for who, owner_id in (
        (OPERATOR, OWNER_ID),
        (ADMIN, OWNER_ID),
        (OWNER, None),
        (OWNER, "somebody-else"),
    ):
        for name in ("postman", "cw-b1"):
            with pytest.raises(ApiError) as refused:
                agents.set_lane_account(
                    db, None, actor=who, name=name, account_id=1, owner_user_id=owner_id
                )
            assert refused.value.status == 403, (who.id, name, owner_id)
    assert account("postman") == 2 and account("cw-b1") == 2 and len(audits()) == 2
    # everything else is unchanged for the owner: a non-claude lane, an unknown account, an agent without a lane, files authority
    with pytest.raises(ApiError) as codex:
        agents.set_lane_account(
            db, None, actor=OWNER, name="cr-codex", account_id=1, owner_user_id=OWNER_ID
        )
    assert codex.value.status == 409 and "claude lane" in codex.value.message
    with pytest.raises(ApiError) as unknown:
        agents.set_lane_account(
            db, None, actor=OWNER, name="postman", account_id=99, owner_user_id=OWNER_ID
        )
    assert unknown.value.status == 409
    with db.write() as conn:
        conn.execute("UPDATE meta SET value = 'files' WHERE key = 'lanes_authority'")
    with pytest.raises(ApiError) as files:
        agents.set_lane_account(
            db, None, actor=OWNER, name="postman", account_id=1, owner_user_id=OWNER_ID
        )
    assert files.value.code == "authority_files"
    # an operator still sets a lead's lane (the old road is unchanged)
    with db.write() as conn:
        conn.execute("UPDATE meta SET value = 'db' WHERE key = 'lanes_authority'")
    assert (
        agents.set_lane_account(db, None, actor=OPERATOR, name="loop-lead", account_id=2)["outcome"]
        == "changed"
    )


def test_the_route_tells_the_domain_who_the_owner_is() -> None:
    """The route passes `settings.owner_user_id`: the owner's PUT on the postman's lane works, another admin's is 403."""
    import tempfile
    from pathlib import Path

    from fastapi.testclient import TestClient

    from crewhub_loops.api.main import create_app
    from crewhub_loops.auth.deps import current_principal
    from crewhub_loops.settings import Settings

    tmp = Path(tempfile.mkdtemp())
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as client:
        db = client.app.state.chl.db  # type: ignore[attr-defined]
        now = now_iso()
        with db.write() as conn:
            conn.execute(
                f"INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'n', ?), ('other-admin', 'user', 'o', ?), ('postman', 'agent', 'p', ?)",
                (now, now, now),
            )
            conn.execute(
                f"INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?), ('other-admin', 'admin', ?)",
                (now, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO agents (principal_id, herdr_session, role) VALUES ('postman', 's', 'probe')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)",
                (now,),
            )
            conn.execute("DELETE FROM agent_lanes WHERE agent_id = 'postman'")
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd, desired_account, placement, lifecycle, sort) VALUES ('ln_p', 'postman', 's', 'postman', 'claude', '/home/x', 1, 'split', 'fixed', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO claude_accounts (id, label, config_dir) VALUES (2, 'two', '/home/x/.claude-two')"
            )
        overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
        overrides[current_principal] = lambda: ADMIN
        assert (
            client.put("/api/agents/postman/lane/account", json={"accountId": 2}).status_code == 403
        )
        overrides[current_principal] = lambda: OWNER
        change = {"accountId": 2, "revision": 1}
        done = client.put("/api/agents/postman/lane/account", json=change)
        assert done.status_code == 200 and done.json()["outcome"] == "changed"
