"""CL-314: an agent for an external bot, in memory. The mark is set at creation by the owner's human session only; postman
never claims what is made for it and the bot's own ack settles it silently; it is never a project's lead; the roads of the
crewhub lead and of a delegation are closed; an import cannot give it a lane."""

import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.auth import PatchAgentRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import (  # noqa: F401 - imported here, not inside the first test
    agent_access,
    agent_admin,
    agent_validation,
    deliveries,
    features,
)
from crewhub_loops.domain import agents as agent_service
from crewhub_loops.domain.routing import Party, route_comment, route_stalled, route_ticket_created
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
OTHER_ADMIN = Principal(
    id="other-admin", kind="user", display_name="Other admin", via="session", role="admin"
)
LEAD = Principal(
    id="crew", kind="agent", display_name="crew", via="key", agent_role="lead", key_scope="admin"
)


def make() -> tuple[Database, Any]:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for name, role in ((OWNER_ID, "admin"), ("other-admin", "admin")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES (?, ?, ?)",
                (name, role, now),
            )
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('crew', 'agent', 'crew', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('crew', 's', 'lead', 1)"
        )
    state = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(owner_user_id=OWNER_ID))
    return db, state


def make_bot(db: Database, state: Any, name: str = "grokbot", who: Principal = OWNER) -> None:
    agent_admin.create_agent(
        db,
        None,
        actor_id=who.id,
        owner_user_id=OWNER_ID,
        authorization=who,
        name=name,
        display_name="Grok bot",
        herdr_session="",
        external=True,
    )


def test_the_mark_is_set_at_creation_by_the_owner_only_and_never_changes() -> None:
    db, state = make()
    make_bot(db, state)
    row = db.query_one("SELECT external, herdr_session FROM agents WHERE principal_id = 'grokbot'")
    assert row is not None and (row["external"], row["herdr_session"]) == (1, "external:none")
    for who in (OTHER_ADMIN, LEAD):  # an admin who is not the owner; an agent
        with pytest.raises(ApiError):
            make_bot(db, state, "other", who)
    with pytest.raises(sqlite3.IntegrityError):  # and nothing else can write it
        with db.write() as conn:
            conn.execute("UPDATE agents SET external = 0 WHERE principal_id = 'grokbot'")


def test_the_patch_has_no_external_field() -> None:
    with pytest.raises(ValidationError):
        PatchAgentRequest.model_validate({"revision": 1, "external": False})


def test_nothing_for_an_external_agent_is_claimed_and_its_ack_settles_it_silently() -> None:
    db, state = make()
    make_bot(db, state)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'crew', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
            " created_at, updated_at, status_changed_at)"
            f" VALUES ('tk_1', 'AL-1', 'pr_1', 1, 'T', 'task', 'planned', '{OWNER_ID}', ?, ?, ?)",
            (now, now, now),
        )
        conn.execute(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'ticket.created', '{OWNER_ID}', '{{}}')",
            (now,),
        )
        conn.execute(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, created_at, updated_at)"
            " VALUES ('dl_1', 1, 'grokbot', 'tk_1', 'new_ticket', ?, ?)",
            (now, now),
        )
    assert deliveries.list_deliveries(db, due=True, transport=True) == []
    assert deliveries.claim(db, None, actor_id="postman", public_url="http://x") is None  # type: ignore[call-arg]
    assert deliveries.queue(db, "grokbot")[0][0]["id"] == "dl_1"  # the bot reads it in its queue
    deliveries.mark_seen(db, "dl_1", "grokbot")
    row = db.query_one(
        "SELECT state, last_error, gman_notified_at FROM deliveries WHERE id = 'dl_1'"
    )
    assert row is not None and (row["state"], row["last_error"]) == ("forwarded", "picked_up")
    assert row["gman_notified_at"] is None
    assert db.query_one("SELECT 1 FROM notifications") is None


