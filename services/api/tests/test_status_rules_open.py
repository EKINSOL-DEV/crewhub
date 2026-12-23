"""CL-853: a move asks ONE right, the ordinary one or the project's rule in its place. A rule can
open a move, and never what that kind of account may not do."""

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check as check
from crewhub_loops.auth.permission_roles import CONTRIBUTOR, ROLES
from crewhub_loops.auth.permission_transitions import MOVES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    board,
    event_visibility,
    grill,
    notifications,
    role_asks,
    role_contents,
    status_rules,
    stood_then,
)
from crewhub_loops.domain import tx as transactions
from crewhub_loops.domain.comments import create_comment
from crewhub_loops.domain.tickets import create_ticket, update_ticket
from test_role_contents_changes import save
from test_role_giving import db as db
from test_status_rules import PLAN, _in_force, _make, _move

CLOSE = "move:review>done:plain"


def _give(db: Database, who: str, *roles: str) -> None:
    """Only these roles, given by hand, in a revision of their own."""
    with db.write() as conn:
        (now,) = conn.execute("SELECT max(revision) + 1 FROM project_access_revisions").fetchone()
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',?,?,'save','ada','t')",
            (now, f"op{now}"),
        )
        conn.execute(
            "UPDATE project_roles SET to_rev=? WHERE principal_id=? AND to_rev IS NULL", (now, who)
        )
        for role in roles:
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1',?,?,'admin',?,NULL)", (who, role, now)
            )


def test_without_a_rule_a_move_asks_the_ordinary_right_and_a_rule_takes_its_place(
    db: Database,
) -> None:
    _give(db, "mate", "contributor", "reviewer")  # works and reviews, does not plan
    _move(db, "mate", _make(db), "planned")  # the roles are not on: as today
    _in_force(db)
    ticket = _make(db)
    for attempt in (
        lambda: _move(db, "mate", ticket, "planned"),
        lambda: _make(db, "mate", "planned"),
    ):
        with pytest.raises(ApiError, match="Your roles in this project do not allow this") as e:
            attempt()
        assert e.value.detail == {"reason": "no_role", "action": "ticket.move_plan"}
    save(db, rules={PLAN: "ticket.move_work"})
    _move(db, "mate", ticket, "planned")  # opened
    _make(db, "mate", "planned")
    with pytest.raises(ApiError, match="Your roles"):  # this move and no other
        _move(db, "mate", _make(db, "ada", "review"), "planned")


def test_no_rule_opens_what_a_kind_of_account_may_never_do() -> None:
    """Every kind, with every role in hand, under every rule: never more than the ceiling of the
    ordinary right of that change."""
    for change, standard in role_contents._EVERY_CHANGE.items():
        for kind in (*catalogue.KINDS, check.UNKNOWN):
            top = check.decide(standard, (kind,)).outcome
            for needs in (*role_contents.STATUS_ACTIONS, role_contents.NOBODY):
                rules = {change: needs} if change in role_contents.CHANGES else {}
                got = role_contents.decide_change(change, rules, (kind,), lambda _: ROLES).outcome
                assert role_contents._RANK[got] <= role_contents._RANK[top], (change, kind, needs)


def test_an_agent_closes_and_rejects_nothing_whatever_the_rules_say(db: Database) -> None:
    _give(db, "mate", "contributor", "planner", "reviewer")
    open_all = {c: "ticket.move_work" for c in role_contents.CHANGES}
    save(db, rules=open_all)
    _in_force(db)
    for more in ({}, {"resolution": "rejected", "reason": "No"}):
        ticket = _make(db, "ada", "review")
        with pytest.raises(ApiError) as e:
            board.move_ticket(
                db, None, ticket["id"], actor_id="mate", version=ticket["version"], status="done",
                after_id=None, **more,
            )  # fmt: skip
        assert e.value.code == "human_only_done"
    with pytest.raises(ApiError):
        _make(db, "mate", "done")


