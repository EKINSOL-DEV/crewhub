"""CL-853: who may let an agent in by naming it, assigning it a ticket or waiting on it: only somebody who could work in
the project then, and still can (`domain/stood_then.py`). A tie never gives a tie."""

import itertools
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import test_permission_parity as parity
from crewhub_loops import timeutil
from crewhub_loops.api import ordinary_read
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller, write_boundary
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_admin,
    agents,
    left_asker,
    notifications,
    outside,
    restriction,
    role_asks,
    status_rules,
    stood_then,
    ties,
)
from crewhub_loops.domain.agents import MEMBERS_ADD, MEMBERS_REMOVE
from crewhub_loops.domain.tx import write_tx
from owner_id import OWNER_ID
from roles_stand import roles_off_during
from test_permission_parity import OUTSIDER, PROJECT, PROJECT_LEAD, WHO, World, give, membership
from test_permission_parity import world as world
from test_standing_roles import OWNER as ADA
from test_standing_roles import STEPS, seed_from_the_mapping
from test_standing_roles import World as Standings
from test_ties import (
    AGENT,
    OWNER,
    as_outsider,
    assigned,
    change,
    of,
    ok,
    release_for,
    say,
    state,
    switched_off,
    switched_on,
    to_comment,
)
from test_ties import roles as roles

A, B = AGENT, OUTSIDER  # A is a member until a test takes it out; B never is
NAME_B, NAME_A = f"What do you say, @{B.id}?", f"What do you say, @{A.id}?"


TICKS = itertools.count()  # one for the module: it never goes back between two tests


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """No two things in the same millisecond: there crewhub takes the strict side."""
    real = timeutil.utcnow
    monkeypatch.setattr(timeutil, "utcnow", lambda: real() + timedelta(milliseconds=next(TICKS)))


@pytest.fixture(autouse=True)
def back(world: World) -> Iterator[None]:  # noqa: F811
    yield
    member(world, A, True)
    membership(world, B.id, False)


def member(w: World, who: Any, yes: bool, slug: str = PROJECT) -> None:
    """Over the real road, which writes its audit line."""
    s = state(w)
    agents.set_membership(
        s.db, s.bus, who.id, slug, member=yes, actor_id=OWNER_ID, owner_user_id=OWNER_ID
    )


def tie(w: World, who: Any, key: str, action: str = "comment.create") -> tuple[Any, Any]:
    """(the tie, or why there is almost one) of this agent with this ticket."""
    on = ("ticket", str(of(w, key)["id"]))
    with write_tx(state(w).db) as tx:
        return ties.held(tx, who.id, action, on), ties.almost(tx, who.id, action, on)


def person(w: World, **how: Any) -> Principal:
    made = parity.new_person(w, **how)
    return Principal(made["id"], "user", "p", "session", role="member")


# -- a tie never gives a tie ---------------------------------------------------------------------


def test_two_agents_from_outside_do_not_let_each_other_in(
    world: World,  # noqa: F811
    roles: dict[str, Any],  # noqa: F811
) -> None:
    key = world.ticket()
    old = ok(say(world, key))["comment"]["id"]
    # its own old comment is still its own; the name that it writes there now is nobody's word
    ok(as_outsider(world, roles, ("PATCH", f"/api/comments/{old}", {"bodyMarkdown": NAME_B})))
    membership(world, A.id, False)
    assert tie(world, B, key) == (None, "outsider")
    ok(say(world, key, B, NAME_A))  # and the same in a new comment
    assert tie(world, A, key) == (None, "outsider")
    ok(say(world, key, OWNER, NAME_B))
    assert tie(world, B, key)[0] == "mention"


def test_a_name_that_was_put_in_an_old_comment_counts_from_that_moment(world: World) -> None:  # noqa: F811
    key = world.ticket()
    old = ok(say(world, key, A, "Hello"))["comment"]["id"]
    member(world, A, False)
    give(world, key, A)  # it may still work on this ticket
    ok(world.send(A, "PATCH", f"/api/comments/{old}", json={"bodyMarkdown": NAME_B}))
    member(world, A, True)
    assert tie(world, B, key) == (None, "outsider")


@pytest.mark.parametrize("field", ["assigneeId", "waitingOnId"])
def test_an_agent_that_only_has_a_tie_gives_none(world: World, field: str) -> None:  # noqa: F811
    key = assigned(world)
    membership(world, A.id, False)
    assert tie(world, A, key)[0] == "assignee"
    ok(change(world, key, A, **{field: B.id}))
    assert tie(world, B, key) == (None, "outsider")
    membership(world, A.id, True)
    other = world.ticket()
    ok(change(world, other, A, **{field: B.id}))
    assert tie(world, B, other)[0] == {"assigneeId": "assignee"}.get(field, "waiting_on")


def test_a_milestone_of_somebody_who_could_not_work_here_is_no_tie(world: World) -> None:  # noqa: F811
    db = state(world).db
    for giver, expected in ((B.id, (None, "outsider")), (OWNER.id, ("milestone_owner", None))):
        ms = parity.milestone(world, A.id)
        with write_tx(db) as tx:
            tx.emit(
                "milestone.updated",
                actor_id=giver,
                project_id=ms["projectId"] if "projectId" in ms else project_id(world),
                payload={
                    "milestoneId": ms["id"],
                    "changed": ["ownerId"],
                    "old": {"ownerId": None},
                    "new": {"ownerId": A.id},
                },
            )
            on = ("milestone", ms["id"])
            asked = (tx, A.id, "milestone.members", on)
            assert (ties.held(*asked), ties.almost(*asked)) == expected


def project_id(w: World) -> str:
    return str(state(w).db.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))["id"])


# -- at the moment itself, and still -------------------------------------------------------------


def test_who_gave_it_and_left_gives_no_tie_any_more_and_the_agent_is_told(
    world: World,  # noqa: F811
    roles: dict[str, Any],  # noqa: F811
) -> None:
    key = world.ticket()
    ok(change(world, key, A, assigneeId=B.id))
    assert tie(world, B, key)[0] == "assignee"
    member(world, A, False)
    assert tie(world, B, key) == (None, "left")
    got = world_send(world, roles, B, to_comment(key))
    assert got.status_code == 403
    assert got.json()["error"]["message"].endswith(
        " Whoever asked you to do this can no longer work in this project."
        " Somebody of the project must ask you again."
    )
    assert roles["answers"][-1].almost == "left"
    member(world, A, True)
    assert tie(world, B, key)[0] == "assignee"


def world_send(w: World, now: dict[str, Any], who: Any, write: Any) -> Any:
    now.update(at="on", answers=())
    method, url, body = write
    try:
        return w.send(who, method, url, json=body)
    finally:
        now["at"] = "off"


def test_a_member_that_was_away_gave_nothing_in_between(world: World) -> None:  # noqa: F811
    before, between = world.ticket(), world.ticket()
    ok(say(world, before, A, NAME_B))
    member(world, A, False)
    with roles_off_during(state(world).db):  # with the roles on it could not write this
        ok(say(world, between, A, NAME_B))
    member(world, A, True)
    assert tie(world, B, before)[0] == "mention"
    assert tie(world, B, between) == (None, "outsider")


def test_on_a_finished_ticket_the_agent_is_told_who_can_open_it(
    world: World,  # noqa: F811
    roles: dict[str, Any],  # noqa: F811
) -> None:
    key = world.ticket()
    give(world, key, B)
    ok(world.move(key, "done", OWNER))
    got = world_send(world, roles, B, to_comment(key))
    assert got.status_code == 403
    assert got.json()["error"]["message"].endswith(
        " This ticket is finished or archived. Somebody of the project must open it again first."
    )
    assert tie(world, B, key, "ticket.reopen") == (None, "closed")


@pytest.fixture(params=["left", "closed"])
def lost(request: pytest.FixtureRequest, world: World) -> str:  # noqa: F811
    """A ticket with which B had a tie; now it would be told one of the two sentences."""
    key = world.ticket()
    if request.param == "left":
        ok(change(world, key, A, assigneeId=B.id))
        member(world, A, False)
    else:
        give(world, key, B)
        ok(world.move(key, "done", OWNER))
    return key