def test_it_is_never_a_projects_lead_and_has_no_lane() -> None:
    db, state = make()
    make_bot(db, state)
    now = now_iso()
    with pytest.raises(sqlite3.IntegrityError):
        with db.write() as conn:
            conn.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
                " VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'grokbot', ?, ?)",
                (now, now),
            )
    with pytest.raises(ApiError) as refused:
        agent_service.require_has_a_lane(db, "grokbot")
    assert refused.value.status == 409 and "no lane" in refused.value.message
    with pytest.raises(sqlite3.IntegrityError):
        with db.write() as conn:
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd,"
                " desired_model, lifecycle, sort) VALUES ('ln_1', 'grokbot', 's', 'grokbot', 'codex',"
                " 'w1:p1', 'w1', '/h', 'm', 'fixed', 1)"
            )


def test_the_crewhub_leads_roads_and_the_key_road_are_closed() -> None:
    db, state = make()
    make_bot(db, state)
    digest = "a" * 64
    with db.write() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
    with pytest.raises(ApiError) as key:
        agent_service.register_first_key(db, None, actor_id="crew", name="grokbot", digest=digest)
    assert key.value.status == 403
    with pytest.raises(ApiError) as gone:
        agent_service.remove_agent(db, None, actor=LEAD, name="grokbot")
    assert gone.value.status == 403


def test_routing_skips_an_external_agent_as_a_lead_and_for_a_stall_nudge() -> None:
    user = Party(OWNER_ID, "user")
    bot = Party("grokbot", "agent", "lead", external=True)
    assert route_ticket_created(actor=user, assignee=None, lead=bot) == []
    assert route_comment(actor=user, assignee=None, lead=bot) == []
    assert route_stalled(bot) == []
    assert [r.reason for r in route_ticket_created(actor=user, assignee=bot, lead=None)] == [
        "new_ticket"
    ]  # a ticket given to it still reaches its queue


def test_a_delivery_nobody_picked_up_ends_obsolete_after_the_term_with_no_notification() -> None:
    from datetime import timedelta

    from crewhub_loops.timeutil import to_iso, utcnow

    db, state = make()
    make_bot(db, state)
    now = utcnow()
    old, fresh = to_iso(now - timedelta(seconds=deliveries.EXTERNAL_SWEEP_AFTER_S + 5)), to_iso(now)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'crew', ?, ?)",
            (fresh, fresh),
        )
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
            " created_at, updated_at, status_changed_at)"
            f" VALUES ('tk_1', 'AL-1', 'pr_1', 1, 'T', 'task', 'planned', '{OWNER_ID}', ?, ?, ?)",
            (fresh, fresh, fresh),
        )
        conn.execute(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'ticket.created', '{OWNER_ID}', '{{}}')",
            (fresh,),
        )
        conn.execute(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'ticket.created', '{OWNER_ID}', '{{}}')",
            (fresh,),
        )
        for seq, ident, made in ((1, "dl_old", old), (2, "dl_new", fresh)):
            conn.execute(
                "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, created_at, updated_at)"
                " VALUES (?, ?, 'grokbot', 'tk_1', 'new_ticket', ?, ?)",
                (ident, seq, made, made),
            )
    deliveries.sweep(db, None, now)
    states = {r["id"]: r["state"] for r in db.query("SELECT id, state FROM deliveries")}
    assert states == {"dl_old": "obsolete", "dl_new": "pending"}
    assert db.query_one("SELECT 1 FROM notifications") is None


def test_the_host_tool_cannot_register_a_key_for_it_but_the_web_road_can() -> None:
    from crewhub_loops.auth.agents import AgentKeyError, AgentKeys

    db, state = make()
    make_bot(db, state)
    keys = AgentKeys(db)
    for call in (
        lambda: keys.register_digest("grokbot", "a" * 64),
        lambda: keys.register("grokbot", "chl_" + "A" * 43),
    ):
        with pytest.raises(AgentKeyError, match="made by the owner in the web"):
            call()
    assert keys.register_digest("grokbot", "b" * 64, human_session=True)  # the route's own road