def test_an_admin_key_and_an_outsider_get_nothing_from_a_rule(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(db, rules={PLAN: "ticket.move_work"})
    _give(db, "mate", "contributor", "planner")
    _in_force(db)
    ticket = _make(db)
    for who in ("far", "rina"):  # no member; a restricted person
        with pytest.raises(ApiError, match="needs the right to move work"):
            _move(db, who, ticket, "planned")
    monkeypatch.setattr(caller, "by_admin_key", lambda who: who == "mate")
    with pytest.raises(ApiError, match="needs the right to move work"):
        _move(db, "mate", ticket, "planned")


def test_a_tie_stands_in_for_the_right_that_the_rule_names_and_opens_nothing_else(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that is no member and got the ticket from somebody of the project."""
    monkeypatch.setattr(stood_then, "standing", lambda *_: "another")
    _in_force(db)
    save(db, rules={PLAN: "ticket.close"})

    def given(status: str = "backlog", to: str = "far") -> sqlite3.Row:
        ticket = _make(db, "ada", status)
        with db.write() as conn:
            conn.execute("UPDATE tickets SET assignee_id = ? WHERE id = ?", (to, ticket["id"]))
        return ticket

    _move(db, "far", given("planned"), "in_progress")  # no rule for this one
    with pytest.raises(ApiError, match="needs the right to close tickets"):
        _move(db, "far", given(), "planned")
    save(db, rules={PLAN: "ticket.move_work"})
    _move(db, "far", given(), "planned")
    with pytest.raises(ApiError, match="needs the right to move work"):
        _move(db, "far", given(to="mate"), "planned")
    save(db, rules={PLAN: role_contents.NOBODY})
    with pytest.raises(ApiError, match="nobody can"):
        _move(db, "far", given(), "planned")
    save(db, rules={CLOSE: "ticket.move_work"})  # no agent closes, whatever its tie allows
    ticket, close = given("review"), ("review", "done", "plain")
    with transactions.write_tx(db) as tx:
        found = status_rules._judge(tx, "far", "pr_1", close, "move", given_in(tx, ticket))
        assert found is not None and (found.allowed, found.tie) == (False, None)


def given_in(tx: transactions.Tx, ticket: sqlite3.Row) -> sqlite3.Row:
    row = tx.query_one("SELECT * FROM tickets WHERE id = ?", (ticket["id"],))
    assert row is not None
    return row


@pytest.mark.parametrize("who", ["ada", "far"])
def test_a_move_that_is_taken_back_takes_its_answer_along_but_never_a_refusal(
    db: Database, who: str
) -> None:
    _in_force(db)
    ticket = _make(db)
    with transactions.write_tx(db) as tx:
        tx.execute("SAVEPOINT part")
        try:
            status_rules.require_move(tx, who, ticket, {**dict(ticket), "status": "planned"})  # type: ignore[arg-type]
        except ApiError:
            pass
        assert len(role_asks.answers(tx)) == 1
        tx.execute("ROLLBACK TO part")
        assert [a.refused for a in role_asks.answers(tx)] == ([] if who == "ada" else [True])


def test_a_rejection_has_no_rule_and_asks_its_ordinary_right(db: Database) -> None:
    _give(db, "sam", "contributor", "planner")
    _in_force(db)
    ticket = _make(db, "ada", "review")

    def reject(who: str) -> Any:
        return board.move_ticket(
            db, None, ticket["id"], actor_id=who, version=ticket["version"], status="done",
            after_id=None, resolution="rejected", reason="No",
        )  # fmt: skip

    with pytest.raises(ApiError) as e:
        reject("sam")
    assert e.value.detail == {"reason": "no_role", "action": "ticket.reject"}
    _give(db, "sam", "reviewer")
    reject("sam")


@pytest.fixture
def remembered(monkeypatch: pytest.MonkeyPatch) -> list[role_asks.Answer]:
    """What every write asked about a change of status."""
    seen: list[role_asks.Answer] = []
    ask = role_asks.ask_change

    def listen(tx: transactions.Tx, *args: Any) -> None:
        ask(tx, *args)
        seen.extend(role_asks.answers(tx)[-1:])

    monkeypatch.setattr(role_asks, "ask_change", listen)
    return seen


def test_on_log_a_move_is_judged_and_refused_by_nothing(
    db: Database, remembered: list[role_asks.Answer], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also who makes a ticket straight in another column and could not once the roles are on."""
    _give(db, "mate", "contributor")
    save(db, rules={"move:backlog>in_progress:open": "ticket.close"})
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_by,updated_at)"
            " VALUES ('roles_enforced','\"log\"','ada','t')"
        )
    _move(db, "mate", _make(db, "ada"), "planned")
    _make(db, "mate", "planned")
    _move(db, "mate", _make(db, "ada"), "in_progress")
    assert [(a.door, a.actor_id, a.action, a.allowed, a.own_rule) for a in remembered] == [
        ("move", "mate", "ticket.move_plan", False, False),
        ("create", "mate", "ticket.move_plan", False, False),
        ("move", "mate", "ticket.close", False, True),
    ]

    def broken(*_: object) -> None:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(role_contents, "status_rules", broken)
    _make(db, "mate", "review")
    assert (remembered[-1].why, remembered[-1].actor_id) == ("fault", "mate")


