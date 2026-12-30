"""CL-853: the ticket, comment and card routes ask the roles for exactly the action that the list of routes names.
The requests are those of the parity table: the real routes, in memory. Moving a ticket is the status rules' part."""

import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from crewhub_loops.api import ordinary_read
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.permission_roles import Role
from crewhub_loops.domain import deliveries, held_roles, project_access, role_asks, ties
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.fault_record import MAYBE_SAVED, NOTHING_SAVED
from test_permission_parity import (
    META,
    MODE_WHO,
    OTHER,
    PROBES,
    PROJECT,
    VARIANT_PROBES,
    WHO,
    World,
    milestone,
    set_mode,
)
from test_permission_parity import world as world

Send = Callable[[World, Any], Any]
T = "/api/tickets"
R = T + "/{ref}"


@dataclass(frozen=True)
class Case:
    road: tuple[str, str]
    action: str
    send: Send
    who: str = "member"


def probed(road: tuple[str, str], action: str, who: str = "member", state: str = "") -> Case:
    """The parity table's own request for this action, in the state in which this caller may do it."""
    names = META[action].states
    best = state or (names[0] if names else None)
    return Case(road, action, lambda w, p: PROBES[action](w, p, best), who)


def erased(road: tuple[str, str]) -> Case:
    send = VARIANT_PROBES["comment.erase_text:question-and-report-roads"]
    return Case(road, "comment.erase_text", lambda w, p: send(w, p, None, road), "admin")


def made(got: Any) -> dict[str, Any]:
    assert got.status_code in (200, 201), got.text
    return dict(got.json())


def unblock(w: World, who: Any) -> Any:
    key, other = w.ticket(), w.ticket()
    made(w.admin("POST", f"{T}/{key}/blockers", json={"by": other}))
    return w.send(who, "DELETE", f"{T}/{key}/blockers/{other}")


def linked(w: World, who: Any) -> Any:
    return w.send(who, "POST", f"{T}/{w.ticket()}/links", json=to(w))


def to(w: World) -> dict[str, str]:
    return {"type": "ticket", "ref": w.ticket()}


def unlink(w: World, who: Any) -> Any:
    key = w.ticket()
    link = made(w.admin("POST", f"{T}/{key}/links", json=to(w)))["link"]["id"]
    return w.send(who, "DELETE", f"{T}/{key}/links/{link}")


def archive_done(w: World, who: Any) -> Any:
    key = w.done()
    row = w.client.app.state.chl.db.query_one("SELECT id, version FROM tickets WHERE key=?", (key,))
    body = {"tickets": [{"id": row["id"], "version": row["version"]}]}
    return w.send(who, "POST", f"/api/projects/{PROJECT}/archive-done", json=body)


def send_answers(w: World, who: Any) -> Any:
    key = w.ticket()
    made(w.patch(key, WHO["admin"], assigneeId=WHO["agent"].id))
    made(w.send(WHO["agent"], "POST", f"{T}/{key}/grill", json={"questions": ["Why?", "How?"]}))
    made(w.admin("POST", f"{T}/{key}/grill/1/answer", json={"text": "So"}))
    return w.send(who, "POST", f"{T}/{key}/grill/send")


def with_rules(w: World, who: Any) -> Any:
    rules = {"ruleOverrides": {"review_delta_only": False}}
    return w.send(who, "POST", T, json={"project": PROJECT, "title": "P", **rules})


def held(w: World, who: Any) -> Any:
    more = {"milestoneId": milestone(w)["id"], "held": True}
    return w.send(who, "POST", T, json={"project": PROJECT, "title": "P", **more})


def give_subtask(w: World, who: Any) -> Any:
    child = w.ticket(parent=w.ticket())
    return w.patch(child, who, assigneeId=WHO["designated_lead"].id)


