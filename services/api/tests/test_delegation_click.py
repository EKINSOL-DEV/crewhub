"""CL-240: a bound request is NEVER confirmed by reading words. The owner's English line ("create the agent fs-x") used to confirm a request at once; now every bound request waits for the
owner's click (a card in the chat). The real bind -> verify -> confirm / decline path, in memory."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

OWNER = OWNER_ID
OWNER_P = Principal(id=OWNER, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="ops-lead",
    kind="agent",
    display_name="ops-lead",
    via="key",
    agent_role="lead",
    key_scope="admin",
)


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in ((OWNER, "user"), ("ops-lead", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
            (OWNER, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('ops-lead', 's', 'lead', 1)"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('th1', 'ops-lead', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at) VALUES"
            " ('dm_1', 'th1', ?, '{}', 'create the agent fs-x for the team please', 'c1', ?)",
            (OWNER, now),
        )
    return db


def bind(db: Database) -> str:
    with write_tx(db, None) as tx:
        row = delegations.bind(
            tx,
            LEAD,
            OWNER,
            message_id="dm_1",
            action="agents.create",
            target_id="fs-x",
            target_name="fs-x",
            payload={
                "name": "fs-x",
                "display_name": "fs-x",
                "herdr_session": "s",
                "role": "lead",
                "external": False,
                "reader": False,
                "viewer": False,
            },
            revision=None,
        )
        return str(row["id"])


def verify(db: Database, ident: str) -> None:
    with write_tx(db, None) as tx:
        row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ident,))
        delegations.verify(tx, LEAD, OWNER, row)


def test_an_english_create_line_confirms_nothing_the_owners_click_does_and_a_decline_ends_it() -> (
    None
):
    db = world()
    ident = bind(db)  # the message names the target and says `create`: that used to be enough
    with pytest.raises(ApiError) as refused:
        verify(db, ident)
    assert refused.value.code == "confirmation_required" and refused.value.detail == {
        "delegationId": ident
    }
    assert [r["id"] for r in delegations.pending_for_owner(db, OWNER)] == [
        ident
    ]  # the card has something to show
    card = delegations.pending_for_owner(db, OWNER)[0]
    assert (card["agent"], card["action"], card["target"], card["message_id"]) == (
        "ops-lead",
        "agents.create",
        "fs-x",
        "dm_1",
    ) and "create the agent" in card["text"]

    with write_tx(db, None) as tx:
        delegations.confirm(tx, ident, OWNER_P, OWNER)  # the owner's click
    verify(db, ident)  # the same request now passes
    assert delegations.pending_for_owner(db, OWNER) == []
    # CL-412: the lead that asked is TOLD, once, by a message of `system` delivered like any chat message: the request, what it was, the same message id,
    # and that it authorises nothing; none of the payload
    told = db.query(
        "SELECT m.id, m.body_text, m.delivery_id FROM dm_messages m WHERE m.author_id = 'system' AND m.thread_id = 'th1'"
    )
    assert (
        len(told) == 1
        and ident in told[0]["body_text"]
        and "agents.create on fs-x" in told[0]["body_text"]
    )
    assert (
        "--message dm_1" in told[0]["body_text"]
        and "authorises nothing" in told[0]["body_text"]
        and 'fs-x"' not in told[0]["body_text"]
    )
    delivery = db.query_one(
        "SELECT recipient_id, reason, dm_message_id FROM deliveries WHERE id = ?",
        (told[0]["delivery_id"],),
    )
    assert (delivery["recipient_id"], delivery["reason"], delivery["dm_message_id"]) == (
        "ops-lead",
        "dm",
        told[0]["id"],
    )

    other = world()
    ident = bind(other)
    with write_tx(other, None) as tx:
        delegations.confirm(tx, ident, OWNER_P, OWNER, decline=True)
    with pytest.raises(ApiError) as declined:
        verify(other, ident)
    assert (
        declined.value.code == "delegation_invalid"
        and delegations.pending_for_owner(other, OWNER) == []
    )
    said = other.query(
        "SELECT body_text FROM dm_messages WHERE author_id = 'system'"
    )  # CL-412: a decline is told too, and says not to run it again
    assert (
        len(said) == 1
        and "declined your request" in said[0]["body_text"]
        and "Do not run it again" in said[0]["body_text"]
    )
