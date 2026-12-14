"""CL-235: the crewhub lead's door for a key digest (POST /api/agents/{name}/keys). A second key for a running agent would be a silent takeover of that identity: the crewhub lead may register the FIRST key of a
plain lead agent and nothing else. In memory, through the route's own functions."""

from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.agents import KeyRegisterRequest, register_key
from crewhub_loops.auth.authorize import require_admin_or_lead
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

CREW = Principal(
    id="crew", kind="agent", display_name="crew", via="key", agent_role="lead", key_scope="admin"
)
PLAIN = Principal(id="plain", kind="agent", display_name="plain", via="key", agent_role="lead")


def world() -> tuple[Database, SimpleNamespace]:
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
        for name in ("crew", "plain", "newlead", "g-man", "postman"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('crew', 's', 'lead', 1)"
        )
        for name in ("plain", "newlead", "g-man"):
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('postman', 's', 'router')"
        )
    state = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(owner_user_id=OWNER_ID))
    return db, state


def register(
    state: SimpleNamespace, name: str, digest: str, who: Principal = CREW
) -> dict[str, str]:
    return register_key(name, KeyRegisterRequest(digest=digest), who, None, state)  # type: ignore[arg-type]


def test_the_crewhub_lead_gets_a_first_key_for_a_plain_lead_and_nothing_else() -> None:
    db, state = world()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(chl=state)))
    assert require_admin_or_lead(CREW, request) is CREW  # type: ignore[arg-type]
    first = register(state, "newlead", "a" * 64)
    assert first == {"fingerprint": "a" * 12}
    assert (
        db.query_one(
            "SELECT agent_id, scope, last_used_at FROM agent_keys WHERE fingerprint = ?",
            ("a" * 12,),
        )
        is not None
    )
    assert (
        db.query_one(
            "SELECT 1 FROM audit_entries WHERE action = 'keys.register' AND target_id = 'newlead'"
        )
        is not None
    )
    with pytest.raises(ApiError) as second:  # a second key for a running agent: refused
        register(state, "newlead", "b" * 64)
    assert second.value.status == 409
    for target in ("g-man", "postman", "crew"):  # protected, a router, and the caller itself
        with pytest.raises(ApiError) as refused:
            register(state, target, "c" * 64)
        assert refused.value.status == 403 and refused.value.code == "not_your_team"
    assert db.query_one("SELECT count(*) AS n FROM agent_keys")["n"] == 1  # type: ignore[index]
    with (
        db.write() as conn
    ):  # the owner revoked it on purpose: the crewhub lead never gives that identity a new key
        conn.execute(
            "UPDATE agent_keys SET revoked_at = ? WHERE agent_id = 'newlead'", (now_iso(),)
        )
    with pytest.raises(ApiError) as revoked:
        register(state, "newlead", "d" * 64)
    assert revoked.value.status == 409
    with pytest.raises(ApiError) as plain:  # a plain lead does not reach the route at all
        require_admin_or_lead(PLAIN, request)  # type: ignore[arg-type]
    assert plain.value.status == 403


def test_revoking_a_key_leaves_an_audit_row_like_registering_one() -> None:
    """CL-243: `crewhub-agents revoke` revoked the key and left nothing in audit_entries. The real path, in memory: register (scope agent), revoke, and the row is there; a second revoke adds none."""
    import json

    from crewhub_loops.auth.agents import AgentKeys

    db, _ = world()
    keys = AgentKeys(db)
    fingerprint = keys.register_digest("newlead", "e" * 64)
    assert keys.revoke("newlead", fingerprint) == [fingerprint]  # the operator tool: actor `system`
    row = db.query_one(
        "SELECT actor_id, target_id, evidence FROM audit_entries WHERE action = 'keys.revoke'"
    )
    assert row is not None and row["target_id"] == "newlead" and row["actor_id"] == "system"
    assert json.loads(row["evidence"]) == {"fingerprint": fingerprint, "scope": "agent"}
    assert (
        keys.revoke("newlead", fingerprint) == []
    )  # already revoked: nothing revoked now, nothing audited
    assert (
        db.query_one("SELECT count(*) AS n FROM audit_entries WHERE action = 'keys.revoke'")["n"]
        == 1
    )  # type: ignore[index]
    again = keys.register_digest("newlead", "f" * 64)
    keys.revoke("newlead", actor_id=OWNER_ID)  # every live key, by a person (the admin route)
    assert (
        db.query_one(
            "SELECT actor_id FROM audit_entries WHERE action = 'keys.revoke' AND evidence LIKE ?",
            (f"%{again}%",),
        )["actor_id"]
        == OWNER_ID
    )  # type: ignore[index]


