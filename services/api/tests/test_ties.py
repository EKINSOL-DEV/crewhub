"""CL-853: what an agent without a role may still do on one thing, because somebody asked it to or because the thing is its
own (`domain/ties.py`). The real routes with the roles on. The agent gets its tie while it is a member; then it is none."""

import json
from collections.abc import Callable
from typing import Any

import pytest

import test_delegated_writes_consume as delegated
import test_permission_parity as parity
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import write_boundary
from crewhub_loops.auth.permission_roles import CONTRIBUTOR
from crewhub_loops.domain import held_roles, project_access, role_asks, ties
from crewhub_loops.domain.tx import Tx, write_tx
from test_permission_parity import PROJECT, PROJECT_LEAD, WHO, World, give, membership
from test_permission_parity import world as world
from test_role_asks import carry

AGENT, OWNER, ROUTER = WHO["agent"], WHO["admin"], WHO["router"]
Write = tuple[str, str, dict[str, Any] | None]
LINK = "https://example.com"
REPORTS = f"/api/projects/{PROJECT}/reports"


def ok(got: Any) -> Any:
    assert got.status_code < 300, got.text
    return got.json() if got.content else None


def state(w: World) -> Any:
    return w.client.app.state.chl  # type: ignore[attr-defined]


def of(w: World, key: str) -> dict[str, Any]:
    return dict(ok(w.admin("GET", f"/api/tickets/{key}"))["ticket"])


def change(w: World, key: str, who: Any = OWNER, **fields: Any) -> Any:
    return w.send(
        who, "PATCH", f"/api/tickets/{key}", json={"version": of(w, key)["version"], **fields}
    )


def say(w: World, key: str, who: Any = AGENT, text: str = "hi") -> Any:
    return w.send(who, "POST", f"/api/tickets/{key}/comments", json={"bodyMarkdown": text})


def assigned(w: World, who: Any = AGENT) -> str:
    key = w.ticket()
    give(w, key, who)
    return key


def to_comment(key: str) -> Write:
    return "POST", f"/api/tickets/{key}/comments", {"bodyMarkdown": "hi"}


def to_edit(w: World, key: str) -> Write:
    return "PATCH", f"/api/tickets/{key}", {"version": of(w, key)["version"], "title": "New"}


def release_for(w: World, lead: Any = AGENT, *, ask: bool = False) -> dict[str, Any]:
    r = parity.release(w)
    url = f"/api/releases/{r['id']}"
    body = {"revision": r["revision"], "requestedLeadId": lead.id, "bodyMarkdown": "Notes"}
    r = ok(w.admin("PATCH", url, json=body))["release"]
    if ask:
        r = ok(w.admin("POST", f"{url}/publish-request", json={"revision": r["revision"]}))[
            "release"
        ]
    return dict(r)


def to_release(r: dict[str, Any]) -> Write:
    return "PATCH", f"/api/releases/{r['id']}", {"revision": r["revision"], "title": "T"}


def to_attach(w: World, ms: dict[str, Any]) -> Write:
    t = of(w, w.ticket())
    now = ok(w.admin("GET", f"/api/milestones/{ms['key']}"))["milestone"]
    tickets = [{"id": t["id"], "version": t["version"]}]
    body = {"revision": now["revision"], "tickets": tickets}
    return "POST", f"/api/milestones/{ms['key']}/attach", body


def report_comment(w: World, who: Any = AGENT) -> str:
    base = f"{REPORTS}/{parity.report_by(w, OWNER)}/comments"
    made = ok(w.send(who, "POST", base, json={"bodyMarkdown": "hi"}))
    return f"{base}/{made['comment']['id']}"


def its_file(w: World, who: Any = AGENT) -> Write:
    file = parity.draft_attachment(w, who)
    body = {"bodyMarkdown": "see", "attachmentIds": [file]}
    ok(w.send(who, "POST", f"/api/tickets/{w.ticket()}/comments", json=body))
    return "DELETE", f"/api/attachments/{file}", None


def its_comment(w: World, who: Any = AGENT) -> str:
    return f"/api/comments/{ok(say(w, w.ticket(), who))['comment']['id']}"


def named(w: World) -> str:
    key = w.ticket()
    ok(say(w, key, OWNER, f"What do you say, @{AGENT.id}?"))
    return key