def test_an_agent_that_may_read_the_ticket_is_told_why(
    world: World,  # noqa: F811
    roles: dict[str, Any],  # noqa: F811
    lost: str,
) -> None:
    """Red on the day that reading is limited to members: then the sentence has to follow."""
    ok(world.send(B, "GET", f"/api/tickets/{lost}"))
    got = world_send(world, roles, B, to_comment(lost))
    assert got.status_code == 403 and "Somebody of the project must" in got.text


@pytest.mark.parametrize("how", ["ask", "move"])
def test_whoever_may_not_read_it_gets_the_answer_of_a_ticket_that_does_not_exist(
    world: World,  # noqa: F811
    roles: dict[str, Any],  # noqa: F811
    lost: str,
    how: str,
) -> None:
    """A key that reads only its own projects writes nothing today: so asked behind the route."""
    row, limited = of(world, lost), caller.current.set(replace(B, reader=True))
    roles["at"] = "on"
    try:
        with pytest.raises(ApiError) as said, write_tx(state(world).db) as tx:
            stood = tx.query_one("SELECT * FROM tickets WHERE id = ?", (row["id"],))
            if how == "move":
                status_rules.require_move(tx, B.id, stood, {**dict(stood), "status": "review"})  # type: ignore[arg-type]
            on = ("ticket", str(row["id"]))
            role_asks.ask(tx, B.id, "comment.create", stood["project_id"], on=on)
    finally:
        roles["at"] = "off"
        caller.current.reset(limited)
    missing = world.send(B, "GET", "/api/tickets/CL-999999")
    assert (said.value.code, said.value.message) == ("not_found", "Ticket not found")
    assert missing.status_code == 404 and missing.json()["error"]["message"] == said.value.message


def test_at_the_write_boundary_only_the_words_change(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    lost: str,
) -> None:
    """The same status, code and record as before, still refused; and who may not read the ticket
    gets the answer of one that does not exist."""
    monkeypatch.setattr(write_boundary, "_mode", lambda _: "on")
    hits: list[Any] = []
    recorder = SimpleNamespace(submit=hits.append)
    monkeypatch.setattr(write_boundary, "recorder_of", lambda _: recorder)

    def tries(key: str) -> list[Any]:
        """A comment, a change of the text and a move."""
        body = {"version": of(world, lost)["version"]}
        new = {**body, "title": "Another"}
        move = {**body, "status": "review", "afterId": None}
        url = f"/api/tickets/{key}"
        return [
            world.send(B, *to_comment(key)[:2], json=to_comment(key)[2]),
            world.send(B, "PATCH", url, json=new),
            world.send(B, "POST", f"{url}/move", json=move),
        ]

    before = of(world, lost)
    told = tries(lost)
    recorded, hits[:] = list(hits), []
    why = write_boundary._why
    monkeypatch.setattr(write_boundary, "_why", lambda *_: None)
    plain = tries(lost)
    assert recorded == hits and len(hits) == 3
    assert of(world, lost) == before
    for new, old in zip(told, plain, strict=True):
        mine, was = new.json()["error"], old.json()["error"]
        assert (new.status_code, {**mine, "message": ""}) == (
            old.status_code,
            {**was, "message": ""},
        )
        assert mine["message"] in {s.strip() for s in role_asks.LOST.values()}
        assert was["code"] == "not_a_member" and was["message"].startswith("You can read this, but")
    monkeypatch.setattr(write_boundary, "_why", why)
    monkeypatch.setattr(ordinary_read, "can_read", lambda *_: False)
    for hidden, missing in zip(tries(lost), tries("CL-999999"), strict=True):
        assert hidden.status_code == missing.status_code == 404 and hidden.json() == missing.json()