CASES = [
    probed(("POST", T), "ticket.create"),
    probed(("POST", T), "ticket.create_done"),
    probed(("POST", T), "ticket.subtask"),
    Case(("POST", T), "ticket.create_override_rules", with_rules),
    Case(("POST", T), "milestone.members", held),
    probed(("PATCH", R), "ticket.edit_text"),
    probed(("PATCH", R), "ticket.set_fields"),
    probed(("PATCH", R), "ticket.assign"),
    probed(("PATCH", R), "ticket.set_wait"),
    probed(("PATCH", R), "ticket.milestone"),
    probed(("PATCH", R), "ticket.release_held"),
    Case(("PATCH", R), "ticket.subtask", give_subtask),
    probed(("POST", "/api/quick-ask"), "ticket.quick_ask"),
    probed(("POST", R + "/withdraw"), "ticket.withdraw_wait", state="wait_addressed_to_them"),
    probed(("POST", R + "/ready-for-deploy"), "ticket.mark_ready"),
    probed(("PUT", R + "/park"), "ticket.park"),
    probed(("DELETE", R + "/park"), "ticket.unpark"),
    probed(("PUT", R + "/checklists/{checklist_id}/items/{item_id}"), "ticket.checklist"),
    probed(("PUT", R + "/rules"), "ticket.override_rules", "admin"),
    probed(("POST", R + "/archive"), "ticket.archive"),
    Case(("POST", "/api/projects/{slug}/archive-done"), "ticket.archive", archive_done),
    probed(("POST", R + "/unarchive"), "ticket.unarchive"),
    probed(("POST", R + "/blockers"), "ticket.link"),
    Case(("DELETE", R + "/blockers/{other}"), "ticket.link", unblock),
    Case(("POST", R + "/links"), "ticket.link", linked),
    Case(("DELETE", R + "/links/{link_id}"), "ticket.link", unlink),
    probed(("POST", R + "/progress"), "ticket.progress", "agent"),
    probed(("POST", R + "/comments"), "comment.create"),
    probed(("PATCH", "/api/comments/{comment_id}"), "comment.edit_own"),
    probed(("DELETE", "/api/comments/{comment_id}"), "comment.delete"),
    probed(("POST", "/api/comments/{comment_id}/erase"), "comment.erase_text", "admin"),
    probed(("DELETE", "/api/attachments/{attachment_id}"), "attachment.delete"),
    probed(("POST", R + "/grill"), "card.ask", "agent"),
    probed(("POST", R + "/grill/{position}/answer"), "card.answer"),
    Case(("POST", R + "/grill/send"), "card.answer", send_answers),
    probed(("POST", R + "/grill/rounds/{round_no}/withdraw"), "card.withdraw", "agent"),
    erased(("POST", R + "/grill/{position}/erase")),
    erased(("POST", "/api/projects/{slug}/reports/{number}/comments/{comment_id}/erase")),
]
# What belongs to the action of the case itself: a ticket made with something extra is made too.
BESIDE = {
    ("POST", "ticket.subtask"): {"ticket.create"},
    ("POST", "ticket.create_override_rules"): {"ticket.create"},
    ("POST", "milestone.members"): {"ticket.create"},
    ("PATCH", "ticket.subtask"): {"ticket.assign"},
}
NOT_HERE = {
    ("POST", R + "/move"),  # the status rules
    catalogue.HELLO_COMMENT_ROAD,  # a plugin's own road
    *(road for road in catalogue.ROADS if "/threads" in road[1]),  # `test_role_asks_rest.py`
}


def test_every_route_and_every_action_of_it_has_a_case() -> None:
    roads = {
        (road, action)
        for road, actions in catalogue.ROADS.items()
        for action in actions
        if road not in NOT_HERE
        and any(catalogue.action(a).area in ("ticket", "comment") for a in actions)
    }
    assert {(c.road, c.action) for c in CASES} == roads


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, str, str]]]:
    """(who, action, project) of every question, with the roles on `log`."""
    seen: list[tuple[str, str, str]] = []
    ask = role_asks.ask

    def listen(tx: Tx, who: str, action: str, project: str, **more: Any) -> None:
        seen.append((who, action, project))
        ask(tx, who, action, project, **more)

    monkeypatch.setattr(project_access, "position", lambda _: "log")
    monkeypatch.setattr(role_asks, "ask", listen)
    yield seen