def switched_on(w: World, who: Any = AGENT, **more: Any) -> dict[str, Any]:
    """An automation that an admin makes and switches on: a new ticket goes to this agent."""
    url = f"/api/projects/{PROJECT}/automations"
    now = ok(w.admin("GET", url))["settings"]
    if not now["enabled"]:
        ok(w.admin("PUT", f"{url}/settings", json={"enabled": True, "version": now["version"]}))
    send = {"type": "send_to", "agent": who.id}
    rule = {"name": "Hand over", "when": {"type": "created"}, "actions": [send], "state": "on"}
    return dict(ok(w.admin("POST", url, json={**rule, **more}))["automation"])


def switched_off(w: World, rule: dict[str, Any]) -> None:
    url = f"/api/projects/{PROJECT}/automations"
    now = next(a for a in ok(w.admin("GET", url))["automations"] if a["id"] == rule["id"])
    ok(w.admin("DELETE", f"{url}/{rule['id']}?version={now['version']}"))


def assigned_by_automation(w: World) -> str:
    rule = switched_on(w)
    key = w.ticket()
    switched_off(w, rule)  # what it did before stays
    assert of(w, key)["assignee"]["id"] == AGENT.id
    return key


def waited_for(w: World) -> str:
    key = w.ticket()
    ok(change(w, key, waitingOnId=AGENT.id))
    return key


def on_ticket(road: str, body: dict[str, Any], method: str = "POST") -> Callable[[World], Write]:
    return lambda w: (method, f"/api/tickets/{assigned(w)}/{road}", body)


def set_wait(w: World) -> Write:
    key = assigned(w)
    return (
        "PATCH",
        f"/api/tickets/{key}",
        {"version": of(w, key)["version"], "waitingOnId": OWNER.id},
    )


def to_ticket(road: str, method: str = "PATCH", **fields: Any) -> Callable[[World], Write]:
    """A write that carries the version of an assigned ticket."""

    def write(w: World) -> Write:
        key = assigned(w)
        return method, f"/api/tickets/{key}{road}", {"version": of(w, key)["version"], **fields}

    return write


def give_a_subtask_on(w: World) -> Write:
    body = {"project": PROJECT, "title": "Part", "parent": w.ticket()}
    key = ok(w.admin("POST", "/api/tickets", json=body))["ticket"]["key"]
    for own in (body["parent"], key):  # the route asks for a standing on the parent as well
        give(w, own, AGENT)
    fields = {"version": of(w, key)["version"], "assigneeId": PROJECT_LEAD}
    return "PATCH", f"/api/tickets/{key}", fields


