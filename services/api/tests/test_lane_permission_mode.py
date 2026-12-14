"""CL-574 (in memory, a guard of a right): only the owner's own human session sets a lane's permission mode. An agent key, an operator agent and another admin are refused (403 `owner_only`);
the owner's write changes the lane, writes ONE `lanes.permission_mode` audit row and bumps the revision; the same value writes nothing; a stale revision and a non-claude lane are refused."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import agents
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_lane_account import OPERATOR, OTHER_TEAM, OWNER, world

ADMIN = Principal(id="other-admin", kind="user", display_name="o", via="session", role="admin")


def test_only_the_owners_own_session_sets_the_permission_mode_with_one_audit_row() -> None:
    db = world()
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('other-admin', 'user', 'o', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?), ('other-admin', 'admin', ?)",
            (now, now),
        )

    def mode(name: str = "loop-lead") -> str:
        return db.query_one("SELECT permission_mode FROM agent_lanes WHERE agent_id = ?", (name,))[
            "permission_mode"
        ]

    def audits() -> list[dict]:
        return [
            dict(r)
            for r in db.query(
                "SELECT actor_id, target_id, evidence FROM audit_entries WHERE action = 'lanes.permission_mode'"
            )
        ]

    for who in (
        OPERATOR,
        OTHER_TEAM,
        ADMIN,
    ):  # an operator agent, another team's agent key, another human admin
        with pytest.raises(ApiError) as refused:
            agents.set_lane_permission_mode(
                db,
                None,
                actor=who,
                name="loop-lead",
                mode="bypassPermissions",
                owner_user_id=OWNER_ID,
            )
        assert refused.value.status == 403 and refused.value.code == "owner_only", who.id
    assert mode() == "default" and audits() == []
    done = agents.set_lane_permission_mode(
        db,
        None,
        actor=OWNER,
        name="loop-lead",
        mode="bypassPermissions",
        owner_user_id=OWNER_ID,
        expected_revision=1,
    )
    assert done["outcome"] == "changed" and mode() == "bypassPermissions"
    assert audits() == [
        {
            "actor_id": OWNER_ID,
            "target_id": "ln_1",
            "evidence": '{"from":"default","to":"bypassPermissions","revision":2}',
        }
    ]
    again = agents.set_lane_permission_mode(
        db, None, actor=OWNER, name="loop-lead", mode="bypassPermissions", owner_user_id=OWNER_ID
    )
    assert again["outcome"] == "unchanged" and len(audits()) == 1  # the same value writes nothing
    for kwargs, status in (
        ({"mode": "yolo"}, 400),
        ({"mode": "default", "expected_revision": 1}, 409),
    ):  # an unknown value; a stale revision (it is 2 now)
        with pytest.raises(ApiError) as bad:
            agents.set_lane_permission_mode(
                db, None, actor=OWNER, name="loop-lead", owner_user_id=OWNER_ID, **kwargs
            )
        assert bad.value.status == status, kwargs
    with pytest.raises(ApiError) as codex:  # a codex lane has none of this
        agents.set_lane_permission_mode(
            db, None, actor=OWNER, name="press-lead", mode="default", owner_user_id=OWNER_ID
        )
    assert codex.value.status == 409 and mode() == "bypassPermissions" and len(audits()) == 1