def test_the_triggers_lock_a_rollback_out_of_roles_successors_and_admin_keys() -> None:
    db, state = make()
    make_bot(db, state)
    make_bot(db, state, "second")
    for sql in (
        "UPDATE agents SET is_operator = 1 WHERE principal_id = 'grokbot'",
        "UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'grokbot'",
        "UPDATE agents SET successor_id = 'second' WHERE principal_id = 'grokbot'",
        "UPDATE agents SET successor_id = 'grokbot' WHERE principal_id = 'crew'",
        "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope)"
        " VALUES ('f1', 'grokbot', '" + "c" * 64 + "', 'now', 'admin')",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            with db.write() as conn:
                conn.execute(sql)
    with db.write() as conn:  # an ordinary agent key is fine
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope)"
            " VALUES ('f2', 'grokbot', '" + "d" * 64 + "', 'now', 'agent')"
        )


def test_a_delegated_revoke_of_its_right_and_a_terminal_removal_are_refused() -> None:
    from crewhub_loops.domain import owner_requests, rights
    from crewhub_loops.domain.tx import write_tx

    db, state = make()
    make_bot(db, state)
    with db.write() as conn:
        conn.execute(
            'INSERT INTO agent_rights (id, agent_id, "right", granted_by, granted_at)'
            f" VALUES ('rt_1', 'grokbot', 'project_admin', '{OWNER_ID}', 'now')"
        )
    with pytest.raises(ApiError) as revoke:
        rights.revoke_right(
            db, None, "rt_1", actor_id="crew", owner_user_id=OWNER_ID, authorization=LEAD
        )
    assert revoke.value.status == 403 and "delegation" in revoke.value.message
    with pytest.raises(ApiError) as removal:
        with write_tx(db, None) as tx:
            owner_requests._refuse_external_removal(tx, "grokbot")
    assert "removed by the owner in the web" in removal.value.message


def test_a_handoff_recipient_may_be_external_but_a_project_lead_may_not() -> None:
    from crewhub_loops.domain.common import require_lead_agent

    db, state = make()
    make_bot(db, state)
    require_lead_agent(db, "grokbot", "recipientId", project_lead=False)
    with pytest.raises(ApiError) as lead:
        require_lead_agent(db, "grokbot")
    assert lead.value.detail["reason"] == "external"  # type: ignore[index]


def test_the_claim_refuses_an_external_recipient_itself_and_disabling_ends_what_waits() -> None:
    db, state = make()
    make_bot(db, state)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'crew', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
            " created_at, updated_at, status_changed_at)"
            f" VALUES ('tk_1', 'AL-1', 'pr_1', 1, 'T', 'task', 'planned', '{OWNER_ID}', ?, ?, ?)",
            (now, now, now),
        )
        conn.execute(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'ticket.created', '{OWNER_ID}', '{{}}')",
            (now,),
        )
        conn.execute(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, created_at, updated_at)"
            " VALUES ('dl_1', 1, 'grokbot', 'tk_1', 'new_ticket', ?, ?)",
            (now, now),
        )
    row = db.query_one("SELECT * FROM deliveries WHERE id = 'dl_1'")
    served = iter([[row], []])
    real = deliveries.list_deliveries
    deliveries.list_deliveries = lambda *a, **k: next(served)  # type: ignore[assignment]
    try:  # a row for an external recipient that reached the claim anyway
        assert deliveries.claim(db, None, actor_id="postman", public_url="http://x") is None  # type: ignore[call-arg]
    finally:
        deliveries.list_deliveries = real  # type: ignore[assignment]
    assert (
        db.query_one("SELECT state, attempt_id FROM deliveries WHERE id = 'dl_1'")["attempt_id"]
        is None
    )  # type: ignore[index]
    agent_admin.patch_agent(
        db,
        None,
        actor_id=OWNER_ID,
        owner_user_id=OWNER_ID,
        name="grokbot",
        revision=1,
        changes={"disabled": True},
        authorization=OWNER,
    )
    done = db.query_one("SELECT state FROM deliveries WHERE id = 'dl_1'")
    assert done is not None and done["state"] == "obsolete"
    assert db.query_one("SELECT 1 FROM notifications") is None