def test_rules_or_roles_that_cannot_be_read_save_nothing(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_force(db)
    ticket = _make(db)

    def broken(*_: object) -> None:
        raise RuntimeError("no such table: x")

    tries: tuple[Callable[[], Any], ...] = (
        lambda: _move(db, "sam", ticket, "planned"),
        lambda: _make(db, "sam", "planned"),
    )
    for where in ("role_contents.status_rules", "held_roles.roles_or_fault"):
        with monkeypatch.context() as patch:
            patch.setattr(f"crewhub_loops.domain.{where}", broken)
            for attempt in tries:
                with pytest.raises(ApiError, match="cannot be read, so nothing was saved") as e:
                    attempt()
                assert e.value.code == "roles_unreadable" and "table" not in e.value.message
    (row,) = db.query("SELECT status, version FROM tickets")
    assert tuple(row) == ("backlog", ticket["version"])


def test_the_standard_roles_move_everything_as_before(db: Database) -> None:
    """Contributor, Planner and Reviewer together: what every ordinary person holds."""
    _in_force(db)
    for (before, after, effect), action in MOVES.items():
        if before == "done" or before == after:
            continue
        more = {"resolution": "rejected", "reason": "No"} if effect == "rejected" else {}
        ticket = _make(db, "sam", before)
        moved = board.move_ticket(
            db, None, ticket["id"], actor_id="sam", version=ticket["version"], status=after,
            after_id=None, **more,
        )  # fmt: skip
        assert moved["status"] == after, action
        if after == "done" and not more:
            _move(db, "sam", moved, "backlog")


def test_a_ticket_straight_into_done_asks_its_own_right_and_beside_it_only_a_rule(
    db: Database,
) -> None:
    rule = {"move:backlog>done:plain": "ticket.reopen"}
    for roles, plain, ruled in (
        (["ticket.create_done"], True, False),
        (["ticket.close", "ticket.reopen"], False, False),  # the rule does not open it
        (["ticket.create_done", "ticket.reopen"], True, True),
    ):
        save(db, roles={"reviewer": roles}, rules={})
        if not db.query("SELECT 1 FROM global_features WHERE key='roles_enforced'"):
            _in_force(db)
        for rules, works in (({}, plain), (rule, ruled)):
            if rules:
                save(db, rules=rules)
            if works:
                assert _make(db, "sam", "done")["status"] == "done"
            else:
                with pytest.raises(ApiError) as e:
                    _make(db, "sam", "done")
                assert e.value.code == "forbidden"


def test_closed_for_everybody_is_no_new_ticket_in_done_either(db: Database) -> None:
    save(db, rules={"move:backlog>done:plain": "none"})
    _in_force(db)
    for who in ("ada", "sam"):
        with pytest.raises(ApiError, match="nobody can make a ticket directly in Done"):
            _make(db, who, "done")


def test_a_rule_opens_nothing_in_another_project_and_ends_when_it_is_taken_away(
    db: Database,
) -> None:
    _give(db, "mate", "contributor")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
        conn.execute("INSERT INTO agent_projects VALUES ('mate','pr_2','ada','t')")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_2',1,'other','save','ada','t')"
        )
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_2','mate','contributor','admin',1,NULL)"
        )
    save(db, rules={PLAN: "ticket.move_work"})
    _in_force(db)
    _move(db, "mate", _make(db), "planned")
    other = create_ticket(db, None, actor_id="mate", project="beta", title="Another")
    save(db, rules={})
    for ticket in (other, _make(db)):
        with pytest.raises(ApiError) as e:
            _move(db, "mate", ticket, "planned")
        assert e.value.detail == {"reason": "no_role", "action": "ticket.move_plan"}


