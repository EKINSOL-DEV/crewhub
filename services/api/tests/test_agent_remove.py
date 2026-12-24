"""CL-247: `DELETE /api/agents/{name}` through the route's own function, in memory. A never-used lead with a revoked key and a lane row goes (rows, audit entry, the
agent list still reads); a live key and the lead of a project are each refused in a plain sentence with nothing changed."""

from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.agents import remove_agent
from crewhub_loops.api.routers.projects import get_project
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.domain.agents import agent_extras
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def test_remove_an_agent_takes_its_rows_and_refuses_a_live_key_and_a_project_lead() -> None:
    db = Database(":memory:")
    migrated(db)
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
        for name in ("proof", "keyed", "leader"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, desired_model, lifecycle, sort)"
            " VALUES ('ln_1', 'proof', 's', 'proof', 'codex', 'w1:p1', 'w1', ?, 'gpt-6.1-sol', 'fixed', 1)",
            (agent_home() + "/work",),
        )
        for name, revoked in (("proof", now), ("keyed", None), ("leader", now)):
            conn.execute(
                "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, revoked_at) VALUES (?, ?, ?, ?, ?)",
                (f"fp-{name}", name, name * 22, now, revoked),
            )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'leader', ?, ?)",
            (now, now),
        )
    state = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(owner_user_id=OWNER_ID))

    for name, sentence in (("keyed", "live key"), ("leader", "lead of alpha")):
        with pytest.raises(ApiError) as refused:
            remove_agent(name, OWNER, state)  # type: ignore[arg-type]
        assert refused.value.status == 409 and sentence in refused.value.message
        assert db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is not None

    done = remove_agent("proof", OWNER, state)  # type: ignore[arg-type]
    assert done["revokedKeys"] == 0 and "lane" in done["removed"]  # type: ignore[operator]
    for table, column in (
        ("agents", "principal_id"),
        ("principals", "id"),
        ("agent_lanes", "agent_id"),
        ("agent_keys", "agent_id"),
    ):
        assert db.query_one(f"SELECT 1 FROM {table} WHERE {column} = 'proof'") is None
    audit = db.query_one(
        "SELECT actor_id, outcome FROM audit_entries WHERE action = 'agents.remove' AND target_id = 'proof'"
    )
    assert audit is not None and (audit["actor_id"], audit["outcome"]) == (OWNER_ID, "removed")
    assert set(agent_extras(db, with_rights=True)) >= {
        "keyed",
        "leader",
    } and "proof" not in agent_extras(db, with_rights=True)


def test_the_cli_asks_herdr_first_and_never_removes_an_agent_that_is_listed_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-257: with stale or no probe data the server's own guard would let a running agent go; the CLI looks at herdr (read only) in the session of the lane row."""
    import importlib.util
    import sys
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "crewhub", Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    )
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    sys.modules["crewhub"] = cli
    spec.loader.exec_module(cli)
    sent: list[tuple[str, str]] = []

    def admin(_api: object, method: str, path: str, body: object = None) -> object:
        sent.append((method, path))
        return (
            {"lanes": [{"agentId": "proof", "session": "s1"}]}
            if path == "/api/lanes"
            else {"removed": ["agent"]}
        )

    monkeypatch.setattr(cli, "admin_request", admin)
    monkeypatch.setattr(cli, "AdminApi", lambda *_a, **_k: object())
    monkeypatch.setattr(cli, "admin_name", lambda: "boss")
    args = SimpleNamespace(name="proof")
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda _s, _n: {"name": "proof"})
    word, detail, _ = cli.agent_remove(args)
    assert (
        word == "in_use"
        and "running in herdr session s1" in detail
        and ("DELETE", "/api/agents/proof") not in sent
    )
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda _s, _n: None)
    assert (
        cli.agent_remove(args)[0] == "ok" and ("DELETE", "/api/agents/proof") in sent
    )  # not listed: removed
    rest = cli.paused_said({"removed": ["roles"], "removedBefore": ["agent", "lane"]})  # CL-945
    assert rest == "that finished an earlier removal, which already took away: agent, lane; "
    assert "NOT finished" in cli.paused_said({"removed": ["agent"], "unfinished": ["roles"]})
    sent.clear()

    def down(_s: str, _n: str) -> object:
        raise cli.HerdrDown

    monkeypatch.setattr(cli, "herdr_agent_entry", down)
    assert (
        cli.agent_remove(args)[0] == "ok"
    )  # herdr cannot be asked: the server's own guard decides


def test_the_lead_of_an_archived_project_is_removed_and_its_project_still_reads() -> None:
    """CL-552: an archived project is read-only, so its lead can never be handed over; only a LIVE project blocks the remove, and the sentence names only the live ones."""
    db = Database(":memory:")
    migrated(db)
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
        for name in ("gone", "both", "used"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name.title(), now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
        for pid, slug, key, lead, archived in (
            ("pr_old", "old", "OL", "gone", now),
            ("pr_arch", "arch", "AR", "both", now),
            ("pr_live", "live", "LV", "both", None),
            ("pr_used", "used", "US", "used", now),
        ):
            conn.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at, archived_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, slug, key, slug, lead, now, now, archived),
            )
        conn.execute(
            "INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'x.y', 'used', '{}')",
            (now,),
        )
    state = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(owner_user_id=OWNER_ID))

    with (
        pytest.raises(ApiError) as history
    ):  # an archived lead that also has history is still refused as before, and nothing is changed
        remove_agent("used", OWNER, state)  # type: ignore[arg-type]
    assert history.value.status == 409 and "history" in history.value.message
    assert db.query_one("SELECT 1 FROM agents WHERE principal_id = 'used'") is not None
    assert db.query_one("SELECT 1 FROM principals WHERE id = 'used'") is not None

    with pytest.raises(ApiError) as refused:
        remove_agent("both", OWNER, state)  # type: ignore[arg-type]
    assert refused.value.status == 409 and "lead of live:" in refused.value.message
    assert "arch" not in refused.value.message  # only the live project is named
    assert db.query_one("SELECT 1 FROM agents WHERE principal_id = 'both'") is not None

    remove_agent("gone", OWNER, state)  # type: ignore[arg-type]
    assert db.query_one("SELECT 1 FROM agents WHERE principal_id = 'gone'") is None
    # the archived project keeps its lead_id as history and its real read (the route's own function) still names the removed agent
    shown = get_project("old", state)  # type: ignore[arg-type]
    assert (shown.project.lead.id, shown.project.lead.display_name) == ("gone", "Gone")