def last(w: World, monkeypatch: pytest.MonkeyPatch, asked: list[Any]) -> None:
    """Keep only the questions of the last write."""
    send = w.send

    def one(who: Any, method: str, url: str, **more: Any) -> Any:
        if method != "GET":
            asked.clear()
        return send(who, method, url, **more)

    monkeypatch.setattr(w, "send", one)


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.road[0]} {c.action} {c.road[1]}")
def test_a_route_asks_its_action_and_without_it_refuses(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: list[tuple[str, str, str]],
    case: Case,
) -> None:
    last(world, monkeypatch, asked)
    monkeypatch.setattr(ties, "TIES", ())  # an agent also has its ties: tests/test_ties.py
    who = WHO[case.who]
    done = case.send(world, who)
    assert done.status_code in (200, 201, 204), done.text
    assert {a for _, a, _ in asked} == {case.action} | BESIDE.get(
        (case.road[0], case.action), set()
    )
    assert {w for w, _, _ in asked} == {who.id}

    # Roles on: everybody holds every action, only this caller lacks this one.
    every = frozenset(a.id for a in catalogue.ACTIONS)
    kind = "member" if who.kind == "user" else "agent"

    def kinds(tx: Tx, name: str, project: str) -> tuple[str, ...]:
        return (kind,) if name == who.id else ("admin", "agent")

    def roles(tx: Tx, name: str, project: str) -> tuple[Role, ...]:
        return (Role("made-up", "", every - {case.action} if name == who.id else every),)

    monkeypatch.setattr(held_roles, "kinds", kinds)
    monkeypatch.setattr(held_roles, "roles_or_fault", roles)
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    refused = case.send(world, who)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["detail"] == {"reason": "no_role", "action": case.action}
    assert refused.json()["error"]["message"].endswith(
        " An admin of crewhub can change your roles."
    )


def test_an_edit_that_changes_nothing_asks_nothing_and_one_with_three_things_asks_three(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: list[tuple[str, str, str]],
) -> None:
    last(world, monkeypatch, asked)
    key = world.ticket()
    made(world.patch(key, WHO["member"], title="P", priority="normal"))
    assert asked == []
    made(world.patch(key, WHO["member"], title="Q", priority="high", assigneeId=WHO["agent"].id))
    assert [a for _, a, _ in asked] == ["ticket.edit_text", "ticket.set_fields", "ticket.assign"]


def test_the_ready_label_by_an_ordinary_edit_is_counted_apart_and_never_refused(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whoever may change labels may set this one too. On `log` it is counted who does so, both ways."""
    seen: list[role_asks.Answer] = []
    remember = role_asks.replace

    def listen(answer: Any, **more: Any) -> Any:
        made_one = remember(answer, **more)
        seen.extend([made_one] if made_one.apart else [])
        return made_one

    monkeypatch.setattr(role_asks, "replace", listen)
    monkeypatch.setattr(project_access, "position", lambda _: "log")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ("member",))
    labels_only = Role("made-up", "", frozenset({"ticket.set_fields", "ticket.create"}))
    monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: (labels_only,))
    who, ready = WHO["member"], [AWAITING_DEPLOY_ID]
    key = world.ticket()
    for labels in (ready, ready, []):  # set, the same again (nothing changes), taken away
        made(world.patch(key, who, labels=labels))
    made(world.send(who, "POST", T, json={"project": PROJECT, "title": "P", "labels": ready}))
    assert [(a.apart, a.actor_id, a.action, a.allowed) for a in seen] == [
        ("ready set", who.id, "ticket.mark_ready", False),
        ("ready taken", who.id, "ticket.mark_ready", False),
        ("ready set", who.id, "ticket.mark_ready", False),
    ]
    seen.clear()
    made(world.patch(key, who, priority="high"))  # another field: nothing apart
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    made(world.patch(key, who, labels=ready))  # on: the labels right is enough
    assert seen == []


def test_a_new_ticket_that_waits_on_a_person_is_counted_apart_for_who_would_lose_it(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On `log` only: an agent that is neither lead nor operator, and a person who is waited on."""
    seen: list[role_asks.Answer] = []
    remember = role_asks.replace

    def listen(answer: Any, **more: Any) -> Any:
        made_one = remember(answer, **more)
        seen.extend([made_one] if made_one.apart else [])
        return made_one

    monkeypatch.setattr(role_asks, "replace", listen)
    monkeypatch.setattr(project_access, "position", lambda _: "log")
    monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: ())  # nobody holds a role
    agent, person = WHO["agent"], WHO["member"].id

    def make(who: Any, **more: Any) -> None:
        made(world.send(who, "POST", T, json={"project": PROJECT, "title": "P"} | more))

    make(agent, waitingOnId=person)
    make(agent, waitingOnId=person, assigneeId=agent.id)
    assert [(a.apart, a.actor_id, a.action) for a in seen] == [
        ("new wait", agent.id, "ticket.set_wait"),
        ("new wait: own ticket", agent.id, "ticket.set_wait"),
    ]
    seen.clear()
    make(agent)  # waits on nobody
    make(agent, waitingOnId=WHO["designated_lead"].id)  # on an agent
    for who in ("designated_lead", "operator", "admin"):  # they keep it, and a person is no agent
        make(WHO[who], waitingOnId=person)
    monkeypatch.setattr(project_access, "position", lambda _: "off")
    make(agent, waitingOnId=person)
    assert seen == []