def test_no_rule_names_ready_for_deploy_or_anything_of_intake(db: Database) -> None:
    assert {c.split(":")[0] for c in role_contents.CHANGES} == {"move"}
    assert not {a for a in role_contents.STATUS_ACTIONS if a.startswith("intake.")}
    assert "ticket.mark_ready" not in role_contents.STATUS_ACTIONS
    for change in ("intake:admit_planned", "ready:set", "create:done"):
        with pytest.raises(ApiError):
            save(db, rules={change: "ticket.move_work"})


QUESTION = "@sam QUESTION: may this go out?"
GONE = {
    "off": "UPDATE agents SET disabled = 1 WHERE principal_id = 'mate'",
    "out of the project": "DELETE FROM agent_projects WHERE agent_id = 'mate'",
    "out of the project, an operator": "DELETE FROM agent_projects WHERE agent_id = 'mate';"
    " UPDATE agents SET is_operator = 1 WHERE principal_id = 'mate'",
}


def _answered(
    db: Database, ask: bool, then: str = "", asker: str = "mate"
) -> tuple[list[bool], tuple[Any, ...]]:
    """sam may comment here and not move work, by their roles and no rule. They let a ticket in
    Review wait on themselves, `asker` asks them something, `then` happens, and sam answers. What
    the page is told, and: the status, the wait, the words kept, who hears the answer."""
    save(db, roles={"contributor": sorted(CONTRIBUTOR.actions - {"ticket.move_work"})})
    _give(db, "sam", "contributor")
    ticket = _make(db, "ada", "review", assignee_id="ada")
    key = str(ticket["id"])
    ticket = update_ticket(
        db, None, key, actor_id="sam", version=ticket["version"], changes={"waiting_on_id": "sam"}
    )
    if ask:
        create_comment(db, None, key, actor_id=asker, body={}, body_text=QUESTION)
    _in_force(db)
    with pytest.raises(ApiError, match="Your roles"):
        _move(db, "sam", ticket, "in_progress")
    if then:
        with db.write() as conn:
            for statement in then.split(";"):
                conn.execute(statement)
    said: list[bool] = []
    row = create_comment(
        db, None, key, actor_id="sam", body={}, body_text="Yes", when_it_stays=said.append
    )
    hears = db.query("SELECT recipient_id FROM deliveries WHERE comment_id = ?", (row["id"],))
    now = db.query_one("SELECT status, waiting_on_id FROM tickets WHERE id = ?", (key,))
    assert now is not None
    return said, (*now, row["body_text"], sorted(r["recipient_id"] for r in hears))


def test_an_answer_that_may_not_move_the_ticket_hands_it_back_to_who_asked(db: Database) -> None:
    said, stands = _answered(db, ask=True)
    assert said == [True]
    assert stands == ("review", "mate", "Yes", ["leader", "mate"])


@pytest.mark.parametrize("then", GONE.values(), ids=GONE.keys())
def test_when_who_asked_is_gone_the_lead_sees_that_the_ticket_lies_there(
    db: Database, then: str
) -> None:
    said, stands = _answered(db, ask=True, then=then)
    assert said == [False]
    assert stands == ("review", "leader", "Yes", ["leader"])


