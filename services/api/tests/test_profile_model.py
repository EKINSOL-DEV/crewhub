"""CL-605 (in memory, no app): a human admin sets a role profile's model and effort through `set_profile_model`, the one write road of a profile. Refused, each writing nothing: an agent key (the crewhub
lead's admin key and an operator agent included), a signed-in member, a disabled admin, an unknown profile, a stale revision, an opencode effort. The admin's change is one `profiles.model` audit row,
touches only model, effort and revision of that profile and no lane, the same values write nothing, and the next export's MODELS.md roles table shows the new model."""

import sqlite3
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agents, export
from crewhub_loops.domain.models import read_models
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

ROOT = Path(__file__).resolve().parents[3]
MODELS = read_models(ROOT / "config")

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
ADMIN = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
GONE = Principal(
    id="gus", kind="user", display_name="Gus", via="session", role="admin"
)  # disabled row
MEMBER = Principal(id="mia", kind="user", display_name="Mia", via="session", role="member")
LEAD_KEY = Principal(  # the crewhub lead's admin-scope key
    id="loop-lead", kind="agent", display_name="loop-lead", via="key", agent_role="lead",
    key_scope="admin", operator=True,
)  # fmt: skip
OPERATOR = Principal(
    id="ops-lead",
    kind="agent",
    display_name="ops-lead",
    via="key",
    agent_role="probe",
    operator=True,
)


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        for who, kind in (
            (OWNER_ID, "user"), ("ada", "user"), ("gus", "user"), ("mia", "user"),
            ("loop-lead", "agent"), ("ops-lead", "agent"),
        ):  # fmt: skip
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (who, kind, who, now),
            )
        for who, role, disabled in (
            (OWNER_ID, "admin", 0), ("ada", "admin", 0), ("gus", "admin", 1), ("mia", "member", 0),
        ):  # fmt: skip
            conn.execute(
                "INSERT INTO users (principal_id, role, disabled, updated_at) VALUES (?, ?, ?, ?)",
                (who, role, disabled, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_operator) VALUES"
            " ('loop-lead', 's', 'lead', 1), ('ops-lead', 's', 'probe', 1)"
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agent_profiles (id, key, variant, label, kind, model, effort, sort) VALUES"
            " ('pf_1', 'builders', '', 'Builders', 'claude', 'claude-opus-5-5', 'medium', 1),"
            " ('pf_2', 'scouts', '', 'Scouts', 'opencode', 'some/model', NULL, 2)"
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd, desired_model,"
            " desired_effort, profile_id, placement, lifecycle, sort) VALUES ('ln_1', 'loop-lead',"
            " 's', 'loop-lead', 'claude', '/home/x', 'claude-opus-5-5', 'medium', 'pf_1', 'split',"
            " 'fixed', 1)"
        )
    return db


def rows(db: Database, sql: str) -> list[dict[str, object]]:
    return [dict(r) for r in db.query(sql)]


def put(db: Database, actor: Principal, model: str, effort: str | None, *, pid: str = "pf_1",
        revision: int = 1) -> dict[str, object]:  # fmt: skip
    return agents.set_profile_model(
        db, None, actor=actor, profile_id=pid, model=model, effort=effort, revision=revision,
        models=MODELS,
    )  # fmt: skip


def refused(
    db: Database, actor: Principal, model: str, effort: str | None, **kw: object
) -> ApiError:
    with pytest.raises(ApiError) as caught:
        put(db, actor, model, effort, **kw)  # type: ignore[arg-type]
    return caught.value


