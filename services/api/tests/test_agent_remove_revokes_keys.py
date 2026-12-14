"""CL-539: the owner's confirmed `agent.remove` revokes the agent's live keys in the SAME click and the same transaction. In memory (the app on `:memory:`, no real tool)."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import fingerprint_of, key_digest
from crewhub_loops.domain import owner_requests as engine
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.tx import Tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from test_cli_logins import OWNER, make_login

REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=REPO_CONFIG, watchdog_mode="off",
    )  # fmt: skip
    return create_app(settings)


def test_a_live_key_does_not_block_the_owners_confirmed_remove(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(app, base_url="http://localhost"):
        db = app.state.chl.db
        _, _, who = make_login(db)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )

        def agent_with_keys(name: str, live: int, dead: int = 0) -> None:
            with db.write() as conn:
                create_agent_rows(
                    Tx(conn), actor_id=OWNER, name=name, display_name=name, herdr_session="default"
                )
                for n in range(live + dead):
                    digest = key_digest(f"chl_{name}-{n}".ljust(47, "x"))
                    conn.execute(
                        "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope, made_by, revoked_at)"
                        " VALUES (?, ?, ?, ?, 'agent', ?, ?)",
                        (
                            fingerprint_of(digest),
                            name,
                            digest,
                            now_iso(),
                            OWNER,
                            None if n < live else now_iso(),
                        ),
                    )

        def confirm(name: str) -> dict:
            row = engine.submit(db, None, who, "agent.remove", {"name": name}, OWNER)
            engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
            return {"row": row, **engine.execute(db, None, who, row["id"], OWNER)}

        def live(name: str) -> int:
            return db.query_one(
                "SELECT COUNT(*) AS n FROM agent_keys WHERE agent_id = ? AND revoked_at IS NULL",
                (name,),
            )["n"]

        def audited(name: str) -> int:
            return db.query_one(
                "SELECT COUNT(*) AS n FROM audit_entries WHERE action = 'keys.revoke' AND target_id = ?",
                (name,),
            )["n"]

        # 1. two live keys (and one revoked long ago) no longer block: ONE card names the COUNT, one click removes the agent and ends the keys, one audit row per key revoked now
        agent_with_keys("solo", live=2, dead=1)
        row = engine.submit(db, None, who, "agent.remove", {"name": "solo"}, OWNER)
        card = str(row["card"])
        assert (
            "2 access keys are revoked" in card
            and "chl_" not in card
            and not any(
                fingerprint_of(key_digest(f"chl_solo-{n}".ljust(47, "x"))) in card for n in range(3)
            )
        )
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        done = engine.execute(db, None, who, row["id"], OWNER)
        assert done["removed"][0] == "agent" and not db.query_one(
            "SELECT 1 FROM agents WHERE principal_id = 'solo'"
        )
        assert live("solo") == 0 and audited("solo") == 2
        # the same number everywhere: only the 2 LIVE keys (the revoked one is not counted); each revoke row carries the approval it rests on (request and login ids)
        assert done["revokedKeys"] == 2
        rows = db.query(
            "SELECT evidence FROM audit_entries WHERE target_id = 'solo' AND action IN ('keys.revoke', 'agents.remove')"
        )
        assert len(rows) == 3 and all(
            '"requestId"' in r["evidence"] and '"loginId"' in r["evidence"] for r in rows
        )
        assert '"revokedKeys":2' in "".join(r["evidence"] for r in rows)
        assert (
            db.query_one(
                "SELECT COUNT(*) AS n FROM audit_entries WHERE action = 'agents.remove' AND target_id = 'solo'"
            )["n"]
            == 1
        )

        # 2. a failure midway (after the keys were revoked, in the same transaction) leaves the keys live, the agent there and no audit row
        agent_with_keys("keep", live=2)
        from crewhub_loops.domain import agents as agents_domain

        monkeypatch.setattr(
            agents_domain.delegations,
            "emit",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        with pytest.raises(RuntimeError):
            confirm("keep")
        monkeypatch.undo()
        assert (
            db.query_one("SELECT 1 FROM agents WHERE principal_id = 'keep'")
            and live("keep") == 2
            and audited("keep") == 0
        )

        # 3. the refusals are said BEFORE the click, nothing changes: a project it leads, a running agent, the owner's own (protected) agent
        agent_with_keys("led", live=1)
        with db.write() as conn:
            conn.execute("UPDATE projects SET lead_id = 'led' WHERE slug = 'acme-press'")
            # Create an open ticket so Acme Press cannot be archived during removal.
            now = now_iso()
            conn.execute(
                "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
                " created_at, updated_at, status_changed_at)"
                " SELECT 'tk_open', 'AP-1', id, 1, 'Open work', 'task', 'planned', ?, ?, ?, ?"
                " FROM projects WHERE slug = 'acme-press'",
                (OWNER, now, now, now),
            )
        agent_with_keys("busy", live=1)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?) ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
        lane = {
            "name": "busy",
            "session": "default",
            "pane": "w1:p1",
            "kind": "claude",
            "model": "opus",
            "effort": None,
            "cwd": "/home/tester/Work/busy",
            "where": "split",
            "accountId": 1,
        }
        lane_request = engine.submit(db, None, who, "lane.set", lane, OWNER)
        engine.decide(db, None, owner, lane_request["id"], approve=True, owner_user_id=OWNER)
        engine.execute(db, None, who, lane_request["id"], OWNER)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO lane_observations (host, session, name, pane, status, state_class, episode_seq, seq, observed_at, received_at, status_since, appeared_at, jobs_state)"
                " VALUES ('h', 'default', 'busy', 'w1:p1', 'working', 'working', 1, 1, ?, ?, ?, ?, 'unknown')",
                (now_iso(), now_iso(), now_iso(), now_iso()),
            )
        agent_with_keys(
            "hist", live=1
        )  # something points at it (it acted once): no card for an agent that cannot be removed
        with db.write() as conn:
            conn.execute(
                "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, outcome) VALUES (?, 'hist', 'keys.revoke', 'hist', '{}', 'revoked')",
                (now_iso(),),
            )
        protected = db.query_one(
            "SELECT principal_id FROM agents WHERE is_coordinator = 1 OR is_operator = 1 LIMIT 1"
        )["principal_id"]
        before = db.query_one("SELECT COUNT(*) AS n FROM owner_requests")["n"]
        for name, status in (("led", 409), ("busy", 409), ("hist", 409), (protected, 403)):
            with pytest.raises(engine.ApiError) as refused:
                engine.submit(db, None, who, "agent.remove", {"name": name}, OWNER)
            assert refused.value.status == status, name
        assert (
            db.query_one("SELECT COUNT(*) AS n FROM owner_requests")["n"] == before
        )  # no card was made
        assert (
            live("led") == 1
            and live("busy") == 1
            and db.query_one("SELECT 1 FROM agents WHERE principal_id IN ('led', 'busy')")
        )
