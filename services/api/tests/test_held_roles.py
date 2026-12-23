"""CL-917: a stored role gives nothing once the account or its standing no longer carries it."""

import sqlite3
from contextlib import suppress

import pytest

from crewhub_loops.auth.permission_roles import ROLES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.held_roles import held_roles
from crewhub_loops.domain.tx import Tx, write_tx

LEAD = {"contributor", "planner", "lead_agent"}
PERSON = {"contributor", "planner", "reviewer"}
BY_HAND = "triager"


@pytest.fixture
def db(project_db: Database) -> Database:
    """The project `pr_1` led by `leader`, seeded; every account holds more than it should."""
    with project_db.write() as conn:
        for name in ("sam", "boss"):
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?, 'user', 'x', 't')",
                (name,),
            )
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('sam','member','t')")
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('boss','admin','t')")
        for name, role in (("mate", "lead"), ("ops", "lead"), ("post", "router"), ("far", "lead")):
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?, 'agent', 'x', 't')",
                (name,),
            )
            conn.execute(
                "INSERT INTO agents (principal_id,herdr_session,role) VALUES (?,'s',?)",
                (name, role),
            )
        conn.execute("UPDATE agents SET is_operator=1 WHERE principal_id='ops'")
        conn.execute("INSERT INTO agent_projects VALUES ('mate','pr_1','ada','t')")
        # What `far` is and may do in another project carries nothing here.
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
        conn.execute("INSERT INTO agent_projects VALUES ('far','pr_2','ada','t')")
        conn.execute(
            'INSERT INTO agent_rights (id,agent_id,project_id,"right",granted_by,granted_at)'
            " VALUES ('r2','far','pr_2','project_admin','ada','t')"
        )
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',1,'seed1','seed','ada','t')"
        )
        for name in ("sam", "boss"):
            for role in PERSON:
                conn.execute(
                    "INSERT INTO project_roles VALUES ('pr_1',?,?,'standard',1,NULL)", (name, role)
                )
        for name in ("leader", "mate", "ops", "post", "far"):
            for role in LEAD | {"viewer", "project_admin"}:
                conn.execute(
                    "INSERT INTO project_roles VALUES ('pr_1',?,?,'legacy',1,NULL)", (name, role)
                )
        for name in ("sam", "boss", "leader", "mate", "ops", "far"):
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1',?,?,'admin',1,NULL)", (name, BY_HAND)
            )
    return project_db


def _roles(db: Database, name: str, project: str = "pr_1") -> set[str]:
    with db.reading() as window:
        return {role.id for role in held_roles(window, name, project)}


def test_a_role_counts_only_while_the_account_and_its_standing_carry_it(db: Database) -> None:
    assert _roles(db, "sam") == PERSON | {BY_HAND}
    assert _roles(db, "boss") == {BY_HAND}  # an admin has the ceiling, no ordinary role
    assert _roles(db, "leader") == _roles(db, "ops") == LEAD | {BY_HAND}
    assert _roles(db, "mate") == {"contributor", BY_HAND}
    assert _roles(db, "post") == {"contributor"}
    assert _roles(db, "far") == {"viewer"}  # neither a member nor the lead
    assert _roles(db, "nobody") == _roles(db, "sam", "pr_9") == set()