def test_at_the_write_boundary_the_words_are_only_for_what_would_help(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent that was only named could only comment; and nobody gets the comment of another."""
    key = world.ticket()
    theirs = ok(say(world, key, OWNER, NAME_B))["comment"]["id"]
    ok(world.move(key, "done", OWNER))
    monkeypatch.setattr(write_boundary, "_mode", lambda _: "on")
    new = {"version": of(world, key)["version"], "title": "Another"}
    words = [
        world.send(B, method, url, json=body).json()["error"]["message"]
        for method, url, body in (
            to_comment(key),
            ("PATCH", f"/api/tickets/{key}", new),
            ("PATCH", f"/api/comments/{theirs}", {"bodyMarkdown": "Mine"}),
        )
    ]
    assert words[0] == role_asks.LOST["closed"].strip()
    assert all(w.startswith("You can read this, but you cannot") for w in words[1:])


def test_a_fault_while_the_words_are_looked_for_leaves_the_refusal_as_it_was(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    lost: str,
) -> None:
    monkeypatch.setattr(write_boundary, "_mode", lambda _: "on")
    monkeypatch.setattr(ties, "almost", lambda *_: 1 / 0)
    method, url, body = to_comment(lost)
    got = world.send(B, method, url, json=body)
    assert (got.status_code, got.json()["error"]["code"]) == (404, "not_a_member")


# -- removed is removed --------------------------------------------------------------------------


def _reopened(w: World, who: Any) -> tuple[str, ...]:
    """On a finished ticket the name of the agent stays when it is removed."""
    key = w.ticket()
    give(w, key, who)
    ok(w.move(key, "done", OWNER))
    return ("ticket.edit_text", "ticket", key)


def _by_automation(w: World, who: Any) -> tuple[str, ...]:
    membership(w, who.id, True)
    rule = switched_on(w, who)
    key = made_by(w, OWNER)
    switched_off(w, rule)
    if who is B:
        membership(w, B.id, False)
    ok(w.move(key, "done", OWNER))
    return ("ticket.edit_text", "ticket", key)


def _named(w: World, who: Any) -> tuple[str, ...]:
    key = w.ticket()
    ok(say(w, key, OWNER, f"Look, @{who.id}"))
    return ("comment.create", "ticket", key)


def _described(w: World, who: Any) -> tuple[str, ...]:
    body = {"project": PROJECT, "title": "Please", "bodyMarkdown": f"Look, @{who.id}"}
    key = ok(w.send(OWNER, "POST", "/api/tickets", json=body))["ticket"]["key"]
    return ("comment.create", "ticket", key)


def _waited(w: World, who: Any) -> tuple[str, ...]:
    key = w.ticket()
    ok(change(w, key, waitingOnId=who.id))
    return ("comment.create", "ticket", key)


def _milestone(w: World, who: Any) -> tuple[str, ...]:
    made = parity.milestone(w, PROJECT_LEAD)
    return ("milestone.members", "milestone", _owner(w, made["id"], who.id))


def _owner(w: World, milestone: str, who: str) -> str:
    row = state(w).db.query_one("SELECT revision FROM milestones WHERE id = ?", (milestone,))
    body = {"revision": row["revision"], "ownerId": who}
    ok(w.admin("PATCH", f"/api/milestones/{milestone}", json=body))
    return milestone


def _release(w: World, who: Any) -> tuple[str, ...]:
    return ("release.edit", "release", str(release_for(w, who)["id"]))


def _open_again(w: World, key: str) -> None:
    if of(w, key)["status"] == "done":
        ok(w.move(key, "in_progress", OWNER))


def _again(w: World, how: str, thing: str) -> None:
    """The same is asked of the agent once more, after it was removed."""
    if how in ("assigned", "by an automation"):
        ok(change(w, thing, assigneeId=PROJECT_LEAD))
        ok(change(w, thing, assigneeId=A.id))
    elif how in ("named", "in the description"):
        ok(say(w, thing, OWNER, NAME_A))
    elif how == "waited for":
        ok(change(w, thing, waitingOnId=None))
        ok(change(w, thing, waitingOnId=A.id))
    elif how == "milestone":
        _owner(w, _owner(w, thing, PROJECT_LEAD), A.id)
    else:
        row = state(w).db.query_one("SELECT revision FROM releases WHERE id = ?", (thing,))
        body = {"revision": row["revision"]}
        ok(w.admin("POST", f"/api/releases/{thing}/publish-request", json=body))


GIVEN: dict[str, Callable[[World, Any], tuple[str, ...]]] = {
    "assigned": _reopened,
    "by an automation": _by_automation,
    "named": _named,
    "in the description": _described,
    "waited for": _waited,
    "milestone": _milestone,
    "release": _release,
}


def of_release(w: World, release: str) -> str:
    """The short name of its project."""
    row = state(w).db.query_one(
        "SELECT p.slug FROM projects p JOIN releases r ON r.project_id = p.id WHERE r.id = ?",
        (release,),
    )
    return str(row["slug"])


def holds(w: World, who: Any, given: tuple[str, ...]) -> bool:
    action, kind, thing = given
    if kind == "ticket":
        _open_again(w, thing)
        thing = str(of(w, thing)["id"])
    with write_tx(state(w).db) as tx:
        return ties.held(tx, who.id, action, (kind, thing)) is not None


@pytest.mark.parametrize("how", GIVEN)
def test_what_was_given_before_a_removal_is_over_until_it_is_asked_again(
    world: World,  # noqa: F811
    how: str,
) -> None:
    given, slug = GIVEN[how](world, A), PROJECT
    if how == "release":  # each release of this world has a project of its own
        slug = of_release(world, given[2])
        member(world, A, False)
        assert holds(world, A, given)  # taken out of a project that this is not about
        member(world, A, True, slug)
    member(world, A, False, slug)
    assert not holds(world, A, given)
    _again(world, how, given[2])
    assert holds(world, A, given)


@pytest.mark.parametrize("how", GIVEN)
def test_for_an_agent_that_was_never_a_member_nothing_changes(
    world: World,  # noqa: F811
    how: str,
) -> None:
    given = GIVEN[how](world, B)
    member(world, A, False)  # somebody else is removed
    assert holds(world, B, given)


def _lead(w: World, who: str) -> None:
    row = state(w).db.query_one("SELECT revision FROM projects WHERE slug = ?", (PROJECT,))
    body = {"leadId": who, "revision": row["revision"]}
    ok(w.admin("PATCH", f"/api/projects/{PROJECT}", json=body))


@pytest.mark.parametrize("stays", [False, True], ids=["gone", "still a member"])
def test_a_lead_that_is_replaced_is_out_unless_it_is_a_member_too(
    world: World,  # noqa: F811
    stays: bool,
) -> None:
    """No line of a removal is written for it: it was in the project as its lead only."""
    member(world, A, stays)
    _lead(world, A.id)
    try:
        key = world.ticket()
        ok(say(world, key, OWNER, NAME_A))
        assert tie(world, A, key)[0] == "mention"
        _lead(world, PROJECT_LEAD)
        assert tie(world, A, key) == (("mention", None) if stays else (None, "removed"))
        ok(say(world, key, OWNER, NAME_A))
        assert tie(world, A, key)[0] == "mention"
    finally:
        _lead(world, PROJECT_LEAD)


@pytest.mark.parametrize("back_as", ["lead", "member"])
def test_a_replaced_lead_that_is_back_has_only_what_it_is_asked_after_it_went(
    world: World,  # noqa: F811
    back_as: str,
) -> None:
    member(world, A, False)
    _lead(world, A.id)
    try:
        before, after = world.ticket(), world.ticket()
        ok(say(world, before, OWNER, NAME_A))
        _lead(world, PROJECT_LEAD)
        ok(say(world, after, OWNER, NAME_A))
        if back_as == "lead":
            _lead(world, A.id)
        else:
            member(world, A, True)
        assert tie(world, A, before) == (None, "removed")
        assert tie(world, A, after)[0] == "mention"
        ok(say(world, before, OWNER, NAME_A))
        assert tie(world, A, before)[0] == "mention"
    finally:
        _lead(world, PROJECT_LEAD)


def _operator(w: World, value: bool) -> None:
    db = state(w).db
    row = db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (A.id,))
    agent_admin.set_agent_flag(
        db,
        state(w).bus,
        replace(OWNER, id=OWNER_ID),
        OWNER_ID,
        name=A.id,
        flag="is_operator",
        value=value,
        revision=int(row["revision"]),
    )


def test_an_operator_that_is_one_no_more_keeps_what_it_was_asked(world: World) -> None:  # noqa: F811
    """That takes it out of no project; it was asked by name, on this one ticket."""
    member(world, A, False)
    _operator(world, True)
    try:
        key = world.ticket()
        ok(say(world, key, OWNER, NAME_A))
        _lead(world, A.id)
        _lead(world, PROJECT_LEAD)  # an operator is in the project without being its lead
        assert tie(world, A, key)[0] == "mention"
    finally:
        _operator(world, False)
    assert tie(world, A, key)[0] == "mention"


def test_its_own_comment_stays_its_own_after_a_removal(world: World) -> None:  # noqa: F811
    old = ok(say(world, world.ticket(), A, "Mine"))["comment"]["id"]
    member(world, A, False)
    with write_tx(state(world).db) as tx:
        assert ties.held(tx, A.id, "comment.edit_own", ("comment", old)) == "own_comment"


def test_a_release_asks_again_when_its_lead_is_chosen_again(world: World) -> None:  # noqa: F811
    release = release_for(world, A)
    url, db = f"/api/releases/{release['id']}", state(world).db
    slug = of_release(world, release["id"])
    member(world, A, True, slug)
    member(world, A, False, slug)
    given = ("release.edit", "release", str(release["id"]))
    assert not holds(world, A, given)
    for lead in (WHO["designated_lead"].id, A.id):
        row = db.query_one("SELECT revision FROM releases WHERE id = ?", (release["id"],))
        body = {"revision": row["revision"], "requestedLeadId": lead}
        ok(world.admin("PATCH", url, json=body))
    assert holds(world, A, given)


def test_an_old_comment_that_is_changed_after_the_removal_asks_nothing_again(
    world: World,  # noqa: F811
) -> None:
    """Only its last text is kept, so nobody can tell whether the name was in it before."""
    key = world.ticket()
    old = ok(say(world, key, OWNER, NAME_A))["comment"]["id"]
    member(world, A, False)
    ok(world.send(OWNER, "PATCH", f"/api/comments/{old}", json={"bodyMarkdown": f"{NAME_A} Yes?"}))
    assert tie(world, A, key) == (None, "removed")


# -- per field: who counts, and an outsider that tries it -------------------------------------------

LEAD = WHO["designated_lead"]
_COMMENTS = ("comment.create", "ticket")
Try = tuple[Any, tuple[str, ...]]  # the agent that would be let in, and to what


def described(w: World, text: str = "Nothing") -> str:
    body = {"project": PROJECT, "title": "T", "bodyMarkdown": text}
    return str(ok(w.send(OWNER, "POST", "/api/tickets", json=body))["ticket"]["key"])


def rewritten(w: World, key: str, by: Any, text: str = NAME_A) -> None:
    ok(change(w, key, by, bodyMarkdown=text))


def _assigning(w: World, key: str, by: Any) -> Try:
    ok(change(w, key, by, assigneeId=A.id))
    return A, ("ticket.edit_text", "ticket", key)


def _waiting_on(w: World, key: str, by: Any) -> Try:
    ok(change(w, key, by, waitingOnId=A.id))
    return A, (*_COMMENTS, key)


def _in_a_comment(w: World, key: str, by: Any) -> Try:
    ok(say(w, key, by, NAME_A))
    return A, (*_COMMENTS, key)


def _in_a_description(w: World, key: str, by: Any) -> Try:
    rewritten(w, key, by)
    return A, (*_COMMENTS, key)


def _in_a_description_again(w: World, key: str, by: Any) -> Try:
    """After somebody of the project named it there, and took the name out."""
    rewritten(w, key, OWNER)
    rewritten(w, key, OWNER, "Nothing")
    return _in_a_description(w, key, by)


def _new_subticket(w: World, key: str, by: Any, **more: Any) -> str:
    body = {"project": PROJECT, "title": "Part", "parent": key, **more}
    return str(ok(w.send(by, "POST", "/api/tickets", json=body))["ticket"]["key"])


def _subticket_assigned(w: World, key: str, by: Any) -> Try:
    membership(w, A.id, True)  # a new ticket goes to members only
    part = _new_subticket(w, key, by, assigneeId=A.id)
    membership(w, A.id, False)
    return A, ("ticket.edit_text", "ticket", part)


def _subticket_waiting(w: World, key: str, by: Any) -> Try:
    return A, (*_COMMENTS, _new_subticket(w, key, by, waitingOnId=A.id))


def _subticket_described(w: World, key: str, by: Any) -> Try:
    return A, (*_COMMENTS, _new_subticket(w, key, by, bodyMarkdown=NAME_A))


def _signed(w: World, statement: str, *values: str) -> None:
    """These roads refuse an outsider today: so done by a person, with the other name under it."""
    with state(w).db.write() as conn:
        assert conn.execute(statement, values).rowcount == 1


def _milestone_owner(w: World, key: str, by: Any) -> Try:
    ms = _owner(w, parity.milestone(w)["id"], A.id)
    _signed(
        w,
        "UPDATE events SET actor_id = ? WHERE type = 'milestone.updated'"
        " AND json_extract(payload, '$.milestoneId') = ?",
        by.id,
        ms,
    )
    return A, ("milestone.members", "milestone", ms)


def hand_over(w: World, by: Any = OWNER) -> str:
    """A milestone that was made without an owner, handed over to `LEAD`."""
    ms = parity.milestone(w)
    ticket = parity.held_ticket(w, ms)
    body = {
        "revision": ms["revision"],
        "recipientId": LEAD.id,
        "tickets": [{"id": ticket["id"], "version": ticket["version"]}],
        "requestId": f"request-{next(TICKS)}",
    }
    ok(w.send(by, "POST", f"/api/milestones/{ms['key']}/handoff", json=body))
    return str(ms["id"])


def _milestone_handed_over(w: World, key: str, by: Any) -> Try:
    ms = hand_over(w)
    _signed(w, "UPDATE milestone_handoffs SET created_by = ? WHERE milestone_id = ?", by.id, ms)
    return LEAD, ("milestone.members", "milestone", ms)


def _release_lead(w: World, key: str, by: Any) -> Try:
    release = str(release_for(w, A)["id"])
    _signed(
        w,
        "UPDATE events SET actor_id = ? WHERE type = 'release.updated'"
        " AND json_extract(payload, '$.releaseId') = ?",
        by.id,
        release,
    )
    return A, ("release.edit", "release", release)


FIELDS: dict[str, Callable[[World, str, Any], Try]] = {
    "assigning": _assigning,
    "waiting on": _waiting_on,
    "a comment": _in_a_comment,
    "the description": _in_a_description,
    "the description, again": _in_a_description_again,
    "a subticket, assigned": _subticket_assigned,
    "a subticket, waiting on": _subticket_waiting,
    "a subticket, its description": _subticket_described,
    "a milestone, its owner": _milestone_owner,
    "a milestone, handed over": _milestone_handed_over,
    "a release, its lead": _release_lead,
}


@pytest.mark.parametrize("field", FIELDS)
def test_an_outsider_with_a_tie_lets_nobody_in_by_any_field(world: World, field: str) -> None:  # noqa: F811
    """The list of docs/permissions.md, per field. The same done by a person of the project counts."""
    membership(world, A.id, False)
    for by, counts in ((B, False), (OWNER, True)):
        key = described(world)
        give(world, key, B)
        with roles_off_during(state(world).db):  # with them on, B could not do it
            who, given = FIELDS[field](world, key, by)
        assert holds(world, who, given) is counts, by.id


def test_what_an_outsider_writes_on_a_card_lets_nobody_in(world: World) -> None:  # noqa: F811
    membership(world, A.id, False)
    key = described(world)
    give(world, key, B)
    ok(world.send(B, "POST", f"/api/tickets/{key}/grill", json={"questions": [NAME_A]}))
    ok(world.admin("POST", f"/api/tickets/{key}/grill/1/answer", json={"text": "This one"}))
    world.admin("POST", f"/api/tickets/{key}/grill/send")
    assert of(world, key)["waitingOn"]["id"] == B.id
    assert tie(world, A, key)[0] is None


# -- who wrote the name in the description, and when ----------------------------------------------


def test_a_name_in_the_description_counts_from_when_it_was_written_there(world: World) -> None:  # noqa: F811
    old, new = described(world, NAME_A), described(world)
    member(world, A, False)
    rewritten(world, old, OWNER, f"{NAME_A} Please.")
    assert tie(world, A, old) == (None, "removed")  # the name stood there before
    rewritten(world, new, OWNER)
    assert tie(world, A, new)[0] == "mention"


def test_after_many_changes_it_is_still_known_who_wrote_the_name(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    membership(world, A.id, False)
    theirs, ours = described(world), described(world)
    give(world, theirs, B)
    rewritten(world, theirs, B)
    rewritten(world, ours, OWNER)
    for n in range(12):
        for key in (theirs, ours):
            rewritten(world, key, OWNER, f"{NAME_A} {n}")
    assert tie(world, A, theirs) == (None, "outsider")
    assert tie(world, A, ours)[0] == "mention"
    monkeypatch.setattr(write_boundary, "MENTION_BODY_REVISIONS", 12)  # further back is not read
    assert tie(world, A, ours)[0] is None


def test_a_change_of_which_the_earlier_text_was_not_kept_is_nobodys(world: World) -> None:  # noqa: F811
    key = described(world, NAME_A)
    assert tie(world, A, key)[0] == "mention"
    with write_tx(state(world).db) as tx:  # as before crewhub kept them
        tx.add_history(_id(tx, key), OWNER.id, "body", "a", "b")
    assert tie(world, A, key)[0] is None


def _id(tx: Any, key: str) -> str:
    return str(tx.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"])


def test_an_assignment_that_the_history_does_not_show_is_nobodys(world: World) -> None:  # noqa: F811
    key = world.ticket()
    ok(change(world, key, assigneeId=B.id))
    with write_tx(state(world).db) as tx:
        tx.execute("UPDATE tickets SET assignee_id = ? WHERE key = ?", (A.id, key))
    assert tie(world, A, key, "ticket.edit_text")[0] is None


# -- a milestone, from who handed it over ----------------------------------------------------------


def owns(w: World, ms: str) -> bool:
    return holds(w, LEAD, ("milestone.members", "milestone", ms))


def test_a_milestone_counts_from_who_handed_it_over_and_when(world: World) -> None:  # noqa: F811
    ms = hand_over(world)
    member(world, LEAD, True)
    member(world, LEAD, False)
    assert not owns(world, ms)
    assert owns(world, hand_over(world))  # made and handed over after the removal

    maker = person(world)
    late = hand_over(world)
    _signed(
        world,
        "UPDATE events SET actor_id = ? WHERE type = 'milestone.created'"
        " AND json_extract(payload, '$.milestoneId') = ?",
        maker.id,
        late,
    )
    with write_tx(state(world).db) as tx:
        tx.execute("UPDATE users SET disabled = 1 WHERE principal_id = ?", (maker.id,))
    assert owns(world, late)  # whoever only made it does not matter


def test_a_milestone_that_was_handed_over_and_taken_back_is_no_tie(world: World) -> None:  # noqa: F811
    ms = hand_over(world)
    assert owns(world, ms)
    _signed(world, "UPDATE milestone_handoffs SET withdrawn_at = 't' WHERE milestone_id = ?", ms)
    assert not owns(world, ms)


def test_a_milestone_that_an_agent_hands_over_to_itself_is_no_tie(world: World) -> None:  # noqa: F811
    ms = hand_over(world)
    _signed(
        world, "UPDATE milestone_handoffs SET created_by = ? WHERE milestone_id = ?", LEAD.id, ms
    )
    assert not owns(world, ms)


# -- a card from before the removal ----------------------------------------------------------------


def _card(w: World, who: Any, **more: Any) -> str:
    key = _child(w, **more) if more else described(w)
    give(w, key, who)
    ok(w.send(who, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Which one?"]}))
    return key


def _child(w: World, parent: str) -> str:
    body = {"project": PROJECT, "title": "A part", "parent": parent}
    return str(ok(w.admin("POST", "/api/tickets", json=body))["ticket"]["key"])


def _answered(w: World, key: str) -> None:
    ok(w.admin("POST", f"/api/tickets/{key}/grill/1/answer", json={"text": "This one"}))
    w.admin("POST", f"/api/tickets/{key}/grill/send")


def test_the_answer_to_a_card_from_before_the_removal_asks_nothing_again(world: World) -> None:  # noqa: F811
    """crewhub gives that wait back by itself; the person answered, and did not ask the agent back."""
    key = _card(world, A)
    member(world, A, False)
    _answered(world, key)
    assert tie(world, A, key)[0] is None
    _signed(
        world,
        "UPDATE ticket_grill SET sent_at = ? WHERE ticket_id = ?",
        timeutil.iso_after(-6),
        _id(state(world).db, key),
    )
    ok(change(world, key, waitingOnId=A.id))  # a moment later somebody asks it
    assert tie(world, A, key)[0] == "waiting_on"

    asked_now = _card(world, A)  # as an outsider with a tie
    ok(change(world, asked_now, assigneeId=None))  # only the wait is left
    _answered(world, asked_now)
    assert tie(world, A, asked_now)[0] == "waiting_on"


def test_a_wait_that_such_a_card_gave_back_earlier_is_no_tie(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """From before crewhub left the wait off: it still stands on the ticket."""
    monkeypatch.setattr(left_asker, "gone", lambda *_: False)
    key = _card(world, A)
    member(world, A, False)
    _answered(world, key)
    assert of(world, key)["waitingOn"]["id"] == A.id
    assert tie(world, A, key)[0] is None


# -- and the ticket does not stay lying there -------------------------------------------------------


def lines(w: World, key: str) -> int:
    return int(
        state(w).db.query_one(
            "SELECT count(*) AS n FROM comments c JOIN tickets t ON t.id = c.ticket_id"
            " WHERE t.key = ? AND c.author_id = 'system' AND c.body_text = ?",
            (key, left_asker.LINE),
        )["n"]
    )


def told(w: World, key: str) -> tuple[list[str], set[str]]:
    """The agents that get a line of it, and the people that see a notice, of whom nobody follows
    this ticket."""
    db = state(w).db
    ticket = _id(db, key)
    agents_ = [
        str(row["recipient_id"])
        for row in db.query(
            "SELECT d.recipient_id FROM deliveries d JOIN comments c ON c.id = d.comment_id"
            " WHERE c.ticket_id = ? AND c.body_text = ?",
            (ticket, left_asker.LINE),
        )
    ]
    events = db.query(
        "SELECT seq, type, actor_id AS aid, ticket_id AS tid, payload FROM events"
        " WHERE ticket_id = ? AND json_extract(payload, '$.askerLeft') IS NOT NULL",
        (ticket,),
    )
    people = {
        str(u["principal_id"])
        for u in db.query("SELECT principal_id FROM users WHERE disabled = 0")
        if u["principal_id"] != OWNER.id and notifications.relevance(db, u["principal_id"], events)
    }
    return agents_, people


def test_the_answer_to_an_agent_that_left_waits_on_nobody_and_the_lead_hears_of_it_once(
    world: World,  # noqa: F811
) -> None:
    key = _card(world, A)
    ok(world.send(A, "POST", f"/api/tickets/{key}/grill", json={"questions": ["And when?"]}))
    member(world, A, False)
    ok(change(world, key, assigneeId=None))  # the lead does not have this ticket
    _answered(world, key)
    ok(world.admin("POST", f"/api/tickets/{key}/grill/2/answer", json={"text": "Now"}))
    world.admin("POST", f"/api/tickets/{key}/grill/send")
    assert of(world, key)["waitingOn"] is None
    assert lines(world, key) == 1
    assert told(world, key) == ([PROJECT_LEAD], set())
    assert tie(world, A, key)[0] is None and tie(world, B, key)[0] is None


def test_without_a_lead_that_hears_it_the_human_admins_do(world: World) -> None:  # noqa: F811
    admin = person(world, role="admin")
    other = person(world)
    db = state(world).db
    for lead, people in ((PROJECT_LEAD, None), (other.id, {other.id})):
        key = _card(world, A)
        member(world, A, False)
        with write_tx(db) as tx:
            tx.execute("UPDATE projects SET lead_id = ? WHERE slug = ?", (lead, PROJECT))
            tx.execute("UPDATE agents SET disabled = 1 WHERE principal_id = ?", (PROJECT_LEAD,))
        _answered(world, key)
        with write_tx(db) as tx:
            tx.execute("UPDATE projects SET lead_id = ? WHERE slug = ?", (PROJECT_LEAD, PROJECT))
            tx.execute("UPDATE agents SET disabled = 0 WHERE principal_id = ?", (PROJECT_LEAD,))
        got = told(world, key)
        assert got[0] == []
        if people is None:
            assert admin.id in got[1] and other.id not in got[1]
        else:
            assert got[1] == people
        member(world, A, True)


def _left(w: World, *, lead_on: bool = True, held: bool = False) -> str:
    """A card of an agent that is taken out before the answer. `held`: under a held ticket, because
    a held ticket itself takes no answer."""
    key = _card(w, A, **({"parent": w.ticket()} if held else {}))
    member(w, A, False)
    ok(change(w, key, assigneeId=None))
    if held:
        db = state(w).db
        _signed(
            w,
            "UPDATE tickets SET held_at = 't' WHERE id = (SELECT parent_id FROM tickets WHERE id = ?)",
            _id(db, key),
        )
    with write_tx(state(w).db) as tx:
        sql = "UPDATE agents SET disabled = ? WHERE principal_id = ?"
        tx.execute(sql, (int(not lead_on), PROJECT_LEAD))
    try:
        _answered(w, key)
    finally:
        with write_tx(state(w).db) as tx:
            tx.execute(sql, (0, PROJECT_LEAD))
    return key


@pytest.mark.parametrize("reader", ["a member", "a requester", "an agent from outside", "an admin"])
def test_no_reader_of_the_events_sees_who_left_or_who_is_told(
    world: World,  # noqa: F811
    reader: str,
) -> None:
    admin = person(world, role="admin")
    who = {
        "a member": lambda: person(world),
        "a requester": lambda: person(world, restricted=True),
        "an agent from outside": lambda: B,
        "an admin": lambda: OWNER,
    }[reader]()
    key = _left(world, lead_on=False)
    stored = state(world).db.query_one(
        "SELECT seq, payload FROM events WHERE ticket_id = ?"
        " AND json_extract(payload, '$.askerLeft') IS NOT NULL",
        (_id(state(world).db, key),),
    )
    assert admin.id in stored["payload"]
    read = 0
    for url in (
        f"/api/events?since={stored['seq'] - 1}&limit=5",
        "/api/activity?limit=20",
        f"/api/tickets/{key}/activity",
    ):
        got = world.send(who, "GET", url)
        read += got.status_code == 200 and "comment.created" in got.text
        for hidden in ("askerLeft", "tells", admin.id):
            assert hidden not in got.text, url
    if reader != "a requester":
        assert read


def test_who_left_again_after_a_new_question_is_said_again(world: World) -> None:  # noqa: F811
    key = _left(world)
    member(world, A, True)
    ok(change(world, key, assigneeId=A.id))
    ok(world.send(A, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Again?"]}))
    member(world, A, False)
    ok(change(world, key, assigneeId=None))
    ok(world.admin("POST", f"/api/tickets/{key}/grill/2/answer", json={"text": "Now"}))
    world.admin("POST", f"/api/tickets/{key}/grill/send")
    assert lines(world, key) == 2
    assert told(world, key)[0] == [PROJECT_LEAD, PROJECT_LEAD]


@pytest.mark.parametrize("lead_on", [True, False])
def test_under_a_held_ticket_the_line_stands_and_nobody_is_told(
    world: World,  # noqa: F811
    lead_on: bool,
) -> None:
    person(world, role="admin")
    key = _left(world, lead_on=lead_on, held=True)
    assert lines(world, key) == 1
    assert told(world, key) == ([], set())


@pytest.mark.parametrize("how", ["never away", "back again", "asked again"])
def test_an_agent_that_can_go_on_gets_the_wait_and_no_line(world: World, how: str) -> None:  # noqa: F811
    key = _card(world, A)
    if how != "never away":
        member(world, A, False)
    if how == "back again":
        member(world, A, True)
    elif how == "asked again":
        ok(change(world, key, assigneeId=A.id))
    _answered(world, key)
    assert of(world, key)["waitingOn"]["id"] == A.id
    assert lines(world, key) == 0


def test_an_agent_that_was_taken_out_since_hears_so(
    world: World,  # noqa: F811
    roles: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = world.ticket()
    ok(say(world, key, OWNER, NAME_A))
    member(world, A, False)
    words = (
        "You were taken out of this project after you were asked to do this."
        " Somebody of the project must ask you again."
    )
    got = world_send(world, roles, A, to_comment(key))
    assert got.status_code == 403 and got.json()["error"]["message"].endswith(f" {words}")
    monkeypatch.setattr(write_boundary, "_mode", lambda _: "on")
    got = world.send(A, *to_comment(key)[:2], json=to_comment(key)[2])
    assert got.status_code == 404 and got.json()["error"]["message"] == words
    monkeypatch.setattr(ordinary_read, "can_read", lambda *_: False)
    hidden = world.send(A, *to_comment(key)[:2], json=to_comment(key)[2])
    assert hidden.json()["error"]["message"] == "Ticket not found"


# -- a person ------------------------------------------------------------------------------------

ROADS: dict[str, Callable[[World, Principal], str]] = {}


def road(name: str) -> Callable[..., Any]:
    return lambda f: ROADS.setdefault(name, f)


@road("a name in a comment")
def _comment(w: World, who: Principal) -> str:
    key = w.ticket()
    ok(say(w, key, who, NAME_B))
    return key


@road("a name in a description")
def _request(w: World, who: Principal) -> str:
    body = {"project": PROJECT, "title": "Please", "bodyMarkdown": NAME_B}
    return str(ok(w.send(who, "POST", "/api/tickets", json=body))["ticket"]["key"])


@road("an assignment")
def _assignment(w: World, who: Principal) -> str:
    key = w.ticket()
    ok(change(w, key, who, assigneeId=B.id))
    return key


@road("the answer to a card")
def _answer(w: World, who: Principal) -> str:
    body = {"project": PROJECT, "title": "Please"}  # the card asks who made the ticket
    key = str(ok(w.send(who, "POST", "/api/tickets", json=body))["ticket"]["key"])
    give(w, key, B)
    ok(w.send(B, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Which one?"]}))
    assert of(w, key)["waitingOn"]["id"] == who.id
    ok(w.send(who, "POST", f"/api/tickets/{key}/grill/1/answer", json={"text": "This one"}))
    w.send(who, "POST", f"/api/tickets/{key}/grill/send")
    assert of(w, key)["waitingOn"]["id"] == B.id
    with write_tx(state(w).db) as tx:  # only the wait is left
        tx.execute("UPDATE tickets SET assignee_id = ? WHERE key = ?", (PROJECT_LEAD, key))
    return key


@pytest.mark.parametrize("by", ROADS)
def test_somebody_restricted_lets_no_agent_in(world: World, by: str) -> None:  # noqa: F811
    who = person(world)
    assert tie(world, B, ROADS[by](world, who))[0] is not None
    limited = person(world, restricted=True)
    with roles_off_during(state(world).db):  # with them on, a restricted person cannot do it
        key = ROADS[by](world, limited)
    assert tie(world, B, key) == (None, "outsider")
    with write_tx(state(world).db) as tx:
        restriction.write_event(tx, limited.id, "cleared", "op1", OWNER_ID)
    assert tie(world, B, key) == (None, "outsider")  # it was written while they were


def test_who_is_restricted_later_lets_nobody_in_any_more(world: World) -> None:  # noqa: F811
    who = person(world)
    key = _comment(world, who)
    with write_tx(state(world).db) as tx:
        restriction.write_event(tx, who.id, "set", "op2", OWNER_ID)
    assert tie(world, B, key) == (None, "left")


def test_the_words_of_a_request_are_not_those_of_who_accepted_it(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = _request(world, OWNER)
    assert tie(world, B, key)[0] == "mention"
    monkeypatch.setattr(outside, "tickets", lambda _, ids: frozenset(ids))
    assert tie(world, B, key)[0] is None
    ok(change(world, key, OWNER, bodyMarkdown="Nobody"))
    ok(change(world, key, OWNER, bodyMarkdown=NAME_B))  # somebody of the project names it now
    assert tie(world, B, key)[0] == "mention"


def test_a_card_gives_the_wait_back_for_a_comment_until_somebody_takes_the_ticket_away(
    world: World,  # noqa: F811
) -> None:
    key = world.ticket()
    give(world, key, B)
    ok(world.send(B, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Which one?"]}))
    ok(world.admin("POST", f"/api/tickets/{key}/grill/1/answer", json={"text": "This one"}))
    world.admin("POST", f"/api/tickets/{key}/grill/send")
    ticket = of(world, key)
    assert ticket["waitingOn"]["id"] == B.id
    with write_tx(state(world).db) as tx:
        wait = next(t for t in ties.TIES if t.name == "waiting_on")
        assert wait.actions == {"comment.create"} and wait.holds(tx, B.id, ticket["id"])
    ok(change(world, key, assigneeId=PROJECT_LEAD))
    assert of(world, key)["waitingOn"] is not None  # it still stands there, and gives nothing
    assert tie(world, B, key)[0] is None


# -- every change leaves the line that is read ---------------------------------------------------

# scripts/standing-writers.txt, for the facts that `stood_then` reads -> the line that it leaves.
LEAVES = {
    "auth/store.py::_change_account | users: disabled, role": "audit users.update",
    "auth/store.py::add_account | users: new": "principals.created_at",
    "domain/agent_admin.py::- | agents: is_operator": "audit agents.operator",
    "domain/agent_admin.py::create_agent_rows | agents: new": "principals.created_at",
    "domain/agents.py::_delete_agent_rows | agent_projects: gone": "none: read as never a member",
    "domain/agents.py::set_membership | agent_projects: gone, new": "audit membership.*",
    "domain/projects.py::apply_project_update | projects: ?": "event project.updated",
    "domain/projects.py::create_project_tx | projects: new": "projects.created_at",
    "seed/config_loader.py::insert_agent | agents: new": "principals.created_at",
    "seed/config_loader.py::insert_project | projects: new": "projects.created_at",
}
NOT_READ = {  # what the account may do besides, or whether it is on: `standing` asks that of now
    "auth/agents.py::set_disabled_in_tx | agents: disabled",
    "domain/agent_admin.py::_make_lead | agents: is_crewhub_lead",
    "domain/agents.py::_delete_agent_rows | agents: gone",
    "domain/rights.py::grant_right | agent_rights: new",
    "domain/rights.py::revoke_right | agent_rights: revoked_at, revoked_by",
}
ROOT = Path(__file__).resolve().parents[3]


def test_every_writer_of_a_standing_is_known_here() -> None:
    """A new writer needs a line in that list (its own check says so) and is red here until somebody says what it leaves."""
    lines = (ROOT / "scripts" / "standing-writers.txt").read_text().splitlines()
    listed = {line.rsplit(" | ", 1)[0] for line in lines if line and not line.startswith("#")}
    assert listed == set(LEAVES) | NOT_READ


# CL-965: this ONE statement, in this one file. What it may take is held by test_event_cleanup.py.
OLD_HINTS = 'f"DELETE FROM events WHERE seq IN ({_OLDEST})"'


def test_what_is_read_is_never_changed_or_thrown_away(project_db: Database) -> None:
    source = ROOT / "services" / "api" / "src" / "crewhub_loops"
    wrong = re.compile(r"(DELETE\s+FROM|UPDATE)\s+(main\.)?(events|audit_entries)\b", re.I)
    read = {p: p.read_text() for p in source.rglob("*.py")}
    cleanup = source / "domain" / "event_cleanup.py"
    read[cleanup] = read[cleanup].replace(OLD_HINTS, "", 1)
    texts = read.items()
    named = [(p, text) for p, text in texts if "audit_entries" in text or "events" in text]
    assert len(named) > 50 and not [str(p) for p, text in named if wrong.search(text)]
    locked = {
        (row["tbl_name"], word)
        for row in project_db.query("SELECT tbl_name, sql FROM sqlite_schema WHERE type='trigger'")
        for word in ("UPDATE", "DELETE")
        if f"BEFORE {word} ON" in row["sql"]
    }
    for table in (
        "audit_entries",
        "restriction_events",
        "project_access_revisions",
        "project_roles",
    ):
        assert {(table, "UPDATE"), (table, "DELETE")} <= locked, table


def test_the_past_reads_as_it_was_after_every_road(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every road that changes a standing, one after the other, with the time going on. After each of them it is noted who
    could work in the project; at the end the past has to say the same."""
    start, ticks = datetime.now(UTC), itertools.count()
    monkeypatch.setattr(timeutil, "utcnow", lambda: start + timedelta(seconds=next(ticks)))
    w = Standings(project_db)
    w.auth.update_user("ada", display_name="Ada", acting="ada")  # the first line of the audit
    steps: dict[str, Callable[[Standings], None]] = {
        **{
            k: v
            for k, v in STEPS.items()
            if k != "settings file" and "filed" not in v.__code__.co_consts
        },
        "person on": lambda w: w.auth.update_user("sam", disabled=False, acting="ada"),
        "the first roles": lambda w: seed_from_the_mapping(w.app, ADA, timeutil.now_iso()),
        "role gone": lambda w: no_role(w, "sam"),
        "role back": lambda w: roles_back(w, "sam"),
        "restricted": lambda w: event(w, "sam", "set"),
        "no longer": lambda w: event(w, "sam", "cleared"),
        "member again": lambda w: w.member("mate", True),
        "no member again": lambda w: w.member("mate", False),
        "agent later": lambda w: w.agent("crew"),
        "operator again": lambda w: w.operator("crew", True),
        "and its end": lambda w: w.operator("crew", False),
        "new person later": lambda w: w.person("kim"),
        "admin later": lambda w: w.role("kim", "admin"),
        "no admin later": lambda w: w.role("kim", "member"),
    }
    seen: list[tuple[str, str, dict[str, bool]]] = []
    for name, step in steps.items():
        step(w)
        seen.append((name, timeutil.now_iso(), able(project_db)))
    of_sam = {name: truth.get("sam") for name, _, truth in seen}
    crew = [truth["crew"] for name, _, truth in seen if name in ("operator again", "and its end")]
    assert crew == [True, False]
    assert (of_sam["role gone"], of_sam["role back"], of_sam["restricted"]) == (False, True, False)
    for name, at, truth in seen:
        found = {who: stood_then.could_work(project_db, who, "pr_1", at) for who in truth}
        assert found == truth, name


def event(w: Standings, who: str, what: Any) -> None:
    with write_tx(w.db) as tx:
        restriction.write_event(tx, who, what, "op", "ada")


def roles_back(w: Standings, who: str) -> None:
    with write_tx(w.db) as tx:
        restriction.standing_given(tx, who, actor_id="ada", action=MEMBERS_ADD)


def no_role(w: Standings, who: str) -> None:
    with write_tx(w.db) as tx:
        restriction.end_roles(tx, who, actor_id="ada", action=MEMBERS_REMOVE)


def able(db: Database) -> dict[str, bool]:
    """Who can work in the project NOW, from the rows as they stand, written out apart."""
    seeded = db.query_one("SELECT 1 FROM project_access_seed") is not None
    out = {}
    for row in db.query(
        "SELECT p.id, u.role, a.is_operator, (SELECT lead_id FROM projects WHERE id = 'pr_1') AS lead,"
        " EXISTS (SELECT 1 FROM agent_projects m WHERE m.agent_id = p.id AND m.project_id = 'pr_1') AS member,"
        " EXISTS (SELECT 1 FROM project_roles r WHERE r.principal_id = p.id AND r.project_id = 'pr_1'"
        "  AND r.to_rev IS NULL AND r.role IN ('contributor', 'planner')) AS works,"
        " coalesce((SELECT event FROM restriction_events e WHERE e.principal_id = p.id"
        "  ORDER BY seq DESC LIMIT 1), '') AS limited"
        " FROM principals p LEFT JOIN users u ON u.principal_id = p.id"
        " LEFT JOIN agents a ON a.principal_id = p.id WHERE p.created_at < 'A'"
    ):
        if row["role"] is not None:
            free = row["limited"] != "set"
            out[row["id"]] = free and (row["role"] == "admin" or not seeded or bool(row["works"]))
        else:
            out[row["id"]] = bool(row["member"] or row["is_operator"] or row["lead"] == row["id"])
    return out


# -- what nobody can tell is no tie --------------------------------------------------------------


def test_what_is_older_than_what_crewhub_kept_or_has_a_gap_is_a_no(
    world: World,  # noqa: F811
) -> None:
    db, project = state(world).db, project_id(world)
    first = db.query_one("SELECT ts FROM audit_entries ORDER BY id LIMIT 1")["ts"]
    now = timeutil.now_iso()
    lead = db.query_one("SELECT lead_id FROM projects WHERE id = ?", (project,))["lead_id"]
    assert stood_then.could_work(db, lead, project, now)
    assert stood_then.could_work(db, OWNER_ID, project, now)
    for who in (lead, OWNER_ID, A.id):
        assert not stood_then.could_work(
            db, who, project, "2020-01-01T00:00:00.000Z" if first > "2021" else "2000"
        )
    with write_tx(
        db
    ) as tx:  # an event of another lead than the one that stands there: one is missing
        tx.execute("SAVEPOINT was")
        tx.emit(
            "project.updated",
            actor_id=OWNER_ID,
            project_id=project,
            payload={"changed": ["leadId"], "old": {"leadId": lead}, "new": {"leadId": B.id}},
        )
        assert not stood_then._lead(tx, lead, project, now)
        assert not stood_then._lead(tx, B.id, project, now)
        tx.execute("ROLLBACK TO was")


BEGAN = ("account", "oldest line", "membership")


@pytest.mark.parametrize("what", BEGAN)
def test_each_fact_that_began_later_is_a_no(project_db: Database, what: str) -> None:
    """Each apart: the rows as they stand say yes, and only this one is younger than the moment."""
    at, who = "2024-01-01T00:00:00.000Z", "leader"
    made = {k: f"{2024 if k == what else 2023}-06-01T00:00:00.000Z" for k in BEGAN}
    with write_tx(project_db) as tx:
        tx.execute("UPDATE principals SET created_at = ? WHERE id = ?", (made["account"], who))
        tx.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            " VALUES (?, 'pr_1', 'ada', ?)",
            (who, made["membership"]),
        )
        tx.execute(
            "INSERT INTO audit_entries (ts, actor_id, action) VALUES (?, 'ada', 'x')",
            (made["oldest line"],),
        )
        assert stood_then.could_work(tx, who, "pr_1", "2025") is True
        assert stood_then.could_work(tx, who, "pr_1", at) is False


