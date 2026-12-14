"""CL-268, the first-lane rule: on a database whose authority was born FRESH, the crewhub lead's admin-scope key may write the FIRST lane of its own row and of the router `postman`,
and nothing else. In memory, the real service."""

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import agents
from crewhub_loops.seed.config_loader import seed_all
from crewhub_loops.timeutil import now_iso

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"


def actor(name: str = "atlas", scope: str = "admin") -> Principal:
    return Principal(
        id=name, kind="agent", display_name=name, via="key", agent_role="lead", key_scope=scope
    )  # type: ignore[arg-type]


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    seed_all(db, GENERIC, lead_name="atlas", lead_session="s1")
    return db


def put(db: Database, who: Principal, name: str, session: str = "s1") -> dict[str, Any]:
    return agents.upsert_lane(
        db,
        None,
        actor=who,
        name=name,
        session=session,
        pane="w1:p1",
        kind="claude",
        model="opus",
        effort="medium",
        cwd=f"{HOME}/work",
        account_dir=None,
        account_id=1,
    )


def refused(db: Database, who: Principal, name: str, status: int = 403) -> None:
    with pytest.raises(ApiError) as exc:
        put(db, who, name)
    assert exc.value.status == status


def audits(db: Database) -> list[Any]:
    return list(
        db.query(
            "SELECT actor_id, action, outcome, evidence FROM audit_entries WHERE action LIKE 'lanes.%' ORDER BY id"
        )
    )


def test_the_crewhub_lead_writes_its_own_and_the_postmans_first_lane_and_no_more() -> None:
    db = world()
    me = actor()
    assert put(db, me, "atlas")["outcome"] == "inserted"
    assert put(db, me, "postman")["outcome"] == "inserted"
    rows = audits(db)
    assert [(r["actor_id"], r["action"], r["outcome"]) for r in rows] == [
        ("atlas", "lanes.first", "inserted")
    ] * 2
    evidence = [json.loads(r["evidence"]) for r in rows]
    assert [e["for"] for e in evidence] == ["self", "postman"]
    assert all(
        set(e) == {"changed", "revision", "for"} for e in evidence
    )  # nothing but the closed keys: no pane, no folder, no path
    refused(db, me, "atlas")  # a SECOND write to the same row is the owner's: 403
    refused(db, me, "postman")
    refused(db, me, "team-probe")  # another seeded agent
    with db.write() as conn:  # a router with another name
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('relay', 'agent', 'relay', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('relay', 's1', 'router')"
        )
    refused(db, me, "relay")


def test_only_the_crewhub_lead_with_an_admin_key_on_a_fresh_database_and_the_old_checks_follow() -> (
    None
):
    for scope, name in (
        ("agent", "atlas"),
        ("admin", "plain"),
    ):  # an agent-scope key; an admin key of an agent that is not the crewhub lead
        db = world()
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('plain', 'agent', 'plain', ?)",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('plain', 's1', 'lead')"
            )
        refused(db, actor(name, scope), "postman")
    db = world()
    with db.write() as conn:
        conn.execute(
            "UPDATE meta SET value = 'cutover' WHERE key = 'lanes_authority_origin'"
        )  # production's origin
    refused(db, actor(), "atlas")
    refused(db, actor(), "postman")
    with db.write() as conn:
        conn.execute(
            "DELETE FROM meta WHERE key = 'lanes_authority_origin'"
        )  # a database that is `db` from before the key existed reads as the cutover
    refused(db, actor(), "postman")
    db = world()
    with db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'postman'")
    refused(db, actor(), "postman")  # a disabled postman
    db = world()
    with db.write() as conn:
        conn.execute("UPDATE agents SET role = 'probe' WHERE principal_id = 'postman'")
    refused(
        db, actor(), "postman"
    )  # the name alone is not enough: the row must still be the router
    db = world()
    with pytest.raises(ApiError) as wrong:
        put(
            db, actor(), "postman", session="other"
        )  # the session must be the agent's own: unchanged
    assert wrong.value.status == 409
    assert audits(db) == []


def test_there_is_no_second_first_lane_even_when_the_row_is_deleted() -> None:
    """A lasting mark: the `lanes.first` audit row stays (append-only), so deleting the lane row by SQL does not reopen the door."""
    db = world()
    me = actor()
    for name in ("atlas", "postman"):
        assert put(db, me, name)["outcome"] == "inserted"
        with db.write() as conn:
            conn.execute("DELETE FROM agent_lanes WHERE agent_id = ?", (name,))
        refused(db, me, name)
        counted = db.query_one(
            "SELECT count(*) AS n FROM audit_entries WHERE action = 'lanes.first'"
            " AND json_extract(evidence, '$.for') = ?",
            ("self" if name == "atlas" else "postman",),
        )
        assert counted is not None and counted["n"] == 1
    with pytest.raises(Exception, match="audit_append_only"):  # nothing removes the mark
        with db.write() as conn:
            conn.execute("DELETE FROM audit_entries WHERE action = 'lanes.first'")