@pytest.mark.parametrize(
    ("change", "who", "left"),
    [
        ("UPDATE users SET disabled=1 WHERE principal_id='sam'", "sam", set()),
        ("UPDATE users SET role='admin' WHERE principal_id='sam'", "sam", {BY_HAND}),
        ("UPDATE users SET role='member' WHERE principal_id='boss'", "boss", PERSON | {BY_HAND}),
        ("DELETE FROM users WHERE principal_id='sam'", "sam", set()),
        (
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('sam','s','lead')",
            "sam",
            set(),
        ),
        ("INSERT INTO restriction_events VALUES (1,'sam','set','op','ada','t')", "sam", set()),
        ("UPDATE agents SET disabled=1 WHERE principal_id='leader'", "leader", set()),
        ("DELETE FROM agent_projects", "mate", {"viewer"}),
        ("UPDATE projects SET lead_id='far'", "leader", {"viewer"}),
        ("UPDATE projects SET lead_id='mate'", "mate", LEAD | {BY_HAND}),
        ("UPDATE agents SET is_operator=0 WHERE principal_id='ops'", "ops", {"viewer"}),
        (
            'INSERT INTO agent_rights (id,agent_id,project_id,"right",granted_by,granted_at)'
            " VALUES ('r1','far','pr_1','project_admin','ada','t')",
            "far",
            {"viewer", "project_admin"},
        ),
        (
            'INSERT INTO agent_rights (id,agent_id,project_id,"right",granted_by,granted_at,'
            "revoked_at,revoked_by) VALUES ('r1','far','pr_1','project_admin','ada','t','t','ada')",
            "far",
            {"viewer"},
        ),
    ],
)
def test_leftover_rows_give_nothing_after_access_was_taken_away(
    db: Database, change: str, who: str, left: set[str]
) -> None:
    with db.write() as conn:
        conn.execute(change)
    assert _roles(db, who) == left


def test_lead_triage_given_by_hand_counts_only_for_the_lead_here(db: Database) -> None:
    with db.write() as conn:
        for name in ("leader", "mate", "ops"):
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1',?,'lead_triage','admin',1,NULL)", (name,)
            )
    assert "lead_triage" in _roles(db, "leader")
    for name in ("mate", "ops"):
        assert BY_HAND in _roles(db, name) and "lead_triage" not in _roles(db, name)


def test_which_roles_count_when_given_by_hand_is_written_out_per_kind_of_account(
    db: Database,
) -> None:
    """Red after a new role? Somebody decides first for whom it counts."""
    everybody = {
        "viewer", "contributor", "planner", "reviewer", "project_admin", "intake", "triager",
        "sensitive_reviewer",
    }  # fmt: skip
    agents = {"lead_agent", "kept_agent_work"}
    only_the_lead_here = {"lead_triage"}
    assert {role.id for role in ROLES} == everybody | agents | only_the_lead_here
    with db.write() as conn:
        conn.executemany(
            "INSERT INTO project_roles VALUES ('pr_1',?,?,'admin',1,NULL)",
            [
                (who, role.id)
                for who in ("sam", "mate", "leader")
                for role in ROLES
                if role.id != BY_HAND
            ],  # that one they have already
        )
    assert _roles(db, "sam") == everybody
    assert _roles(db, "mate") == everybody | agents
    assert _roles(db, "leader") == everybody | agents | only_the_lead_here


def test_a_role_given_by_hand_stops_while_the_person_is_disabled(db: Database) -> None:
    for disabled, held in ((1, False), (0, True)):
        with db.write() as conn:
            conn.execute("UPDATE users SET disabled=? WHERE principal_id='sam'", (disabled,))
        assert (BY_HAND in _roles(db, "sam")) is held


def test_the_database_itself_is_refused_because_its_reads_are_separate_moments(
    db: Database,
) -> None:
    with pytest.raises(TypeError):
        held_roles(db, "leader", "pr_1")  # type: ignore[arg-type]


@pytest.mark.parametrize("ended", [False, True])
def test_a_read_error_gives_no_roles_and_leaves_no_half_write(
    db: Database, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    """One write before the fault and one after it: both are kept, or neither."""

    def broken(tx: Tx, _: str) -> list[object]:
        if ended:  # as SQLite itself does at a full disk
            tx.conn.execute("ROLLBACK")
        raise sqlite3.OperationalError("damaged")

    monkeypatch.setattr("crewhub_loops.domain.project_access.live_roles", broken)
    with suppress(sqlite3.Error), write_tx(db) as tx:
        tx.execute("UPDATE principals SET display_name='new' WHERE id='sam'")
        assert held_roles(tx, "leader", "pr_1") == ()
        tx.execute("UPDATE principals SET display_name='new' WHERE id='mate'")
    names = {
        r["display_name"] for r in db.query("SELECT * FROM principals WHERE id IN ('sam','mate')")
    }
    assert names == ({"x"} if ended else {"new"})