def test_the_builder_key_reads_its_own_principal_and_still_nothing_else() -> None:
    """CL-235: a worker is proven by `crewhub --json me` under the shared builder key: `GET /api/auth/me` is the ONE added read; every write and every other route stays 403."""
    from crewhub_loops.auth.builder import check_builder_read

    db, _ = world()

    def request(method: str, path: str) -> SimpleNamespace:
        state = SimpleNamespace(chl=SimpleNamespace(db=db))
        return SimpleNamespace(
            method=method,
            scope={"route": SimpleNamespace(path=path)},
            headers={},
            query_params=SimpleNamespace(getlist=lambda _k: []),
            path_params={},
            app=SimpleNamespace(state=state),
        )

    check_builder_read(request("GET", "/api/auth/me"), "builder")  # allowed: no raise
    for method, path in (
        ("PATCH", "/api/auth/me"),
        ("POST", "/api/tickets"),
        ("GET", "/api/agents"),
        ("GET", "/api/projects"),
    ):
        with pytest.raises(ApiError) as refused:
            check_builder_read(request(method, path), "builder")  # type: ignore[arg-type]
        assert refused.value.status == 403


def test_the_lane_row_after_a_start_is_inserted_then_updated_with_its_audit_and_the_guards() -> (
    None
):
    """CL-235: `PUT /api/agents/{name}/lane` through the route's own function, end to end (the audit write included: a missing evidence key was a 500 on prod once)."""
    from crewhub_loops.api.routers.agents import LaneUpsertRequest, put_lane
    from crewhub_loops.domain.agent_validation import agent_home

    db, state = world()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO claude_accounts (id, label, config_dir) VALUES (9, 'nine', ?)",
            (agent_home() + "/.claude-two",),
        )
    home = agent_home()

    def put(name: str, **changes: object) -> dict[str, object]:
        body = {
            "session": "s",
            "pane": "w1:p2",
            "kind": "codex",
            "model": "gpt-6.1-sol",
            "effort": "medium",
            "cwd": home + "/work",
            "account_dir": None,
            **changes,
        }
        return put_lane(name, LaneUpsertRequest(**body), CREW, state)  # type: ignore[arg-type]

    first = put("newlead")
    assert first["outcome"] == "inserted"
    second = put(
        "newlead", pane="w1:p3", effort="xhigh"
    )  # the same lane, updated: one row, the revision up
    assert (
        second["outcome"] == "updated"
        and second["laneId"] == first["laneId"]
        and second["revision"] > first["revision"]
    )  # type: ignore[operator]
    row = db.query_one(
        "SELECT pane, workspace, desired_effort, lifecycle, resume_ids FROM agent_lanes WHERE agent_id = 'newlead'"
    )
    assert row is not None and (
        row["pane"],
        row["workspace"],
        row["desired_effort"],
        row["lifecycle"],
        row["resume_ids"],
    ) == ("w1:p3", "w1", "xhigh", "fixed", "{}")
    assert (
        db.query_one("SELECT count(*) AS n FROM agent_lanes WHERE agent_id = 'newlead'")["n"] == 1
    )  # type: ignore[index]
    assert (
        db.query_one("SELECT count(*) AS n FROM audit_entries WHERE action = 'lanes.upsert'")["n"]
        == 2
    )  # type: ignore[index]
    for target in ("g-man", "crew"):  # protected, and the caller itself
        with pytest.raises(ApiError) as refused:
            put(target)
        assert refused.value.status == 403
    with pytest.raises(ApiError) as unknown:  # an account directory no claude account has
        put("plain", kind="claude", account_dir="nowhere")
    assert unknown.value.status == 409
    assert (
        put("plain", kind="claude", account_dir=".claude-two")["outcome"] == "inserted"
    )  # a known one, by its directory name
