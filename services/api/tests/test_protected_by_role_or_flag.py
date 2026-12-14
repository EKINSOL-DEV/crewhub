"""CL-491.2 (PR-2c): an agent is protected (a delegated write that targets it needs the owner's ticket and click) by its ROLE (the crewhub
lead, the coordinator) or by the owner's FLAG `agents.protected` (migration 112), not only by a name; a plain lead stays unprotected. In memory."""

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import delegations
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso

AGENTS = {  # name: the columns set on the agent row
    "lead-plain": "",
    "lead-coord": "is_coordinator = 1",
    "lead-flagged": "protected = 1",
    "lead-crew": "is_crewhub_lead = 1",
}


@pytest.fixture
def db() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    with db.write() as conn:
        for name, flags in AGENTS.items():
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES (?, 'agent', ?, ?)",
                (name, name, now_iso()),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
            if flags:
                conn.execute(f"UPDATE agents SET {flags} WHERE principal_id = ?", (name,))  # noqa: S608
    return db


def test_an_agent_is_protected_by_its_role_or_the_owners_flag_and_a_plain_lead_is_not(
    db: Database,
) -> None:
    protected = {name for name in AGENTS if delegations.is_protected(Tx(db.conn), name)}
    assert protected == {"lead-coord", "lead-flagged", "lead-crew"}
