"""An admin key ends when its agent is switched off, or when another agent becomes the crewhub lead.
A trigger of the database does it, so nothing in the code would show that it stopped. In memory."""

import secrets

import pytest

from crewhub_loops.auth.agents import AgentKeys, fingerprint_of, key_digest
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.agent_admin import patch_agent, set_lead
from test_park_kept_every_writer import world


@pytest.mark.parametrize("road", ["switched off by the owner", "switched off", "another lead"])
def test_an_admin_key_ends_with_the_role(road: str) -> None:
    db, _ = world()
    digest = key_digest(secrets.token_hex(16))
    with db.write() as conn:
        conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'lead'")
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope)"
            " VALUES (?, 'lead', ?, 'now', 'admin')",
            (fingerprint_of(digest), digest),
        )
    if road == "another lead":
        owner = Principal(id="nick", kind="user", display_name="N", via="session", role="admin")
        set_lead(db, None, owner, "nick", name="lead2", revision=1)
    elif road == "switched off":
        AgentKeys(db).update_agent("lead", disabled=True, herdr_session=None)
    else:
        patch_agent(
            db, None, actor_id="nick", owner_user_id="nick", name="lead", revision=1,
            changes={"disabled": True},
        )  # fmt: skip
    assert db.query_one("SELECT revoked_at FROM agent_keys")["revoked_at"] is not None
