"""CL-949: a confirmed request that nobody used yet: how long it counts, what the owner sees of it,
Withdraw, and what the lead reads when a request has ended."""

import dataclasses
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agents, audit, delegations, dm, projects, request_ends
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import to_iso, utcnow
from test_request_valid_later import _call
from test_requests_together import (
    SWITCHES,
    Asked,
    _account,
    _all,
    _archive,
    _by_hand,
    _make_and_remove,
    _request,
    _switch,
    _with_broken_requests,
    _world,
)


def _later(monkeypatch: pytest.MonkeyPatch, minutes: float) -> None:
    later = utcnow() + timedelta(minutes=minutes)
    monkeypatch.setattr(delegations, "utcnow", lambda: later)
    monkeypatch.setattr(delegations, "now_iso", lambda: to_iso(later))


def _withdraw(db: Database, request: Asked) -> str:
    row = db.query_one("SELECT id FROM delegations WHERE message_id = ?", (request.message,))
    assert row is not None
    return delegations.withdraw_request(db, None, row["id"], asked.OWNER_P, asked.OWNER)


def _chat(db: Database, agent: str) -> str:
    """The last line of the server in the chat of this agent."""
    row = db.query_one(
        "SELECT m.body_text FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id"
        " WHERE m.author_id = 'system' AND t.agent_id = ? ORDER BY m.rowid DESC LIMIT 1",
        (agent,),
    )
    assert row is not None
    return str(row["body_text"])


def _wrote_with(db: Database, agent: str) -> None:
    """The chat with this agent is in use."""
    with write_tx(db) as tx:
        dm.notice(tx, str(dm.ensure_thread(tx, agent)["id"]), "Hello", f"hello_{agent}")


def _lead_reads(db: Database) -> str:
    row = db.query_one(
        "SELECT body_text FROM dm_messages WHERE author_id = 'system' ORDER BY rowid DESC LIMIT 1"
    )
    assert row is not None
    return str(row["body_text"])