def test_who_is_switched_off_lets_nobody_in_any_more(world: World) -> None:  # noqa: F811
    who = person(world)
    key = _comment(world, who)
    assert tie(world, B, key)[0] == "mention"
    with write_tx(state(world).db) as tx:
        tx.execute("UPDATE users SET disabled = 1 WHERE principal_id = ?", (who.id,))
    assert tie(world, B, key) == (None, "left")


# -- an automation that assigns: from its first cause --------------------------------------------


def sends_to_b(w: World) -> dict[str, Any]:
    """An automation sends a ticket only to a member: B is one for as long as it is on."""
    membership(w, B.id, True)
    return switched_on(w, B)


def off_again(w: World, rule: dict[str, Any]) -> None:
    switched_off(w, rule)
    membership(w, B.id, False)


def made_by(w: World, who: Any) -> str:
    body = {"project": PROJECT, "title": "New"}
    return str(ok(w.send(who, "POST", "/api/tickets", json=body))["ticket"]["key"])


def test_an_automation_counts_unless_the_agent_or_an_outsider_set_it_off(world: World) -> None:  # noqa: F811
    rule = sends_to_b(world)
    by_person, by_member = made_by(world, OWNER), made_by(world, A)
    with roles_off_during(state(world).db):  # neither has a role to make one
        by_itself = made_by(world, B)
        by_requester = made_by(world, person(world, restricted=True))
    off_again(world, rule)
    assert all(of(world, k)["assignee"]["id"] == B.id for k in (by_person, by_itself, by_requester))
    assert tie(world, B, by_person) == ("assignee_by_automation", None)
    assert tie(world, B, by_member) == ("assignee_by_automation", None)
    assert tie(world, B, by_itself) == (None, "automation")
    assert tie(world, B, by_requester) == (None, "outsider")
    member(world, A, False)
    assert tie(world, B, by_member) == (None, "left")
    member(world, A, True)
    with write_tx(state(world).db) as tx:  # and the boundary counts it apart as well
        ticket = tx.query_one("SELECT * FROM tickets WHERE key = ?", (by_person,))
        said = write_boundary.judge(tx, B, project_id(world), ticket, comment_only=False)
    assert said == write_boundary.Verdict(True, "assignee_by_automation")


