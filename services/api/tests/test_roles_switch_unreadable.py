"""CL-853: nobody can read whether the project roles are on. That is never "off": a write that asks
them is refused, an admin in their own session works on, Intake is closed, and taking access away
goes on."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.service import HOST
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_admin,
    agents,
    board,
    project_access,
    role_asks,
    role_changes,
    role_contents_changes,
    status_rules,
)
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_intake_api import FORM, TRIAGER, api, routes  # noqa: F401 - fixtures
from test_role_asks import ids, switch
from test_role_changes import through
from test_role_giving import ADA, _do, _held
from test_role_giving import db as by_hand  # noqa: F401 - a fixture
from test_standing_roles import World

WORDS = (
    "crewhub cannot read whether the project roles are on, so nothing was saved."
    " Tell an admin of crewhub."
)
OWNER = Principal(asked.OWNER, "user", "x", "session", role="admin")


def _away(db: Database, table: str) -> None:
    with db.exclusive("a test takes a table away") as conn:
        conn.execute("PRAGMA legacy_alter_table = ON")
        conn.execute(f"ALTER TABLE {table} RENAME TO gone")


def _put(db: Database, value: str) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by)"
            " SELECT 'roles_enforced',?,'t',principal_id FROM users WHERE role='admin' LIMIT 1"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (value,),
        )


def _unknown(db: Database) -> None:
    _put(db, '"loog"')


def _unfilled(db: Database) -> None:
    """On, while the row that says that the roles were filled in is gone."""
    _put(db, "true")
    with db.exclusive("a test takes the row away") as conn:
        conn.execute("DROP TRIGGER trg_project_access_seed_del")
        conn.execute("DELETE FROM project_access_seed")


def _no_filling(db: Database) -> None:
    """On, and nobody can read whether the roles were filled in. (A stored `false` is off.)"""
    _put(db, "true")
    _away(db, "project_access_seed")


LOST: dict[str, Callable[[Database], None]] = {
    "an unknown value": _unknown,
    "not filled in": _unfilled,
    "no table of the switch": lambda db: _away(db, "global_features"),
    "no table of the filling": _no_filling,
}


@pytest.mark.parametrize("lost", LOST)
def test_a_write_is_refused_and_only_an_admin_in_their_own_session_works_on(lost: str) -> None:
    with closing(asked.world()) as db:
        asked.project(db)
        at = ids(db)["alpha"]
        switch(db, "false")
        LOST[lost](db)

        def tries(who: Principal | None, actor: str = asked.OWNER) -> list[str]:
            said = []
            for ask in (
                lambda tx: role_asks.ask(tx, actor, "ticket.create", at),
                lambda tx: role_asks.note_ready_label(tx, actor, at, on=True),
                lambda tx: status_rules._require(
                    tx, actor, at, ("backlog", "planned", "open"), "x", "move"
                ),
            ):
                token = caller.current.set(who)
                try:
                    with write_tx(db) as tx:
                        ask(tx)
                    said.append("goes on")
                except ApiError as no:
                    assert (no.status, no.code) == (503, "roles_switch_unreadable")
                    said.append(no.message)
                finally:
                    caller.current.reset(token)
            return said

        assert tries(OWNER) == ["goes on"] * 3
        for who in (
            None,  # a job of the server in the name of an admin
            replace(OWNER, via="key"),
            replace(OWNER, bound_user=asked.OWNER),
            Principal("somebody", "user", "x", "session", role="admin"),
        ):
            assert tries(who) == [WORDS] * 3
        lead = Principal("alpha-lead", "agent", "x", "key", agent_role="lead", key_scope="admin")
        assert tries(lead, lead.id) == [WORDS] * 3
        # who is no admin any more, in a session that still says so
        with db.write() as conn:
            conn.execute("UPDATE users SET role='member' WHERE principal_id=?", (asked.OWNER,))
        assert tries(OWNER) == [WORDS] * 3


@pytest.mark.parametrize("lost", ["an unknown value", "no table of the switch"])
def test_a_key_is_revoked_and_an_account_goes_off(project_db: Database, lost: str) -> None:
    world = World(project_db)
    world.seed()
    world.agent("mate")
    world.member("mate", True)
    world.person("sam")
    keys = AgentKeys(world.db)
    key = keys.register("mate", "chl_" + "n" * 43)
    assert world.held("mate") and world.held("sam")
    LOST[lost](world.db)
    assert keys.revoke("mate", key, actor_id="ada") == [key]
    token = caller.current.set(ADA)  # an admin in their own session
    try:
        world.member("mate", False)
    finally:
        caller.current.reset(token)
    world.auth.update_user("sam", disabled=True, acting=HOST)
    agent_admin.patch_agent(
        world.db,
        world.bus,
        actor_id="ada",
        owner_user_id="ada",
        name="mate",
        changes={"disabled": True},
        revision=world.revision("mate"),
        authorization=ADA,
    )
    assert not world.held("mate") and not world.held("sam")


LEAD = asked.ASK.id


def _projects() -> Database:
    """`alpha`, led by the agent that asks, and `beta`, led by another; `mate` works in both."""
    db = asked.world()
    for slug in ("alpha", "beta"):
        asked.project(db, slug)
    with write_tx(db) as tx:
        tx.execute("UPDATE projects SET lead_id=? WHERE slug='alpha'", (LEAD,))
        create_agent_rows(
            tx, actor_id=asked.OWNER, name="mate", display_name="M", herdr_session="s"
        )
    for slug in ("alpha", "beta"):
        asked.as_owner(db, agents.set_membership, name="mate", slug=slug, member=True)
    _put(db, "false")
    return db


def _members(db: Database) -> set[str]:
    sql = "SELECT slug FROM agent_projects m JOIN projects p ON p.id=m.project_id"
    return {str(r["slug"]) for r in db.query(sql + " WHERE agent_id='mate'")}


@pytest.mark.parametrize("lost", ["an unknown value", "not filled in"])
def test_a_lead_takes_somebody_out_of_its_own_project(lost: str) -> None:
    with closing(_projects()) as db:
        LOST[lost](db)
        through(db, agents.set_membership, name="mate", slug="alpha", member=False)
        assert _members(db) == {"beta"}
        [row] = db.query("SELECT * FROM audit_entries WHERE action='membership.remove'")
        assert (row["actor_id"], row["target_id"]) == (LEAD, "mate") and row["ts"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"slug": "beta", "member": False}, "roles_switch_unreadable"),  # another's project
        ({"slug": "alpha", "member": True}, "roles_switch_unreadable"),  # in, or back in
        ({"slug": "alpha", "member": False, "name": asked.OWNER}, "not_found"),  # no agent
    ],
)
def test_a_lead_does_nothing_else_then(change: dict[str, Any], code: str) -> None:
    with closing(_projects()) as db:
        if change["member"]:
            asked.as_owner(db, agents.set_membership, name="mate", slug="alpha", member=False)
        before = _members(db)
        _unknown(db)
        with pytest.raises(ApiError) as no:
            asks = {"name": "mate", **change}
            if code == "not_found":  # refused at once: the owner gets no card about it
                call = agents.set_membership
                call(**asked.standard(call, db, asked.ASK, asked.ASK.id, **asks))
            through(db, agents.set_membership, **asks)
        assert no.value.code == code and _members(db) == before


def test_a_lead_still_needs_the_click_of_the_owner_then() -> None:
    with closing(_projects()) as db:
        _unknown(db)
        change = {"name": "mate", "slug": "alpha", "member": False}
        with pytest.raises(ApiError) as click:
            agents.set_membership(
                **asked.standard(agents.set_membership, db, asked.ASK, LEAD, **change)
            )
        assert click.value.code == "confirmation_required"
        assert _members(db) == {"alpha", "beta"}


@pytest.mark.parametrize("lost", LOST)
def test_only_taking_out_is_not_asked_of_the_lead(lost: str) -> None:
    with closing(_projects()) as db:
        at = ids(db)
        LOST[lost](db)
        for who, action, slug, goes_on in (
            (LEAD, "project.members_remove", "alpha", True),
            (LEAD, "project.members_remove", "beta", False),
            (LEAD, "project.members_add", "alpha", False),
            (LEAD, "project.lead", "alpha", False),
            ("mate", "project.members_remove", "alpha", False),
        ):
            said = None
            with write_tx(db) as tx:
                try:
                    role_asks.ask(tx, who, action, at[slug], thing="mate")
                except ApiError as no:
                    said = no.message
            assert said == (None if goes_on else WORDS), (who, action, slug)


@pytest.mark.parametrize("lost", ["an unknown value", "no table of the switch"])
def test_a_role_is_taken_away(by_hand: Database, lost: str) -> None:  # noqa: F811
    _do(by_hand, "give", "viewer", "sam")
    assert "viewer" in _held(by_hand, "sam")
    LOST[lost](by_hand)
    _do(by_hand, "take", "viewer", "sam")
    assert "viewer" not in _held(by_hand, "sam")


@pytest.mark.parametrize("lost", LOST)
def test_intake_is_closed_and_keeps_what_it_has(api: Any, routes: Any, lost: str) -> None:  # noqa: F811
    routes.submit(FORM, api)
    db = api.app.db
    before = [tuple(r) for r in db.query("SELECT * FROM p_intake_history")]
    LOST[lost](db)
    triager = replace(api, actor=TRIAGER)
    for call in (
        lambda: routes.submit(FORM, api),  # the sender hears it: this is an error, no silence
        lambda: routes.own(api),
        lambda: routes.inbox(triager),
    ):
        with pytest.raises(ApiError) as closed:
            call()
        assert closed.value.code == "not_found"
    assert [tuple(r) for r in db.query("SELECT * FROM p_intake_history")] == before
    if lost == "an unknown value":
        _put(db, "true")
        assert len(routes.own(api).requests) == len(routes.inbox(triager).requests) == 1


@pytest.mark.parametrize("lost", ["an unknown value", "no table of the switch"])
def test_the_pages_of_the_roles_say_that_it_cannot_be_read(by_hand: Database, lost: str) -> None:  # noqa: F811
    def pages() -> list[bool | None]:
        with by_hand.reading() as reader:
            said = [
                role_changes.overview(reader, "alpha", actor=ADA, owner_user_id="ada"),
                role_changes.preview(
                    reader, "alpha", "sam", actor=ADA, owner_user_id="ada", change="give",
                    role="viewer",
                ),
                role_contents_changes.overview(reader, "alpha", actor=ADA),
            ]  # fmt: skip
        return [page["inForce"] for page in said]

    for value, on in (("false", False), ("true", True)):
        _put(by_hand, value)
        assert pages() == [on] * 3
    LOST[lost](by_hand)
    assert pages() == [None] * 3


@pytest.mark.parametrize("lost", ["an unknown value", "no table of the switch"])
def test_only_an_admin_in_their_own_session_still_moves_a_ticket(
    by_hand: Database,  # noqa: F811
    lost: str,
) -> None:
    ticket = create_ticket(by_hand, None, actor_id="ada", project="alpha", title="A ticket")
    LOST[lost](by_hand)

    def move(session: Principal | None, actor: str) -> str:
        token = caller.current.set(session)
        try:
            moved = board.move_ticket(
                by_hand, None, ticket["id"], actor_id=actor, version=ticket["version"],
                status="planned", after_id=None,
            )  # fmt: skip
        except ApiError as no:
            assert (no.status, no.message) == (503, WORDS)
            return "refused"
        finally:
            caller.current.reset(token)
        return str(moved["status"])

    sam = Principal("sam", "user", "Sam", "session", role="member")
    assert move(sam, "sam") == "refused"
    assert move(None, "ada") == "refused"  # a job of the server in their name
    assert move(ADA, "ada") == "planned"


ASKS_THE_FILLING: tuple[Callable[[Any], object], ...] = (
    project_access.is_seeded,
    project_access.writes_access_rows,
    project_access.access_state,
    project_access.stored_state,
)


def test_a_value_that_says_off_is_off_without_the_table_of_the_filling(by_hand: Database) -> None:  # noqa: F811
    _put(by_hand, "false")
    _away(by_hand, "project_access_seed")
    assert project_access.position(by_hand) == "off"
    assert project_access.in_force(by_hand) is False and not project_access.surely_on(by_hand)
    with write_tx(by_hand) as tx:
        assert project_access.position_for(tx, "lead") == "off"  # an agent works on
    # whoever asks whether the roles were filled in hears an error, never no
    for ask in ASKS_THE_FILLING:
        with pytest.raises((project_access.SwitchUnreadableError, sqlite3.Error)):
            ask(by_hand)


@pytest.mark.parametrize("stored", [None, "true", '"log"', '"off"', "0", "null"])
def test_nothing_else_is_off_without_the_table_of_the_filling(
    by_hand: Database,  # noqa: F811
    stored: str | None,
) -> None:
    if stored is None:
        with by_hand.write() as conn:
            conn.execute("DELETE FROM global_features WHERE key='roles_enforced'")
        assert project_access.position(by_hand) == "off"  # no row, and the table is there
    else:
        _put(by_hand, stored)
    _away(by_hand, "project_access_seed")
    with pytest.raises(project_access.SwitchUnreadableError):
        project_access.position(by_hand)
    assert project_access.in_force(by_hand) is None


def test_a_transaction_that_ended_is_not_told_off(by_hand: Database) -> None:  # noqa: F811
    _put(by_hand, "false")
    _away(by_hand, "project_access_seed")
    with by_hand.write() as conn:
        tx = Tx(conn)
        assert project_access.position(tx) == "off"
        conn.execute("ROLLBACK")
        with pytest.raises(project_access.SwitchUnreadableError):
            project_access.position(tx)
        conn.execute("BEGIN")