@pytest.mark.parametrize(("minutes", "counts"), [(59, True), (61, False)])
def test_a_confirmation_counts_for_one_hour(
    minutes: int, counts: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        _later(monkeypatch, minutes)
        (card,) = delegations.confirmed_for_owner(db, asked.OWNER)
        assert card["overdue"] is not counts
        if counts:
            request.carry_out()
            assert delegations.confirmed_for_owner(db, asked.OWNER) == []
            return
        with pytest.raises(ApiError, match="one hour after the owner's click") as late:
            request.carry_out()
        assert late.value.code == "delegation_expired"


def test_the_message_still_counts_for_24_hours_when_the_click_came_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"), click=False)
        _later(monkeypatch, 23 * 60 + 50)
        request.click()
        row = db.query_one("SELECT * FROM delegations")
        assert row is not None and delegations.ends_at(row) == row["expires_at"]


def test_a_confirmed_request_can_be_withdrawn_until_its_24_hours_are_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also after its hour."""
    with closing(_world()) as db:
        one, two = (Asked(db, _request(db, f"right second {slug}")) for slug in ("alpha", "beta"))
        _later(monkeypatch, 23 * 60)
        assert len(delegations.confirmed_for_owner(db, asked.OWNER)) == 2
        assert (_withdraw(db, one), _withdraw(db, one)) == ("withdrawn", "withdrawn")
        assert len(delegations.confirmed_for_owner(db, asked.OWNER)) == 1
        _later(monkeypatch, 24 * 60 + 1)
        assert delegations.confirmed_for_owner(db, asked.OWNER) == []
        assert _withdraw(db, two) == "expired"


def test_a_withdrawn_request_is_not_carried_out_and_the_lead_reads_it() -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        assert _withdraw(db, request) == "withdrawn"
        assert "was withdrawn by the owner. Nothing was changed by it." in _lead_reads(db)
        with pytest.raises(ApiError, match="The owner withdrew this request"):
            request.carry_out()
        used = Asked(db, _request(db, "right second beta"))
        used.carry_out()
        assert _withdraw(db, used) == "used"


@pytest.mark.parametrize("broken", [(dm, "notice"), (audit, "record")])
def test_withdraw_works_also_when_nothing_can_be_written_about_it(
    broken: tuple[Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))

        def fault(*_: Any, **__: Any) -> None:
            raise RuntimeError("broken")

        with monkeypatch.context() as patched:
            patched.setattr(*broken, fault)
            assert _withdraw(db, request) == "withdrawn"
        request.has_ended()


CHANGES: list[tuple[str, Callable[[Database], None], str]] = [
    (
        "right second alpha",
        lambda db: _by_hand(db, "rights.grant", **_request(db, "right second *")[1]),
        "the right it is about was changed since",
    ),
    (
        "member second alpha",
        lambda db: _by_hand(db, "membership.set", **_request(db, "member second alpha")[1]),
        "the membership it is about was changed since",
    ),
    (
        "on alpha",
        lambda db: _by_hand(db, "features.set", **_request(db, "on alpha")[1]),
        "the setting it is about was changed since",
    ),
    ("right second alpha", lambda db: _switch(db, "second", on=False), "its agent was switched"),
]


@pytest.mark.parametrize(("name", "change", "why"), CHANGES)
def test_the_lead_reads_why_a_request_has_ended(
    name: str, change: Callable[[Database], None], why: str
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, name))
        change(db)
        said = _lead_reads(db)
        assert f"has ended, because {why}" in said and "ask again with a new message" in said
        with pytest.raises(ApiError, match="what it is about was changed since"):
            request.carry_out()


def test_an_agent_that_is_made_again_under_its_name_gets_nothing_of_before() -> None:
    """Also when the requests could not be ended at the removal."""
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        _with_broken_requests(
            db, lambda: agents.remove_agent(db, None, actor=asked.OWNER_P, name="second")
        )
        again = {"name": "second", "display_name": "Other", "herdr_session": "s"}
        with pytest.raises(ApiError, match="could not be ended"):
            _with_broken_requests(db, lambda: asked.as_owner(db, agent_admin.create_agent, **again))
        asked.as_owner(db, agent_admin.create_agent, **again)
        request.has_ended()


def test_the_requests_of_a_lead_that_is_switched_off_end_too() -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        _switch(db, "ops-lead", on=False)
        _switch(db, "ops-lead", on=True)
        request.has_ended()


def test_the_requests_of_an_owner_who_was_no_admin_for_a_while_have_ended() -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        _account(db, on=True)
        assert delegations.confirmed_for_owner(db, asked.OWNER)
        for role in ("member", "admin"):
            AuthStore(db).update_user(asked.OWNER, role=role)
        request.has_ended()


def test_a_request_for_an_agent_that_is_off_is_not_even_made() -> None:
    with closing(_world()) as db:
        _switch(db, "second", on=False)
        with pytest.raises(AssertionError, match="switched off"):
            Asked(db, _request(db, "member second alpha"))
        assert db.query("SELECT 1 FROM delegations") == []


def _task(db: Database, slug: str, agent: str, state: str = "on") -> None:
    project = projects.get_project(db, slug)["id"]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO scheduled_tasks_settings (project_id, enabled, updated_by, updated_at)"
            " VALUES (?, 1, ?, 't') ON CONFLICT DO UPDATE SET enabled = 1",
            (project, asked.OWNER),
        )
        count = conn.execute("SELECT count(*) FROM scheduled_tasks").fetchone()[0]
        conn.execute(
            "INSERT INTO scheduled_tasks (id, project_id, name, state, agent, instruction,"
            " schedule_json, created_by, created_at, updated_by, updated_at)"
            " VALUES (?, ?, 'Task', ?, ?, 'Do it', '{}', ?, 't', ?, 't')",
            (f"st_{count}", project, state, agent, asked.OWNER, asked.OWNER),
        )


def _card(db: Database, request: Asked) -> dict[str, str]:
    (card,) = [
        c for c in delegations.pending_for_owner(db, asked.OWNER)
        if c["message_id"] == request.message
    ]  # fmt: skip
    return {fact["name"]: fact["value"] for fact in card["facts"]}


def test_a_card_says_what_wakes_up_with_a_project_or_an_agent() -> None:
    with closing(_world()) as db:
        action, content = _request(db, "right second alpha")
        _by_hand(db, action, **content)
        for agent, state in (("second", "on"), ("@lead", "on"), ("second", "off")):
            _task(db, "alpha", agent, state)
        _switch(db, "second", on=False)
        row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'second'")
        assert row is not None
        on = {"name": "second", "revision": row["revision"], "changes": {"disabled": False}}
        card = _card(db, Asked(db, ("agents.patch", on), click=False))
        assert card["Tasks that start again"] == "1 scheduled task."
        assert card["What it may do again"] == 'It may manage "alpha".'
        _by_hand(
            db, "projects.archive", slug="alpha",
            revision=projects.get_project(db, "alpha")["revision"],
        )  # fmt: skip
        revision = projects.get_project(db, "alpha")["revision"]
        back = Asked(db, ("projects.restore", {"slug": "alpha", "revision": revision}), click=False)
        card = _card(db, back)
        assert card["Tasks that start again"] == "2 scheduled tasks."
        assert card["Who may manage it again"] == "No agent has a right for it."  # it is off
        _switch(db, "second", on=True)
        back = Asked(db, ("projects.restore", {"slug": "alpha", "revision": revision}), click=False)
        assert _card(db, back)["Who may manage it again"] == '"second"'


def test_only_the_owner_withdraws() -> None:
    with closing(_world()) as db:
        Asked(db, _request(db, "right second alpha"))
        other = dataclasses.replace(asked.OWNER_P, id="somebody")
        row = db.query_one("SELECT id FROM delegations")
        assert row is not None
        with pytest.raises(ApiError), write_tx(db) as tx:
            delegations.withdraw(tx, row["id"], other, asked.OWNER)
        assert len(delegations.confirmed_for_owner(db, asked.OWNER)) == 1


@pytest.mark.parametrize("moment", ["asking", "the click", "carrying out"])
@pytest.mark.parametrize("what", ["display_name", "herdr_session", "off again"])
def test_an_agent_that_is_off_is_only_switched_on_by_a_request(what: str, moment: str) -> None:
    changes = {"display_name": "Other", "disabled": True}
    changes = changes if what == "off again" else {what: "other"}
    with closing(_world()) as db:

        def content() -> dict[str, Any]:
            row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'second'")
            assert row is not None
            return {"name": "second", "revision": row["revision"], "changes": changes}

        step: Callable[[], None] = lambda: _call(db, "agents.patch", content())  # noqa: E731
        if moment != "asking":
            request = Asked(db, ("agents.patch", content()), click=moment == "carrying out")
            step = request.click if moment == "the click" else request.carry_out
        with db.write() as conn:  # as when the request could not be ended
            conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'second'")
        before = _all(db)
        with pytest.raises(ApiError, match="Switch it on first" if moment == "asking" else None):
            step()
        assert _all(db) == before


@pytest.mark.parametrize(
    ("name", "why"),
    [
        ("no-right second alpha", "the lead that asked goes off"),
        ("no-right second *", "the lead that asked goes off"),
        ("no-member second alpha", "the lead that asked goes off"),
        ("no-right second alpha", "another request"),
        ("no-right second *", "another request"),
    ],
)
def test_what_an_ended_request_would_have_taken_away_is_said_to_be_there_still(
    name: str, why: str
) -> None:
    kind = "right" if "right" in name else "membership"
    with closing(_world()) as db:
        given = _request(db, name.removeprefix("no-"))
        _by_hand(db, given[0], **given[1])
        request = Asked(db, _request(db, name))
        _wrote_with(db, "worker")
        if why == "another request":
            Asked(
                db, _request(db, "right second beta" if "*" in name else "right second *")
            ).carry_out()
        else:
            with db.write() as conn:
                conn.execute("UPDATE principals SET display_name = 'Shown' WHERE id = 'ops-lead'")
            row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'ops-lead'")
            assert row is not None
            told = asked.as_owner(
                db, agent_admin.patch_agent, name="ops-lead", revision=row["revision"],
                changes={"disabled": True},
            )  # fmt: skip
            project = None if "*" in name else "alpha"
            still = {"kind": kind, "agent": "second", "project": project, "archived": False}
            assert told == [still]
            owner_reads = _chat(db, "worker")
            assert "For the owner" in owner_reads and "NOT carried out" in owner_reads
            assert 'what "ops-lead" asked you' in owner_reads and "Shown" not in owner_reads
            assert f"THE {kind.upper()} IS STILL THERE" in owner_reads
        said = _chat(db, "ops-lead")
        assert f"THE {kind.upper()} IS STILL THERE" in said and '"second"' in said
        assert ("under Rights" if kind == "right" else "under Projects") in said
        assert ("ALL projects" if "*" in name else '"alpha"') in said
        request.has_ended()
        action, content = _request(db, name)
        _by_hand(db, action, **content)
        assert not db.query("SELECT 1 FROM agent_projects WHERE agent_id = 'second'")


def test_a_membership_of_an_archived_project_is_ended_by_a_request() -> None:
    with closing(_world()) as db:
        given = _request(db, "member second alpha")
        _by_hand(db, given[0], **given[1])
        request = Asked(db, _request(db, "no-member second alpha"))
        _archive(db, "alpha", back=False)
        (card,) = delegations.confirmed_for_owner(db, asked.OWNER)
        assert not card["only_decline"]
        with pytest.raises(ApiError, match="Open it again first"):  # giving stays refused
            _call(db, *_request(db, "member worker alpha"))
        request.carry_out()
        assert not db.query("SELECT 1 FROM agent_projects WHERE agent_id = 'second'")
        done = db.query_one(
            "SELECT actor_id, evidence FROM audit_entries WHERE action = 'membership.remove'"
        )
        assert done is not None and done["actor_id"] == "ops-lead"
        assert json.loads(done["evidence"])["projectSlug"] == "alpha"


def test_a_membership_that_stays_in_an_archived_project_is_said_to_count_again() -> None:
    with closing(_world()) as db:
        given = _request(db, "member second alpha")
        _by_hand(db, given[0], **given[1])
        _archive(db, "alpha", back=False)
        request = Asked(db, _request(db, "no-member second alpha"))  # also asked while archived
        row = db.query_one("SELECT facts FROM delegations ORDER BY rowid DESC LIMIT 1")
        assert row is not None and "counts again as soon as the project is opened" in row["facts"]
        _wrote_with(db, "worker")
        _switch(db, "ops-lead", on=False)
        assert "It counts again as soon as that project is opened. The owner" in _chat(db, "worker")
        request.has_ended()


def test_the_requests_of_a_crewhub_lead_end_when_another_agent_takes_the_role() -> None:
    with closing(_world()) as db:
        right = _request(db, "right second alpha")
        _by_hand(db, right[0], **right[1])
        taking, giving = (Asked(db, _request(db, n)) for n in ("no-right second alpha", "on alpha"))
        _wrote_with(db, "worker")
        for name in ("second", "ops-lead"):
            row = db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
            assert row is not None
            agent_admin.set_lead(
                db, None, asked.OWNER_P, asked.OWNER, name=name, revision=row["revision"]
            )
        taking.has_ended()
        giving.has_ended()
        assert "THE RIGHT IS STILL THERE" in _chat(db, "worker")


@pytest.mark.parametrize("what", ["label", "milestone"])
def test_a_sign_that_nobody_sees_makes_no_other_name(what: str) -> None:
    field = {"label": "name", "milestone": "title"}[what]
    with closing(_world()) as db:
        if what == "milestone":
            on = _request(db, "on alpha")
            _by_hand(db, on[0], **on[1])
        action, content = _request(db, f"{what} alpha")
        request = Asked(db, (action, {**content, field: "ma\u200bde"}))
        _make_and_remove(db, what)
        request.has_ended()


def test_withdraw_counts_also_when_the_database_takes_the_line_back() -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        with db.write() as conn:
            conn.execute(
                "CREATE TRIGGER full BEFORE INSERT ON dm_messages"
                " BEGIN SELECT RAISE(ROLLBACK, 'full'); END"
            )
        assert _withdraw(db, request) == "withdrawn"
        request.has_ended()


def test_an_ended_request_does_not_say_declined_when_its_line_could_not_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))

        def broken(*_: Any, **__: Any) -> None:
            raise RuntimeError("no line")

        monkeypatch.setattr(delegations, "line_to_the_lead", broken)
        _switch(db, "second", on=False)
        with pytest.raises(ApiError, match="This request was declined or has ended"):
            request.carry_out()


def test_a_request_that_cannot_be_ended_keeps_no_other_one_open() -> None:
    with closing(_world()) as db:
        stuck, other = (Asked(db, _request(db, f"{w} second alpha")) for w in ("right", "member"))
        with db.write() as conn:
            conn.execute(
                "CREATE TRIGGER stuck BEFORE UPDATE OF declined_at ON delegations"
                f" WHEN OLD.message_id = '{stuck.message}'"
                " BEGIN SELECT RAISE(ABORT, 'stuck'); END"
            )
        _switch(db, "second", on=False)
        with pytest.raises(ApiError, match="has ended"):
            other.carry_out()
        stuck.has_ended()


def _lead(db: Database, name: str) -> None:
    row = db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
    assert row is not None
    agent_admin.set_lead(db, None, asked.OWNER_P, asked.OWNER, name=name, revision=row["revision"])


def _change(name: str) -> Callable[[Database], None]:
    def change(db: Database) -> None:
        action, content = _request(db, name)
        _by_hand(db, action, **content)

    return change


def _make_again(db: Database) -> None:
    again = {"name": "second", "display_name": "S", "herdr_session": "s"}
    asked.as_owner(db, agent_admin.create_agent, **again)


# every road that takes access away, and the one that gives it back
ROADS: dict[str, tuple[Callable[[Database], None], Callable[[Database], None]]] = {
    what: (
        lambda db, switch=switch: switch(db, on=False),
        lambda db, switch=switch: switch(db, on=True),
    )
    for what, (switch, _) in SWITCHES.items()
} | {
    "right": (_change("no-right second alpha"), _change("right second alpha")),
    "membership": (_change("no-member second alpha"), _change("member second alpha")),
    "removed": (
        lambda db: agents.remove_agent(db, None, actor=asked.OWNER_P, name="second"),
        _make_again,
    ),
    "role": (lambda db: _lead(db, "second"), lambda db: _lead(db, "ops-lead")),
}


@pytest.mark.parametrize("road", ROADS)
def test_access_is_taken_away_also_when_the_open_requests_cannot_be_read(
    road: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    take, give = ROADS[road]

    def unreadable(_: Any) -> None:
        raise sqlite3.OperationalError("no such column")

    def database_gave_up(tx: Any) -> None:
        tx.conn.execute("ROLLBACK")
        raise sqlite3.OperationalError("disk I/O error")

    with closing(_world()) as db:
        if road in ("right", "membership"):
            give(db)
        _account(db, on=True)  # with the second admin that it needs

        def now() -> Any:
            accounts = db.query("SELECT principal_id, role, disabled FROM users ORDER BY 1")
            return _all(db), [tuple(row) for row in accounts]

        before = now()
        with monkeypatch.context() as broken:
            broken.setattr(request_ends, "_open", database_gave_up)
            with pytest.raises(sqlite3.Error):
                take(db)
            assert now() == before
            broken.setattr(request_ends, "_open", unreadable)
            if road == "role":  # it gives the role to the other one at the same time
                with pytest.raises(ApiError, match="could not be ended"):
                    take(db)
                return
            take(db)
            taken = now()
            assert taken != before
            with pytest.raises(ApiError, match="could not be ended, so nothing changed"):
                give(db)
            assert now() == taken
        give(db)


def test_a_request_ends_also_when_what_is_left_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(*_: Any) -> None:
        raise sqlite3.OperationalError("no such column")

    with closing(_world()) as db:
        _change("right second alpha")(db)
        request = Asked(db, _request(db, "no-right second alpha"))
        with monkeypatch.context() as broken:
            broken.setattr(request_ends, "_still_there", unreadable)
            _switch(db, "ops-lead", on=False)
        assert "has ended" in _chat(db, "ops-lead")
        _switch(db, "ops-lead", on=True)
        request.has_ended()


@pytest.mark.parametrize("read", ["state", "switched_off", "about"])
def test_nothing_is_carried_out_when_it_cannot_be_read(
    read: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_: Any) -> None:
        raise sqlite3.OperationalError("no such column")

    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        monkeypatch.setattr(request_ends, read, unreadable)
        request.has_ended()


@pytest.mark.parametrize("used", [[], ["second"]])
def test_no_other_chat_is_used_when_there_is_none_or_only_of_the_agent_itself(
    used: list[str],
) -> None:
    """An agent that nobody wrote with can still be removed; the page says what is still there."""
    with closing(_world()) as db:
        _change("right second alpha")(db)
        Asked(db, _request(db, "no-right second alpha"))
        for agent in used:
            _wrote_with(db, agent)
        chats = "SELECT t.agent_id, m.body_text FROM dm_threads t LEFT JOIN dm_messages m"
        chats += " ON m.thread_id = t.id WHERE t.agent_id != 'ops-lead' ORDER BY m.rowid"
        before = [tuple(r) for r in db.query(chats)]
        row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'ops-lead'")
        assert row is not None
        told = asked.as_owner(
            db, agent_admin.patch_agent, name="ops-lead", revision=row["revision"],
            changes={"disabled": True},
        )  # fmt: skip
        assert [still["agent"] for still in told] == ["second"]
        assert [tuple(r) for r in db.query(chats)] == before