def test_only_a_human_admin_sets_a_roles_model_and_every_refusal_writes_nothing() -> None:
    db = world()
    profiles = rows(db, "SELECT * FROM agent_profiles ORDER BY id")
    lanes = rows(db, "SELECT * FROM agent_lanes")
    for actor in (LEAD_KEY, OPERATOR, MEMBER, GONE):
        assert refused(db, actor, "claude-fable-5-1", "high").code == "not_your_team"
    assert refused(db, ADMIN, "claude-fable-5-1", "high", pid="pf_9").status == 404
    assert refused(db, ADMIN, "claude-fable-5-1", "high", revision=7).code == "request_stale"
    assert refused(db, ADMIN, "not a model!", "high").status == 400
    assert refused(db, ADMIN, "some/other", "high", pid="pf_2").status == 400  # opencode: no effort
    assert rows(db, "SELECT * FROM agent_profiles ORDER BY id") == profiles
    assert not rows(db, "SELECT 1 FROM audit_entries WHERE action = 'profiles.model'")

    done = put(db, ADMIN, "claude-fable-5-1", "high")
    assert done == {"profileId": "pf_1", "outcome": "changed", "revision": 2}
    after = rows(db, "SELECT * FROM agent_profiles ORDER BY id")
    assert (after[0]["model"], after[0]["effort"], after[0]["revision"]) == (
        "claude-fable-5-1",
        "high",
        2,
    )
    moved = ("model", "effort", "revision")
    assert {k: v for k, v in after[0].items() if k not in moved} == {
        k: v for k, v in profiles[0].items() if k not in moved
    } and after[1] == profiles[1], "nothing else of the profiles moved"
    assert rows(db, "SELECT * FROM agent_lanes") == lanes, "a running lane keeps its own model"
    audits = rows(
        db,
        "SELECT actor_id, target_id, evidence FROM audit_entries WHERE action = 'profiles.model'",
    )
    assert len(audits) == 1 and audits[0]["actor_id"] == "ada" and audits[0]["target_id"] == "pf_1"
    assert audits[0]["evidence"] == (
        '{"from":"claude-opus-5-5","fromEffort":"medium","to":"claude-fable-5-1","toEffort":"high",'
        '"revision":2,"role":"builders","kind":"claude"}'
    )
    assert put(db, ADMIN, "claude-fable-5-1", "high", revision=2)["outcome"] == "unchanged"
    assert put(db, OWNER, "other/model", None, pid="pf_2")["outcome"] == "changed"
    assert len(rows(db, "SELECT 1 FROM audit_entries WHERE action = 'profiles.model'")) == 2

    text, problems, changed = export.render_models_md(
        "", export.load(db, now_iso()), set(), now_iso()
    )
    assert not problems and "roles" in changed
    assert (
        "| Builders |  | claude-fable-5-1 | high |" in text
        and "| Scouts |  | other/model | n/a |" in text
    )


def test_a_new_first_model_in_the_list_changes_no_role_and_no_agent() -> None:
    """CL-968: the list starts with gpt-6.3-astra for Codex. Who has gpt-6.1-sol keeps it, also when
    it is saved again as it was; who has no model of its own still has none."""
    assert next(m.model for m in MODELS if m.kind == "codex") == "gpt-6.3-astra"
    db = world()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES"
            " ('docs-lead', 'agent', 'docs-lead', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('docs-lead', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO agent_profiles (id, key, variant, label, kind, model, effort, sort) VALUES"
            " ('pf_3', 'checkers', '', 'Checkers', 'codex', 'gpt-6.1-sol', 'high', 3)"
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd, desired_model,"
            " desired_effort, profile_id, placement, lifecycle, sort) VALUES"
            " ('ln_2', 'ops-lead', 's', 'own', 'codex', '/home/x', 'gpt-6.1-sol', 'high', NULL,"
            " 'split', 'fixed', 2),"
            " ('ln_3', 'docs-lead', 's', 'follows', 'codex', '/home/x', NULL, NULL, 'pf_3',"
            " 'split', 'fixed', 3)"
        )
    tables = ("agent_profiles", "agent_lanes", "audit_entries")
    before = [rows(db, f"SELECT * FROM {name} ORDER BY id") for name in tables]
    assert put(db, ADMIN, "gpt-6.1-sol", "high", pid="pf_3")["outcome"] == "unchanged"
    assert [rows(db, f"SELECT * FROM {name} ORDER BY id") for name in tables] == before
    # A role always has a model of its own, so none can follow the first of the list.
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("UPDATE agent_profiles SET model = NULL WHERE id = 'pf_3'")