@pytest.mark.parametrize("links", [2, 3])
def test_a_chain_of_automations_is_followed_to_its_first_cause(world: World, links: int) -> None:  # noqa: F811
    """An automation sets off no other today. Should one ever do, the event it answers says so."""
    rule = sends_to_b(world)
    by_person = made_by(world, OWNER)
    with roles_off_during(state(world).db):  # B has no role to make one
        by_itself = made_by(world, B)
    off_again(world, rule)
    db = state(world).db
    for key, expected in ((by_person, "assignee_by_automation"), (by_itself, None)):
        ticket = of(world, key)["id"]
        for n in range(links - 1):  # another automation in front of the first run of this ticket
            with write_tx(db) as tx:
                run = tx.query_one(
                    "SELECT id, event_seq, ts FROM automation_runs WHERE ticket_id = ?"
                    " ORDER BY event_seq LIMIT 1",
                    (ticket,),
                )
                earlier, front = run["event_seq"], f"ru_{ticket}_{n}"
                flag = {"automation": {"id": rule["id"], "name": "x"}}
                between = tx.emit(
                    "ticket.updated", actor_id="system", ticket_id=ticket, payload=flag
                )
                tx.execute(
                    "INSERT INTO automation_runs (id, automation_id, project_id, ticket_id, event_seq, ts, outcome)"
                    " SELECT ?, automation_id, project_id, ticket_id, -event_seq - ?, ts, 'ok'"
                    " FROM automation_runs WHERE id = ?",
                    (front, n, run["id"]),
                )
                tx.emit(
                    "automation.ran",
                    actor_id="system",
                    ticket_id=ticket,
                    payload={"runId": front, "automationId": rule["id"], **flag},
                )
                tx.execute(
                    "UPDATE automation_runs SET event_seq = ? WHERE id = ?", (between, run["id"])
                )
                tx.execute(
                    "UPDATE automation_runs SET event_seq = ? WHERE id = ?", (earlier, front)
                )
        assert tie(world, B, key)[0] == expected
    ticket = of(world, by_person)["id"]
    with write_tx(db) as tx:  # and a chain with a piece missing cannot be told
        tx.execute("UPDATE automation_runs SET event_seq = -999 WHERE event_seq = ?", (earlier,))
        tx.execute(
            "UPDATE automation_runs SET event_seq = -998 WHERE ticket_id = ? AND id LIKE 'ru_%_0'",
            (ticket,),
        )
    assert tie(world, B, by_person) == (None, "automation")


