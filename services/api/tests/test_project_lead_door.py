"""CL-236: the crewhub lead, with its own admin-scope key, sets a project's lead; a plain lead's key gets a 403 and nothing else of a
project is open through that door. In memory, the real service."""

import dataclasses
import json

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import projects
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


def key(agent: str, scope: str = "admin") -> Principal:
    return Principal(
        id=agent,
        kind="agent",
        display_name=agent,
        via="key",
        agent_role="lead",
        key_scope=scope,
        key_fingerprint=f"fp-{agent}-{scope}",  # type: ignore[arg-type]
    )


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in (
            (OWNER_ID, "user"),
            ("crew", "agent"),
            ("plain", "agent"),
            ("newlead", "agent"),
            ("worker", "agent"),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
        for pid, role, crew in (
            ("crew", "lead", 1),
            ("plain", "lead", 0),
            ("newlead", "lead", 0),
            ("worker", "router", 0),
        ):
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES (?, 'acme', ?, ?)",
                (pid, role, crew),
            )
        for pid in ("crew", "plain"):
            for scope in ("admin", "agent"):
                conn.execute(
                    "INSERT INTO agent_keys (fingerprint, agent_id, digest, scope, created_at) VALUES (?, ?, ?, ?, ?)",
                    (f"fp-{pid}-{scope}", pid, f"d-{pid}-{scope}", scope, now),
                )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'plain', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_2', 'beta', 'BE', 'Beta', 'newlead', ?, ?)",
            (now, now),
        )
    return db


def set_lead(db: Database, who: Principal, lead: str, slug: str = "alpha", **more: object) -> dict:
    row = projects.update_project(
        db,
        None,
        slug,
        actor_id=who.id,
        owner_user_id=OWNER_ID,
        authorization=who,
        lead_id=lead,
        reserved=frozenset(),
        **more,
    )
    return dict(row)


def test_the_crewhub_lead_sets_a_projects_lead_and_nothing_else_opens() -> None:
    db = world()
    assert (
        set_lead(db, key("crew"), "newlead")["lead_id"] == "newlead"
    )  # newlead now leads alpha AND beta: several projects is fine
    # CL-242: the door writes its audit row, with the agent as the actor
    audit = db.query_one("SELECT * FROM audit_entries WHERE action = 'projects.lead'")
    assert audit is not None and audit["actor_id"] == "crew" and audit["target_id"] == "pr_1"
    assert audit["outcome"] == "ok"
    assert json.loads(audit["evidence"]) == {
        "projectSlug": "alpha",
        "before": "plain",
        "after": "newlead",
        "revision": 2,
    }
    with pytest.raises(ApiError) as plain:
        set_lead(db, key("plain"), "crew", "beta")  # a plain lead's key
    assert plain.value.status == 403
    with pytest.raises(ApiError) as scope:
        set_lead(db, key("crew", "agent"), "plain")  # the crewhub lead's ordinary-scope key
    assert scope.value.status == 403
    with pytest.raises(ApiError) as notlead:
        set_lead(db, key("crew"), "worker")  # the new lead must be an enabled lead agent
    assert notlead.value.status == 400
    with pytest.raises(ApiError):  # lead plus a root folder: not through this door
        set_lead(db, key("crew"), "plain", root_folder="/tmp")


def test_the_door_is_only_for_an_admin_key_without_a_message() -> None:
    """Every other agent call keeps the old road (the owner's delegation): the hook that skips it says no."""
    only_lead = {
        "lead_id": "newlead",
        "name": None,
        "key": None,
        "description": None,
        "extra_folders": None,
        "release": {},
    }
    unset = {f: projects.UNSET for f in ("herdr_session", "color", "icon", "root_folder")}

    def hook(who: Principal) -> bool:
        return projects._sets_only_the_lead({**only_lead, **unset, "authorization": who})

    assert hook(key("crew")) is True
    assert hook(key("crew", "agent")) is False  # an ordinary-scope key
    assert dataclasses.replace(key("crew"), request_message="cm_1") is not None
    assert (
        hook(dataclasses.replace(key("crew"), request_message="cm_1")) is False
    )  # a lead WITH a message: the delegation as before
    assert (
        projects._sets_only_the_lead(
            {**only_lead, **unset, "authorization": key("crew"), "name": "X"}
        )
        is False
    )