def test_an_ordinary_agent_makes_a_ticket_that_waits_on_a_person_and_is_ready_with_the_roles_on(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner: agents keep both, as before the roles. With the roles that the first filling gives an
    agent, and not one more."""
    who, person = WHO["agent"], WHO["member"]
    body = {"project": PROJECT, "waitingOnId": person.id, "labels": [AWAITING_DEPLOY_ID]}
    rows: list[project_access.RoleRow] = []
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(project_access, "live_roles_of", lambda *_: rows)
    refused = world.send(who, "POST", T, json=body | {"title": "Without a role"})
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["detail"] == {"reason": "no_role", "action": "ticket.create"}

    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    project = db.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))["id"]
    today = held_roles.here(db, who.id, project)
    assert today is not None and today.mapped == {"contributor", "kept_agent_work"}
    rows += [project_access.RoleRow(who.id, role, today.source, 1) for role in today.mapped]
    ticket = made(world.send(who, "POST", T, json=body | {"title": "With its roles"}))["ticket"]
    assert ticket["waitingOn"]["id"] == person.id
    assert [label["id"] for label in ticket["labels"]] == [AWAITING_DEPLOY_ID]


def test_a_blocker_from_another_project_asks_in_both(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: list[tuple[str, str, str]],
) -> None:
    last(world, monkeypatch, asked)
    there = {"project": OTHER, "title": "X"}
    other = made(world.admin("POST", T, json=there))["ticket"]["key"]
    made(world.send(WHO["member"], "POST", f"{T}/{world.ticket()}/blockers", json={"by": other}))
    assert [a for _, a, _ in asked] == ["ticket.link"] * 2
    assert len({p for _, _, p in asked}) == 2


UNREADABLE = (
    "The roles of this project cannot be read, so nothing was saved. Tell an admin of crewhub."
)


@pytest.fixture
def unreadable(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:  # noqa: F811
    """The roles are on and their rows cannot be read."""

    def broken(*_: object) -> None:
        raise RuntimeError("no such table: project_roles in /state/x.db")

    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr("crewhub_loops.domain.project_access.live_roles_of", broken)
    yield world


def everything(w: World) -> list[tuple[Any, ...]]:
    """Every row of every table."""
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    names = [
        r["name"]
        for r in db.query("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")
    ]
    return [(n, *map(tuple, db.query(f'SELECT * FROM "{n}"'))) for n in names]  # noqa: S608


def test_roles_that_cannot_be_read_refuse_with_one_sentence_and_save_nothing(
    unreadable: World,
) -> None:
    w, who, key = unreadable, WHO["member"], unreadable.ticket()
    version, link = w.version(key), to(w)
    before = everything(w)
    for method, url, body in (
        ("POST", T, {"project": PROJECT, "title": "P"}),
        ("PATCH", f"{T}/{key}", {"version": version, "title": "Q", "priority": "high"}),
        ("POST", f"{T}/{key}/comments", {"bodyMarkdown": "Hello"}),
        ("POST", f"{T}/{key}/links", link),
    ):
        got = w.send(who, method, url, json=body)
        assert (got.status_code, got.json()) == (
            503,
            {"error": {"code": "roles_unreadable", "message": UNREADABLE, "detail": None}},
        ), url
    assert everything(w) == before


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize(
    ("place", "about_roles"),
    [
        ("held_roles.kinds", True),
        ("project_access.live_roles_of", True),
        ("role_asks._confirmed", False),
        ("comments.require_active_project", False),
        ("tx.Tx.emit", False),
    ],
)
def test_a_disk_error_is_only_about_the_roles_when_they_were_being_read(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    place: str,
    about_roles: bool,
    ended: bool,
) -> None:
    w, key = world, world.ticket()
    before = everything(w)

    def disk(tx: Any, *_: object, **__: object) -> None:
        if ended:
            tx.execute("ROLLBACK")  # as SQLite itself does at some disk errors
        raise sqlite3.OperationalError("disk I/O error in /state/x.db")

    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(f"crewhub_loops.domain.{place}", disk)
    monkeypatch.setattr(w.client._transport, "raise_server_exceptions", False)
    got = w.send(WHO["member"], "POST", f"{T}/{key}/comments", json={"bodyMarkdown": "Hello"})
    said = (got.status_code, got.json()["error"]["code"], got.json()["error"]["message"])
    if about_roles:
        assert said == (503, "roles_unreadable", UNREADABLE)
    else:
        # a transaction that ended by itself: nobody can say for certain what stayed
        assert said == (500, *(MAYBE_SAVED if ended else NOTHING_SAVED))
    assert everything(w) == before


def test_what_somebody_may_not_see_stays_absent_when_the_roles_cannot_be_read(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = world.ticket()
    set_mode(world, "on")
    try:

        def said(ref: str) -> tuple[int, Any]:
            got = world.send(MODE_WHO["non_member_agent"], "POST", f"{T}/{ref}/comments", json=body)
            return got.status_code, got.json()["error"]["code"]

        body = {"bodyMarkdown": "Hello"}
        monkeypatch.setattr(project_access, "position", lambda _: "on")
        monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: 1 / 0)
        assert said("ACM-99999") == (404, "not_found")
        assert said(key) == (404, "not_a_member")  # it can read the ticket, so it hears why
        monkeypatch.setattr(ordinary_read, "can_read", lambda *_: False)
        assert said(key) == (404, "not_found")
    finally:
        set_mode(world, "log")


def test_no_road_of_the_postman_asks_the_roles() -> None:
    """So it never meets this refusal: it reports on deliveries, and a delivery is no write in a project."""
    roads = {r for r in [*catalogue.ROADS, *catalogue.EXEMPT] if r[1].startswith("/api/deliveries")}
    assert roads and roads <= set(catalogue.EXEMPT)


@pytest.mark.parametrize("roles", ["off", "on"])
def test_the_postman_reports_on_deliveries_of_a_project_it_is_not_in(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    roles: str,
) -> None:
    """With the limit on where agents write On, and with the roles On too: else the notices stop."""
    db, postman = world.client.app.state.chl.db, WHO["router"]  # type: ignore[attr-defined]
    # one recipient has one delivery in hand at a time; this is about who may report, for several
    monkeypatch.setattr(deliveries, "_IN_HAND_SQL", "('')")
    with db.write() as conn:  # of the other tests in this world
        conn.execute("UPDATE deliveries SET state = 'obsolete'")
    reports = {
        "started": ({}, 204, "claimed"),
        "forwarded": ({}, 204, "forwarded"),
        "uncertain": ({"code": "timeout"}, 200, "uncertain"),
        "unroutable": ({"code": "agent_missing"}, 200, "pending"),
        "retry-later": ({"code": "session_down"}, 200, "pending"),
    }
    for _ in reports:
        key = world.ticket(assigneeId=WHO["designated_lead"].id)
    ticket = db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    with write_tx(db) as tx:
        lead = WHO["designated_lead"].id
        note = deliveries.notify(
            tx, recipient_id=lead, code="uncertain", dedupe_key=f"road:{roles}", ticket_id=ticket
        )
    set_mode(world, "on")
    monkeypatch.setattr(project_access, "position", lambda _: roles)
    try:
        # the limit is really On for this agent: it is no member, and may not comment there
        body = {"bodyMarkdown": "Hello"}
        assert world.send(postman, "POST", f"{T}/{key}/comments", json=body).status_code == 404
        for path, (more, status, state) in reports.items():
            with db.write() as conn:  # after some reports the recipient waits a while
                conn.execute("DELETE FROM meta WHERE key LIKE 'delivery_wait:%'")
            claimed = world.send(postman, "POST", "/api/deliveries/claim")
            assert claimed.status_code == 200, (path, claimed.text)
            one = claimed.json()
            url = f"/api/deliveries/{one['delivery']['id']}"
            got = world.send(
                postman, "POST", f"{url}/{path}", json={"attemptId": one["attemptId"], **more}
            )
            assert got.status_code == status, (path, got.text)
            assert world.send(postman, "GET", url).json()["state"] == state, path
        # the other thing it sends: a notice
        claimed = world.send(postman, "POST", f"/api/notifications/{note}/claim")
        assert claimed.status_code == 200, claimed.text
        body = {"claimId": claimed.json()["claimId"], "outcome": "sent"}
        got = world.send(postman, "POST", f"/api/notifications/{note}/sent", json=body)
        assert got.status_code == 204, got.text
    finally:
        monkeypatch.undo()
        set_mode(world, "log")


def test_a_move_that_changes_the_wait_asks_for_that_too(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: list[tuple[str, str, str]],
) -> None:
    last(world, monkeypatch, asked)
    who, key = WHO["member"], world.ticket()

    def move(status: str, **more: Any) -> Any:
        version = world.admin("GET", f"{T}/{key}").json()["ticket"]["version"]
        body = {"version": version, "status": status, "afterId": None, **more}
        return world.send(who, "POST", f"{T}/{key}/move", json=body)

    person = WHO["admin"].id
    made(move("planned", waitingOnId=person))
    assert [a for _, a, _ in asked] == ["ticket.set_wait"]
    for more in ({"waitingOnId": person}, {}):  # it waits on them already, or nothing is said
        made(move("in_progress", **more))
        assert asked == []

    every = frozenset(a.id for a in catalogue.ACTIONS)
    almost = Role("made-up", "", every - {"ticket.set_wait"})
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ("member",))
    monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: (almost,))
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    refused = move("review", waitingOnId=None)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["detail"] == {"reason": "no_role", "action": "ticket.set_wait"}
    ticket = world.admin("GET", f"{T}/{key}").json()["ticket"]
    assert (ticket["status"], ticket["waitingOn"]["id"]) == ("in_progress", person)
    made(move("review"))


@pytest.mark.parametrize("right", ["ticket.set_fields", "ticket.create"])
def test_the_ready_label_needs_only_the_right_to_change_labels_or_to_make_a_ticket(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    right: str,
) -> None:
    """The roles page says so in one sentence (`roleContents.readyLabel`). When this turns red, that
    sentence is not true any more: change both."""
    who, ready, key = WHO["member"], [AWAITING_DEPLOY_ID], world.ticket()
    made(world.move(key, "in_progress", WHO["admin"]))  # where the button is there
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ("member",))
    monkeypatch.setattr(
        held_roles, "roles_or_fault", lambda *_: (Role("made-up", "", frozenset({right})),)
    )
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    version = world.admin("GET", f"{T}/{key}").json()["ticket"]["version"]
    press = {"version": version, "ready": True}
    button = world.send(who, "POST", f"{T}/{key}/ready-for-deploy", json=press)
    assert button.status_code == 403, button.text
    if right == "ticket.create":
        new = {"project": PROJECT, "title": "P", "labels": ready}
        ticket = made(world.send(who, "POST", T, json=new))["ticket"]
        assert [label["id"] for label in ticket["labels"]] == ready
        return
    for labels in (ready, []):
        ticket = made(world.patch(key, who, labels=labels))["ticket"]
        assert [label["id"] for label in ticket["labels"]] == labels