def test_an_automation_that_an_agent_changed_last_counts_only_after_a_person_switches_it_on(
    world: World,  # noqa: F811
) -> None:
    rule = sends_to_b(world)
    db = state(world).db

    def revised(by: str, before: str, after: str) -> None:
        with write_tx(db) as tx:
            tx.execute(
                "INSERT INTO automation_revisions (automation_id, version, actor_id, ts, before_json, after_json)"
                " VALUES (?, 9, ?, ?, json_object('state', ?), json_object('state', ?))",
                (rule["id"], by, timeutil.now_iso(), before, after),
            )

    first = made_by(world, OWNER)
    revised(A.id, "on", "on")
    second = made_by(world, OWNER)
    revised(OWNER_ID, "on", "on")  # a person saves something else: that switches nothing on
    third = made_by(world, OWNER)
    revised(OWNER_ID, "off", "on")
    fourth = made_by(world, OWNER)
    off_again(world, rule)
    assert [tie(world, B, k)[0] for k in (first, second, third, fourth)] == [
        "assignee_by_automation",
        None,
        None,
        "assignee_by_automation",
    ]


def test_an_assignment_by_an_automation_ends_like_every_other(world: World) -> None:  # noqa: F811
    rule = sends_to_b(world)
    key = made_by(world, OWNER)
    off_again(world, rule)
    assert tie(world, B, key)[0] == "assignee_by_automation"
    ok(change(world, key, assigneeId=PROJECT_LEAD))
    assert tie(world, B, key) == (None, None)