@pytest.mark.parametrize(("ask", "who"), [(True, "sam"), (False, "system")])
def test_a_wait_that_goes_to_the_lead_by_itself_was_put_there_by_nobody(
    db: Database, ask: bool, who: str
) -> None:
    """The history says who gave a wait, and what crewhub does by itself gives no access."""
    _, (_, waits_on, *_) = _answered(db, ask=ask)
    last = db.query_one(
        "SELECT actor_id, new FROM ticket_history WHERE field = 'waiting_on' ORDER BY id DESC"
    )
    assert last is not None and tuple(last) == (who, f'"{waits_on}"')


@pytest.mark.parametrize("ask", [True, False])
def test_a_lead_that_was_replaced_before_the_answer_gets_nothing(db: Database, ask: bool) -> None:
    """Also when the old one had asked: it works here no longer, so the new one goes on."""
    replaced = "UPDATE projects SET lead_id = 'mate' WHERE id = 'pr_1'"
    said, stands = _answered(db, ask=ask, then=replaced, asker="leader")
    assert (said, stands) == ([False], ("review", "mate", "Yes", ["mate"]))


def test_when_nobody_asked_the_lead_sees_it_too(db: Database) -> None:
    said, stands = _answered(db, ask=False)
    assert (said, stands) == ([False], ("review", "leader", "Yes", ["leader"]))


@pytest.mark.parametrize(
    ("then", "goes_on"),
    [("", "boss"), ("UPDATE users SET disabled = 1 WHERE principal_id = 'boss'", "leader")],
    ids=["still here", "gone"],
)
def test_a_person_who_asked_gets_the_wait_too(db: Database, then: str, goes_on: str) -> None:
    said, stands = _answered(db, ask=True, asker="boss", then=then)
    assert (said, stands[:2]) == ([goes_on == "boss"], ("review", goes_on))


def test_when_the_lead_is_off_too_the_human_admins_hear_it_and_nobody_else_sees_who(
    db: Database,
) -> None:
    off = "UPDATE agents SET disabled = 1 WHERE principal_id IN ('mate', 'leader')"
    said, stands = _answered(db, ask=True, then=off)
    assert (said, stands) == ([False], ("review", None, "Yes", []))
    events = db.query(
        "SELECT seq, type, actor_id AS aid, ticket_id AS tid, payload FROM events"
        " WHERE type = 'ticket.updated' ORDER BY seq DESC LIMIT 1"
    )
    hear = {who for who in ("boss", "sam", "rina") if notifications.relevance(db, who, events)}
    assert hear == {"boss"}
    assert "boss" in events[0]["payload"]
    assert "boss" not in str(event_visibility.sent_payload(events[0], history=True))


def test_a_held_ticket_tells_no_admin_either(db: Database) -> None:
    held = "UPDATE agents SET disabled = 1 WHERE principal_id = 'leader';"
    _answered(db, ask=False, then=held + " UPDATE tickets SET held_at = 't'")
    last = db.query_one(
        "SELECT payload FROM events WHERE type = 'ticket.updated' ORDER BY seq DESC"
    )
    assert last is not None and "tells" not in last["payload"]


def test_a_word_beside_an_open_card_does_not_answer_it(db: Database) -> None:
    save(db, roles={"contributor": sorted(CONTRIBUTOR.actions - {"ticket.move_work"})})
    _give(db, "sam", "contributor")
    ticket = _make(db, "ada", "review")
    key = str(ticket["id"])
    changes = {"waiting_on_id": "sam"}
    update_ticket(db, None, key, actor_id="sam", version=ticket["version"], changes=changes)
    grill.post_questions(db, None, key, actor_id="leader", questions=["Which?"], addressee="sam")
    _in_force(db)

    def stands() -> tuple[Any, ...]:
        row = db.query_one("SELECT status, waiting_on_id FROM tickets WHERE id = ?", (key,))
        assert row is not None
        return tuple(row)

    said: list[bool] = []
    create_comment(
        db, None, key, actor_id="sam", body={}, body_text="Soon", when_it_stays=said.append
    )
    assert (said, stands()) == ([False], ("review", "sam"))
    grill.answer(db, None, key, 1, actor_id="sam", text="The first")
    assert stands() == ("review", "leader")