def withdraw_round(w: World) -> Write:
    key = assigned(w)
    ok(w.send(AGENT, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Where?"]}))
    return "POST", f"/api/tickets/{key}/grill/rounds/1/withdraw", {}


def withdraw_wait(w: World) -> Write:
    key = assigned(w)
    ok(change(w, key, waitingOnId=OWNER.id))
    return "POST", f"/api/tickets/{key}/withdraw", {}


def unpark(w: World) -> Write:
    key = w.planned()
    give(w, key, AGENT)
    until = {"until": parity.soon(), "reason": "later"}
    body = {"version": of(w, key)["version"], **until}
    ok(w.admin("PUT", f"/api/tickets/{key}/park", json=body))
    return "DELETE", f"/api/tickets/{key}/park?version={of(w, key)['version']}", None


def unlink(w: World) -> Write:
    key = assigned(w)
    made = ok(w.admin("POST", f"/api/tickets/{key}/links", json={"type": "url", "ref": LINK}))
    return "DELETE", f"/api/tickets/{key}/links/{made['link']['id']}", None


def report_road(road: str, method: str = "POST") -> Callable[[World], Write]:
    def write(w: World) -> Write:
        url = f"{REPORTS}/{parity.report_by(w, AGENT)}"
        if road == "/restore":
            ok(w.send(AGENT, "POST", f"{url}/archive"))
        return method, f"{url}{road}", None

    return write


# (tie, action) -> what the agent does with it. Every active row and what a route asks of it.
MAY: dict[tuple[str, ...], Callable[[World], Write]] = {
    ("assignee", "ticket.set_fields"): to_ticket("", priority="high"),
    ("assignee", "ticket.assign"): to_ticket("", assigneeId=PROJECT_LEAD),
    ("assignee", "ticket.subtask"): give_a_subtask_on,
    ("assignee", "card.withdraw"): withdraw_round,
    ("assignee", "ticket.withdraw_wait"): withdraw_wait,
    ("assignee", "ticket.unpark"): unpark,
    ("assignee", "ticket.link", "away"): unlink,
    ("assignee", "ticket.link", "two of its tickets"): lambda w: (
        "POST",
        f"/api/tickets/{assigned(w)}/blockers",
        {"by": assigned(w)},
    ),
    ("own_report", "project.reports_change", "delete"): report_road("", "DELETE"),
    ("own_report", "project.reports_change", "archive"): report_road("/archive"),
    ("own_report", "project.reports_change", "restore"): report_road("/restore"),
    ("assignee", "comment.create"): lambda w: to_comment(assigned(w)),
    ("assignee", "ticket.edit_text"): lambda w: to_edit(w, assigned(w)),
    ("assignee", "ticket.set_wait"): set_wait,
    ("assignee", "card.ask"): on_ticket("grill", {"questions": ["Where?"]}),
    ("assignee", "ticket.progress"): on_ticket("progress", {"text": "busy"}),
    ("assignee", "ticket.link"): on_ticket("links", {"type": "url", "ref": LINK}),
    ("assignee_by_automation", "comment.create"): lambda w: to_comment(assigned_by_automation(w)),
    ("assignee_by_automation", "ticket.edit_text"): lambda w: to_edit(w, assigned_by_automation(w)),
    ("waiting_on", "comment.create"): lambda w: to_comment(waited_for(w)),
    ("mention", "comment.create"): lambda w: to_comment(named(w)),
    ("release_lead", "release.edit"): lambda w: to_release(release_for(w)),
    ("release_lead", "release.publish"): lambda w: (
        "POST",
        f"/api/releases/{(r := release_for(w, ask=True))['id']}/publish",
        {"revision": r["revision"]},
    ),
    ("own_comment", "comment.edit_own"): lambda w: ("PATCH", its_comment(w), {"bodyMarkdown": "x"}),
    ("own_comment", "comment.delete"): lambda w: ("DELETE", its_comment(w), None),
    ("own_report", "project.reports_change"): lambda w: (
        "PATCH",
        f"{REPORTS}/{parity.report_by(w, AGENT)}",
        {"title": "New"},
    ),
    ("own_report_comment", "project.report_comment_edit"): lambda w: (
        "PATCH",
        report_comment(w),
        {"bodyMarkdown": "x"},
    ),
    ("own_report_comment", "project.reports_change"): lambda w: ("DELETE", report_comment(w), None),
    ("own_file", "attachment.delete"): its_file,
    ("milestone_owner", "milestone.members"): lambda w: to_attach(w, parity.milestone(w, AGENT.id)),
}


@pytest.fixture
def roles(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The position of the roles, off until a test turns it, and the last answers."""
    now: dict[str, Any] = {"at": "off", "answers": ()}

    def heard(ask: Callable[..., None]) -> Callable[..., None]:
        def listen(tx: Tx, *args: Any, **more: Any) -> None:
            try:
                ask(tx, *args, **more)
            finally:
                now["answers"] = role_asks.answers(tx)

        return listen

    monkeypatch.setattr(project_access, "position", lambda _: now["at"])
    # on together with the roles, and it answers first: asked apart (`at_the_boundary`)
    monkeypatch.setattr(write_boundary, "_mode", lambda _: "off")
    for name in ("ask", "ask_change"):
        monkeypatch.setattr(role_asks, name, heard(getattr(role_asks, name)))
    return now


def as_outsider(
    w: World, now: dict[str, Any], write: Write, who: Any = AGENT, at: str = "on"
) -> Any:
    """The write by an agent that is no member (any more), with the roles on."""
    method, url, body = write
    now.update(at=at, answers=())
    membership(w, who.id, False)
    try:
        return w.send(who, method, url, **({} if body is None else {"json": body}))
    finally:
        now["at"] = "off"
        membership(w, AGENT.id, True)


def refused(got: Any) -> bool:
    return got.status_code == 403 and got.json()["error"]["detail"]["reason"] == "no_role"


def test_the_table_is_what_was_decided() -> None:
    rows = {t.name: t for t in ties.TIES}
    assert len(rows) == len(ties.TIES)
    assert [t.name for t in ties.TIES if not t.active] == ["own_ticket"]  # the owner decides
    assert rows["milestone_owner"].actions == {"milestone.members"}
    assert rows["release_lead"].actions == {"release.edit", "release.publish"}
    assert rows["waiting_on"].actions == rows["mention"].actions == {"comment.create"}
    for tie in ties.TIES:
        for action in tie.actions:
            assert catalogue.action(action).scope == "project"
            assert catalogue.ceiling(action, "agent") != "-", action  # never above the ceiling
    assert "ticket.mark_ready" not in {a for t in ties.TIES for a in t.actions}
    assert {case[0] for case in MAY} == set(MAY_NOT) == {t.name for t in ties.TIES if t.active}


@pytest.mark.parametrize("case", MAY, ids=" ".join)
def test_a_tie_lets_an_agent_without_a_role_do_this(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    case: tuple[str, ...],
) -> None:
    tie, action = case[:2]
    ok(as_outsider(world, roles, MAY[case](world)))
    assert roles["answers"][-1].action == action
    assert {(a.why, a.tie) for a in roles["answers"]} == {("tie", tie)}
    ok(as_outsider(world, roles, MAY[case](world), at="log"))  # and the log says which
    assert {(a.why, a.tie, a.allowed) for a in roles["answers"]} == {("tie", tie, True)}


def its_report(w: World) -> str:
    number = parity.report_by(w, AGENT)
    row = state(w).db.query_one("SELECT id FROM reports WHERE number = ?", (number,))
    return str(row["id"])


def around_a_ticket(w: World) -> tuple[Write, ...]:
    mine, theirs = assigned(w), w.ticket()
    return (
        to_comment(theirs),
        to_edit(w, theirs),
        ("POST", f"/api/tickets/{mine}/blockers", {"by": theirs}),  # it changes the other one too
        ("POST", "/api/tickets", {"project": PROJECT, "title": "New", "parent": mine}),
    )


def around_a_report(w: World) -> tuple[Write, ...]:
    mine = f"{REPORTS}/{parity.report_by(w, AGENT)}"
    return (
        ("PATCH", f"{REPORTS}/{parity.report_by(w, OWNER)}", {"title": "New"}),
        ("POST", f"{mine}/comments", {"bodyMarkdown": "x"}),
    )


def around_a_milestone(w: World) -> tuple[Write, ...]:
    ms, not_mine = parity.milestone(w, AGENT.id), parity.milestone(w)
    held, url = parity.held_ticket(w, ms), f"/api/milestones/{ms['key']}"
    detach = {
        "reason": "moved",
        "revision": ok(w.admin("GET", url))["milestone"]["revision"],
        "tickets": [{"id": held["id"], "version": held["version"]}],
    }
    return (
        to_attach(w, not_mine),
        ("POST", f"{url}/detach", detach),
        ("POST", f"{url}/tickets/new", {"title": "New"}),
        to_edit(w, held["key"]),  # nothing on the tickets in it
    )


# Per tie: the same write on ANOTHER thing, and another write on the same thing.
MAY_NOT: dict[str, Callable[[World], tuple[Write, ...]]] = {
    "assignee": around_a_ticket,
    "assignee_by_automation": lambda w: (assigned_by_automation(w), to_comment(w.ticket()))[1:],
    "waiting_on": lambda w: (to_edit(w, waited_for(w)),),
    "mention": lambda w: (to_edit(w, named(w)),),
    "release_lead": lambda w: (to_release(release_for(w, WHO["designated_lead"])),),
    "own_comment": lambda w: (("PATCH", its_comment(w, OWNER), {"bodyMarkdown": "x"}),),
    "own_report": around_a_report,
    "own_report_comment": lambda w: (("PATCH", report_comment(w, OWNER), {"bodyMarkdown": "x"}),),
    "own_file": lambda w: (its_file(w, OWNER),),
    "milestone_owner": around_a_milestone,
}


@pytest.mark.parametrize("tie", MAY_NOT)
def test_a_tie_is_for_these_rights_on_this_one_thing(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    tie: str,
) -> None:
    for write in MAY_NOT[tie](world):
        got = as_outsider(world, roles, write)
        assert got.status_code == 403, (write, got.text)
        assert not any(a.allowed for a in roles["answers"]), write


def test_a_tie_gives_no_other_right_on_the_same_thing(world: World) -> None:  # noqa: F811
    things = {
        "release_lead": ("release", str(release_for(world)["id"])),
        "own_report": ("report", its_report(world)),
        "waiting_on": ("ticket", str(of(world, waited_for(world))["id"])),
    }
    with write_tx(state(world).db) as tx:  # and every other right on the same thing
        for name, thing in things.items():
            row = next(t for t in ties.TIES if t.name == name)
            may = {a.id for a in catalogue.ACTIONS if ties.held(tx, AGENT.id, a.id, thing)}
            assert may == row.actions


def at_the_boundary(
    w: World, monkeypatch: pytest.MonkeyPatch, write: Write, who: Any = AGENT
) -> int:
    """The write by an outsider with the roles off and the write boundary On."""
    method, url, body = write
    membership(w, who.id, False)
    try:
        with monkeypatch.context() as now:
            now.setattr(write_boundary, "_mode", lambda _: "on")
            return int(
                w.send(who, method, url, **({} if body is None else {"json": body})).status_code
            )
    finally:
        membership(w, AGENT.id, True)


@pytest.mark.parametrize("case", MAY, ids=" ".join)
def test_the_write_boundary_asks_the_same_table(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, ...],
) -> None:
    assert at_the_boundary(world, monkeypatch, MAY[case](world)) < 300
    monkeypatch.setattr(ties, "TIES", ())  # nothing in the table: nothing at the boundary
    if case[0] != "own_file":  # a file is none of the boundary's roads
        assert at_the_boundary(world, monkeypatch, MAY[case](world)) == 404


@pytest.mark.parametrize("tie", MAY_NOT)
def test_the_write_boundary_lets_a_tie_reach_nothing_else(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tie: str,
) -> None:
    for write in MAY_NOT[tie](world):
        # a file is none of the boundary's roads: there the uploader alone is asked
        assert at_the_boundary(world, monkeypatch, write) == (403 if tie == "own_file" else 404)


def test_the_write_boundary_counts_an_assigned_ticket_only_while_it_is_open(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = assigned(world)
    assert at_the_boundary(world, monkeypatch, to_comment(key)) == 201
    with write_tx(state(world).db) as tx:
        tx.execute("UPDATE tickets SET archived_at = 't' WHERE key = ?", (key,))
    assert at_the_boundary(world, monkeypatch, to_comment(key)) == 404


def test_the_roads_of_the_table_are_real_and_name_their_own_action() -> None:
    for road, (action, kind) in ties.ROADS.items():
        assert action in catalogue.ROADS[road]
        assert any(action in t.actions for t in ties.TIES if t.kind == kind)


# -- an agent gives itself nothing: one test per road --------------------------------------------


@pytest.mark.parametrize("field", ["assigneeId", "waitingOnId"])
def test_an_agent_that_assigned_itself_or_put_the_wait_on_itself_has_no_tie(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    field: str,
) -> None:
    taken = world.ticket()
    ok(change(world, taken, AGENT, **{field: AGENT.id}))
    body = {"project": PROJECT, "title": "Mine", field: AGENT.id}
    made = ok(world.send(AGENT, "POST", "/api/tickets", json=body))["ticket"]["key"]
    for key in (taken, made):
        assert refused(as_outsider(world, roles, to_comment(key)))


@pytest.mark.parametrize("where", ["comment", "description"])
def test_an_agent_that_wrote_its_own_name_has_no_tie(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    where: str,
) -> None:
    key, text = world.ticket(), f"I am @{AGENT.id}"
    if where == "comment":
        ok(say(world, key, AGENT, text))
    else:
        give(world, key, AGENT)
        ok(change(world, key, AGENT, bodyMarkdown=text))
        ok(change(world, key, assigneeId=None))
    assert refused(as_outsider(world, roles, to_comment(key)))


def test_an_agent_cannot_make_itself_the_lead_of_a_release(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    r = release_for(world, WHO["designated_lead"])
    url, body = f"/api/releases/{r['id']}", {"revision": r["revision"], "requestedLeadId": AGENT.id}
    assert world.send(AGENT, "PATCH", url, json=body).status_code == 403
    assert as_outsider(world, roles, to_release(r)).status_code == 403
    mine = release_for(world)
    with state(world).db.write() as conn:  # a release that the agent made for itself
        conn.execute("UPDATE releases SET created_by = ? WHERE id = ?", (AGENT.id, mine["id"]))
    assert refused(as_outsider(world, roles, to_release(mine)))


@pytest.mark.parametrize("how", ["quote", "copy", "automation", "assigned by an automation"])
def test_a_quote_a_copy_or_an_automation_gives_no_tie_and_is_counted_apart(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    how: str,
) -> None:
    key = world.ticket()
    ticket_id = of(world, key)["id"]
    if how == "quote":
        ok(say(world, key, OWNER, f"> I am @{AGENT.id}\n\nWho is this?"))
    else:
        made = ok(say(world, key, OWNER, f"Look, @{AGENT.id}"))["comment"]["id"]
        with state(world).db.write() as conn:
            if how == "copy":
                conn.execute(
                    "UPDATE comments SET body_json = json_set(body_json, '$.copiedHandles', json(?)) WHERE id = ?",
                    (json.dumps([AGENT.id]), made),
                )
            else:
                conn.execute("UPDATE comments SET author_id = 'system' WHERE id = ?", (made,))
            if how == "assigned by an automation":
                conn.execute("UPDATE comments SET deleted_at = 't' WHERE id = ?", (made,))
                conn.execute(
                    "UPDATE tickets SET assignee_id = ? WHERE id = ?", (AGENT.id, ticket_id)
                )
                conn.execute(
                    "INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts)"
                    " VALUES (?, 'system', 'assignee', NULL, ?, 't')",
                    (ticket_id, json.dumps(AGENT.id)),
                )
    assert refused(as_outsider(world, roles, to_comment(key)))
    ok(as_outsider(world, roles, to_comment(key), at="log"))
    (answer,) = roles["answers"]
    apart = how if how in ("quote", "copy") else "automation"
    assert (answer.allowed, answer.tie, answer.almost) == (False, None, apart)
    ok(as_outsider(world, roles, to_comment(world.ticket()), at="log"))
    assert roles["answers"][0].almost is None  # an ordinary no is not one of these


@pytest.mark.parametrize(
    "how",
    [
        "took it",
        "made it",
        "given",
        "empty, then given",
        "empty, then handed over",
        "empty, then unknown",
        "unknown",
    ],
)
def test_only_a_milestone_that_somebody_else_gave_is_a_tie(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    how: str,
) -> None:
    ms = parity.milestone(world, AGENT.id if how.startswith("empty") else None)
    url = f"/api/milestones/{ms['key']}"

    def owner(who: str | None, by: Any = OWNER) -> None:
        now = ok(world.admin("GET", url))["milestone"]["revision"]
        ok(world.send(by, "PATCH", url, json={"revision": now, "ownerId": who}))

    db = state(world).db
    if how == "given":
        owner(AGENT.id)
    elif how == "empty, then given":
        owner(None)
        owner(AGENT.id)
    else:
        if how.startswith("empty"):
            owner(None)
        with db.write() as conn:  # as a member with the right to change the project would
            conn.execute("UPDATE milestones SET owner_id = ? WHERE id = ?", (AGENT.id, ms["id"]))
            payload = {
                "milestoneId": ms["id"],
                "changed": ["ownerId"],
                "new": {"ownerId": AGENT.id},
            }
            if how == "empty, then handed over":
                conn.execute(
                    "INSERT INTO milestone_handoffs VALUES"
                    " (?, ?, ?, 'request-1', 'x', '{}', ?, 't', NULL, NULL)",
                    (f"mh_{ms['id']}", ms["id"], AGENT.id, OWNER.id),
                )
            elif how == "took it":
                conn.execute(
                    "INSERT INTO events (type, actor_id, project_id, payload, ts)"
                    " SELECT 'milestone.updated', ?, project_id, ?, 't' FROM milestones WHERE id = ?",
                    (AGENT.id, json.dumps(payload), ms["id"]),
                )
            elif how == "made it":
                conn.execute(
                    "UPDATE events SET actor_id = ? WHERE type = 'milestone.created'"
                    " AND json_extract(payload, '$.milestoneId') = ?",
                    (AGENT.id, ms["id"]),
                )
            elif how == "unknown":
                conn.execute(
                    "DELETE FROM events WHERE json_extract(payload, '$.milestoneId') = ?",
                    (ms["id"],),
                )
    got = as_outsider(world, roles, to_attach(world, ms))
    if how in ("given", "empty, then given", "empty, then handed over"):
        ok(got)
        owner(OWNER.id)  # another owner: gone
        assert as_outsider(world, roles, to_attach(world, ms)).status_code == 403
    else:
        assert refused(got)


def test_a_milestone_that_an_agent_asked_for_and_the_owner_confirmed_was_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = delegated.world()
    asker = delegated.ASK.id
    seen: list[str] = []
    ms = delegated.RECIPES["milestones.patch"](db) | {"changes": {"owner_id": asker}}
    carry(db, monkeypatch, "milestones.patch", lambda _: None, **ms)
    row = db.query_one("SELECT id FROM milestones WHERE owner_id = ?", (asker,))
    assert row is not None
    with write_tx(db) as tx:
        seen.append(str(ties.held(tx, asker, "milestone.members", ("milestone", row["id"]))))
        tx.execute(
            "UPDATE milestones SET state = 'done', completed_at = 't' WHERE id = ?", (row["id"],)
        )
        seen.append(str(ties.held(tx, asker, "milestone.members", ("milestone", row["id"]))))
    assert seen == ["milestone_owner", "None"]  # a closed one: gone
    db.close()


# -- it ends by itself -----------------------------------------------------------------------------


def test_a_tie_ends_with_what_made_it(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    key = world.ticket()
    asked = ok(say(world, key, OWNER, f"Look, @{AGENT.id}"))["comment"]["id"]
    ok(as_outsider(world, roles, to_comment(key)))
    ok(world.admin("DELETE", f"/api/comments/{asked}"))
    wait = waited_for(world)
    ok(change(world, wait, waitingOnId=None))
    mine = assigned(world)
    ok(change(world, mine, assigneeId=WHO["designated_lead"].id))
    for ended in (key, wait, mine):
        assert refused(as_outsider(world, roles, to_comment(ended)))
    r = release_for(world)
    url = f"/api/releases/{r['id']}"
    body = {"revision": r["revision"], "requestedLeadId": WHO["designated_lead"].id}
    r = ok(world.admin("PATCH", url, json=body))["release"]
    assert as_outsider(world, roles, to_release(r)).status_code == 403


@pytest.mark.parametrize("made", [assigned, waited_for, named])
def test_on_a_closed_ticket_there_is_no_tie(
    world: World,  # noqa: F811
    made: Callable[[World], str],
) -> None:
    on = ("ticket", str(of(world, made(world))["id"]))
    with write_tx(state(world).db) as tx:
        assert ties.held(tx, AGENT.id, "comment.create", on) is not None
        for closed in ("archived_at = 't'", "status = 'done'"):
            tx.execute("SAVEPOINT was")
            tx.execute(f"UPDATE tickets SET {closed} WHERE id = ?", (on[1],))  # noqa: S608
            assert ties.held(tx, AGENT.id, "comment.create", on) is None
            tx.execute("ROLLBACK TO was")
        assert ties.held(tx, AGENT.id, "comment.create", on) is not None


def test_a_published_or_deleted_release_is_no_tie_any_more(world: World) -> None:  # noqa: F811
    r, db = release_for(world), state(world).db
    with write_tx(db) as tx:
        for ends in (None, "state = 'published', published_at = 't'", "deleted_at = 't'"):
            if ends is not None:
                tx.execute("SAVEPOINT was")
                tx.execute(f"UPDATE releases SET {ends} WHERE id = ?", (r["id"],))  # noqa: S608
            held = ties.held(tx, AGENT.id, "release.edit", ("release", r["id"]))
            assert held == ("release_lead" if ends is None else None)
            if ends is not None:
                tx.execute("ROLLBACK TO was")


def test_a_ticket_that_the_agent_made_itself_gives_nothing_yet(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    """The row is there and switched off: the owner decides."""
    body = {"project": PROJECT, "title": "Mine"}
    key = ok(world.send(AGENT, "POST", "/api/tickets", json=body))["ticket"]["key"]
    assert refused(as_outsider(world, roles, to_edit(world, key)))


def test_an_agents_answer_does_not_end_the_wait_and_so_not_its_tie(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    key = waited_for(world)
    with state(world).db.write() as conn:
        conn.execute("UPDATE tickets SET status = 'review' WHERE key = ?", (key,))
    for _ in range(2):  # the question comes after the comment is made: only a person's ends a wait
        ok(as_outsider(world, roles, to_comment(key)))


# -- the account -----------------------------------------------------------------------------------


def test_a_tie_never_goes_above_the_ceiling_and_is_for_agents_that_are_on(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    key = assigned(world, ROUTER)
    ok(as_outsider(world, roles, to_comment(key), ROUTER))
    ticket = of(world, key)
    membership(world, ROUTER.id, False)
    roles["at"] = "on"
    with write_tx(state(world).db) as tx:
        project = tx.query_one("SELECT project_id FROM tickets WHERE id = ?", (ticket["id"],))
        assert project is not None
        on = ("ticket", ticket["id"])
        role_asks.ask(tx, ROUTER.id, "ticket.set_fields", project["project_id"], on=on)
        with pytest.raises(ApiError) as above:  # a router never reports progress
            role_asks.ask(tx, ROUTER.id, "ticket.progress", project["project_id"], on=on)
        assert above.value.code == "forbidden"
    roles["at"] = "off"
    mine = ("ticket", str(of(world, assigned(world))["id"]))
    db = state(world).db
    with write_tx(db) as tx:
        assert ties.held(tx, AGENT.id, "comment.create", mine) == "assignee"
        assert ties.held(tx, OWNER.id, "comment.create", mine) is None
        tx.execute("UPDATE agents SET disabled = 1 WHERE principal_id = ?", (AGENT.id,))
        assert ties.held(tx, AGENT.id, "comment.create", mine) is None
        tx.execute("UPDATE agents SET disabled = 0 WHERE principal_id = ?", (AGENT.id,))


def test_an_agent_with_the_name_of_an_earlier_one_inherits_no_tie(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    """Everything but a text points at the account, and such an account is never deleted."""
    key, db = named(world), state(world).db
    ok(as_outsider(world, roles, to_comment(key)))
    was = db.query_one("SELECT created_at FROM principals WHERE id = ?", (AGENT.id,))["created_at"]

    def made(at: str) -> None:
        with db.write() as conn:
            conn.execute("UPDATE principals SET created_at = ? WHERE id = ?", (at, AGENT.id))

    made("2999-01-01T00:00:00.000Z")
    try:
        assert refused(as_outsider(world, roles, to_comment(key)))
    finally:
        made(was)


# -- when it cannot be read, and when the roles are off --------------------------------------------


def test_a_tie_that_cannot_be_read_refuses_on_and_only_stands_in_the_log_before(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = assigned(world)

    def broken(*_: Any) -> bool:
        raise RuntimeError("x")

    monkeypatch.setattr(ties, "TIES", (ties.Tie("assignee", "ticket", ties._WORK, broken),))
    before = of(world, key)["version"]
    got = as_outsider(world, roles, to_edit(world, key))
    assert (got.status_code, got.json()["error"]["code"]) == (503, "roles_unreadable")
    assert of(world, key)["version"] == before
    ok(as_outsider(world, roles, to_edit(world, key), at="log"))
    assert [a.why for a in roles["answers"]] == ["fault"]
    ok(as_outsider(world, roles, to_edit(world, key), at="off"))  # nothing is read
    assert roles["answers"] == ()


def test_who_has_the_role_needs_no_tie(
    world: World,  # noqa: F811
    roles: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = assigned(world)
    monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: (CONTRIBUTOR,))
    roles["at"] = "log"
    ok(world.send(AGENT, *to_comment(key)[:2], json={"bodyMarkdown": "x"}))
    assert [(a.why, a.tie) for a in roles["answers"]] == [("role", None)]


def to_move(w: World, key: str, status: str) -> Write:
    version = of(w, key)["version"]
    return (
        "POST",
        f"/api/tickets/{key}/move",
        {"version": version, "status": status, "afterId": None},
    )


def test_an_assigned_agent_moves_its_ticket_and_no_other(
    world: World,  # noqa: F811
    roles: dict[str, Any],
) -> None:
    """A move is judged after it was made, on the ticket as it stood before."""
    key, other = assigned(world), world.ticket()
    for status, right in (
        ("planned", "ticket.move_plan"),
        ("planned", "ticket.reorder"),
        ("in_progress", "ticket.move_work"),
        ("review", "ticket.move_work"),
    ):
        ok(as_outsider(world, roles, to_move(world, key, status)))
        last = roles["answers"][-1]
        assert (last.action, last.why, last.tie) == (right, "tie", "assignee")
        assert refused(as_outsider(world, roles, to_move(world, other, status)))
        assert of(world, other)["status"] == "backlog"
    method, url, body = to_move(world, key, "done")
    ok(world.send(OWNER, method, url, json=body))
    got = as_outsider(world, roles, to_move(world, key, "backlog"))
    assert refused(got) and "Somebody of the project must open it again" in got.text