def test_an_automation_set_off_by_no_person_cannot_be_told(world: World) -> None:  # noqa: F811
    """The quiet job, for one: nobody did anything at that moment."""
    rule = sends_to_b(world)
    key = made_by(world, OWNER)
    off_again(world, rule)
    ticket = of(world, key)["id"]
    with write_tx(state(world).db) as tx:
        quiet = tx.emit("ticket.quiet", actor_id="system", ticket_id=ticket, payload={})
        tx.execute("UPDATE automation_runs SET event_seq = ? WHERE ticket_id = ?", (quiet, ticket))
    assert tie(world, B, key) == (None, "automation")


# -- a wait that crewhub gives to the lead by itself -----------------------------------------------


@pytest.mark.parametrize("stays", [False, True], ids=["gone", "still a member"])
@pytest.mark.parametrize("by", ["system", OWNER.id], ids=["crewhub", "a person"])
def test_a_lead_that_is_replaced_keeps_a_wait_only_when_a_person_gave_it(
    world: World,  # noqa: F811
    by: str,
    stays: bool,
) -> None:
    """After an answer that may not move the ticket, it waits on the lead, and nobody asked the lead
    (`comments._wait_answered`)."""
    member(world, A, stays)
    _lead(world, A.id)
    try:
        key = described(world)
        with write_tx(state(world).db) as tx:
            tx.execute("UPDATE tickets SET waiting_on_id = ? WHERE key = ?", (A.id, key))
            tx.add_history(_id(tx, key), by, "waiting_on", None, A.id)
    finally:
        _lead(world, PROJECT_LEAD)
    assert tie(world, A, key)[0] == ("waiting_on" if stays and by != "system" else None)
