"""CL-853: settings, repositories, labels, milestones and members ask the roles for exactly the action that the list of routes
names, and what the owner confirmed needs no role. The requests are those of the parity table: the real routes, in memory."""

import contextlib
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise, product
from pathlib import Path
from typing import Any

import pytest

import test_permission_parity as parity
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.permission_roles import Role
from crewhub_loops.domain import (
    agent_admin,
    features,
    held_roles,
    lead_by_key,
    project_access,
    role_asks,
)
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.uploads import entity_images
from permission_parity_world import ADMIN2, CREWHUB_LEAD
from test_permission_parity import PROBES, PROJECT, PROJECT_LEAD, WHO, World
from test_permission_parity import world as world
from test_role_asks_tickets import CASES as OF_TICKETS
from test_role_asks_tickets import made

Road = tuple[str, str]
Send = Callable[[World, Any, str | None], Any]
P, M = "/api/projects/{slug}", "/api/milestones/{ref}"
OWNER = WHO["admin"]


@dataclass(frozen=True)
class Case:
    road: Road
    action: str
    send: Send
    who: Any = ADMIN2
    confirmed: str | None = None  # the request of the owner's click that does this too


def probed(road: Road, action: str, who: Any = ADMIN2, confirmed: str | None = None) -> Case:
    return Case(road, action, PROBES[action], who, confirmed)


def variant(
    road: Road, action: str, fn: Any, who: Any = ADMIN2, confirmed: str | None = None
) -> Case:
    return Case(road, action, lambda w, p, s: fn(w, p, s, road), who, confirmed)


def lead_with_a_click(w: World, who: Any, state: str | None) -> Any:
    p = parity.new_project(w)
    body = {"revision": p["revision"], "leadId": "loop-lead"}
    return parity.sent_by(
        w, who, state == "delegation", "PATCH", f"/api/projects/{p['slug']}", json=body
    )


def switch(system: str) -> Send:
    def send(w: World, who: Any, state: str | None) -> Any:
        base = f"/api/projects/{PROJECT}"
        rows = w.admin("GET", f"{base}/feature-states").json()["entries"]
        row = next(e for e in rows if e["system"] == system and e["kind"] == "switch")
        body = {"enabled": bool(row["value"]), "revision": row["revision"]}
        return w.send(who, "PUT", f"{base}/features/{row['id']}", json=body)

    return send


def detach(w: World, who: Any, state: str | None) -> Any:
    ms = parity.milestone(w)
    t = parity.held_ticket(w, ms)
    body = {"revision": 1, "tickets": [{"id": t["id"], "version": t["version"]}], "reason": "No"}
    ms = w.admin("GET", f"/api/milestones/{ms['key']}").json()["milestone"]
    return w.send(
        who, "POST", f"/api/milestones/{ms['key']}/detach", json=body | {"revision": ms["revision"]}
    )


def held(w: World, who: Any, state: str | None) -> Any:
    ms = parity.milestone(w)
    return w.send(who, "POST", f"/api/milestones/{ms['key']}/tickets/new", json={"title": "H"})


def take_back(w: World, who: Any, state: str | None) -> Any:
    ms = parity.milestone(w)
    t = parity.held_ticket(w, ms)
    url = f"/api/milestones/{ms['key']}"
    ms = w.admin("GET", url).json()["milestone"]
    body = {"revision": ms["revision"], "tickets": [{"id": t["id"], "version": t["version"]}]}
    done = w.admin(
        "POST", f"{url}/handoff", json=body | {"requestId": f"back-{next(parity.COUNTER):06d}"}
    )
    assert done.status_code in (200, 201), done.text
    row = w.client.app.state.chl.db.query_one(  # type: ignore[attr-defined]
        "SELECT h.id, m.revision FROM milestone_handoffs h JOIN milestones m ON m.id = h.milestone_id"
        " WHERE m.id = ?",
        (ms["id"],),
    )
    return w.send(
        who, "POST", f"{url}/handoffs/{row['id']}/withdraw", json={"revision": row["revision"]}
    )


def ms(op: str) -> Case:
    road = ("POST", f"{P}/milestones" if op == "create" else f"{M}/{op}")
    return variant(road, "milestone.admin", parity._milestone_variant, confirmed=f"milestones.{op}")


CASES = [
    probed(("PATCH", P), "project.configure", confirmed="projects.patch"),
    probed(("PATCH", P), "project.admin_fields", confirmed="projects.patch"),
    Case(("PATCH", P), "project.lead", lead_with_a_click, confirmed="projects.patch"),
    Case(("POST", "/api/projects"), "project.lead", PROBES["project.create_archive"], confirmed="projects.create"),
    probed(("PUT", f"{P}/features"), "project.features", confirmed="features.set"),
    *(
        Case(("PUT", f"{P}/features/{{feature_id}}"), "project.feature_switch", switch(system))
        for system in ("features", "plugins", "automations", "scheduledTasks")
    ),
    probed(("PUT", f"{P}/rules"), "project.rules"),
    variant(("PUT", f"{P}/image"), "project.image", parity._image_write, OWNER),
    probed(("DELETE", f"{P}/image"), "project.image", OWNER),
    probed(("POST", f"{P}/links"), "project.links", OWNER),
    variant(("PATCH", f"{P}/links/{{link_id}}"), "project.links", parity._change_project_link, OWNER),
    variant(("DELETE", f"{P}/links/{{link_id}}"), "project.links", parity._change_project_link, OWNER),
    variant(("POST", f"{P}/repos"), "project.repos", parity._create_repo, confirmed="repos.create"),
    probed(("PATCH", f"{P}/repos/{{repo_id}}"), "project.repos", confirmed="repos.patch"),
    probed(("POST", f"{P}/repos/{{repo_id}}/retire"), "project.repo_admin", confirmed="repos.retire"),
    variant(("POST", f"{P}/repos/{{repo_id}}/unretire"), "project.repo_admin", parity._restore_or_target, confirmed="repos.unretire"),
    variant(("PUT", f"{P}/release-target"), "project.repo_admin", parity._restore_or_target, confirmed="repos.target"),
    variant(("POST", f"{P}/labels"), "project.labels", parity._label_variant, confirmed="labels.create"),
    probed(("PATCH", f"{P}/labels/{{label_id}}"), "project.labels", confirmed="labels.patch"),
    variant(("DELETE", f"{P}/labels/{{label_id}}"), "project.labels", parity._label_variant, confirmed="labels.delete"),
    probed(("PUT", "/api/agents/{name}/projects/{slug}"), "project.members_add", OWNER, "membership.set"),
    probed(("DELETE", "/api/agents/{name}/projects/{slug}"), "project.members_remove", confirmed="membership.set"),
    probed(("PATCH", M), "milestone.admin", confirmed="milestones.patch"),
    *map(ms, ("create", "move", "archive", "restore")),
    probed(("DELETE", M), "milestone.delete"),
    probed(("POST", f"{M}/attach"), "milestone.members"),
    Case(("POST", f"{M}/detach"), "milestone.members", detach),
    Case(("POST", f"{M}/tickets/new"), "milestone.members", held),
    probed(("POST", f"{M}/handoff"), "milestone.handoff"),
    Case(("POST", f"{M}/handoffs/{{handoff_id}}/withdraw"), "milestone.handoff", take_back),
]  # fmt: skip
GLOBAL_LABELS = {("POST", "/api/labels"), ("PATCH", "/api/labels/{label_id}"), ("DELETE", "/api/labels/{label_id}")}  # fmt: skip
ELSEWHERE = {  # in `test_role_asks_rest`, which says that no route is left
    "project.automations",
    "project.first_roles",
    "project.manage_access",
    "project.report_comment_edit",
    "project.reports",
    "project.reports_bulk",
    "project.reports_change",
    "project.reports_export",
}


def test_every_route_and_every_action_of_it_has_a_case() -> None:
    of_tickets = {(c.road, c.action) for c in OF_TICKETS}
    roads = {
        (road, action)
        for road, actions in catalogue.ROADS.items()
        for action in actions
        if action.startswith(("project.", "milestone."))
        and catalogue.action(action).scope == "project"
        and (road, action) not in of_tickets
        and road not in GLOBAL_LABELS  # a label for all projects belongs to none
        and action not in ELSEWHERE
    }
    assert {(c.road, c.action) for c in CASES} == roads
    asked = {name for name, actions in role_asks.CONFIRMED.items() if actions}
    assert {c.confirmed for c in CASES if c.confirmed} == asked


@dataclass
class Watch:
    """The requests of one caller on one road, and what each asked."""

    who: str
    road: Road
    refuse: int = 0  # which of them holds no role; 0 is none
    asked: list[list[tuple[str, str]]] = field(default_factory=list)
    now: bool = False

    def is_it(self, who: Any, method: str, url: str) -> bool:
        path = re.sub(r"\\{[a-z_]+\\}", "[^/]+", re.escape(self.road[1]))
        return (
            who.id == self.who
            and method == self.road[0]
            and re.fullmatch(path, url.split("?")[0]) is not None
        )


@pytest.fixture
def watched(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str, Road], Watch]]:  # noqa: F811
    ask, send = role_asks.ask, world.send
    watch = Watch("", ("", ""))

    def listen(tx: Tx, who: str, action: str, project: str, **more: Any) -> None:
        if watch.now:
            watch.asked[-1].append((who, action))
        ask(tx, who, action, project, **more)

    def one(who: Any, method: str, url: str, **more: Any) -> Any:
        before = watch.now  # the first use of an account makes it, in a request of its own
        watch.now = watch.is_it(who, method, url)
        if watch.now:
            watch.asked.append([])
        try:
            return send(who, method, url, **more)
        finally:
            watch.now = before

    def kinds(tx: Tx, who: str, project: str) -> tuple[str, ...]:
        return () if watch.now and len(watch.asked) == watch.refuse else ("admin",)

    monkeypatch.setattr(role_asks, "ask", listen)
    monkeypatch.setattr(held_roles, "kinds", kinds)
    monkeypatch.setattr(world, "send", one)

    def start(who: str, road: Road) -> Watch:
        watch.who, watch.road = who, road
        return watch

    yield start


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.road[0]} {c.action} {c.road[1]}")
def test_a_route_asks_its_action_and_without_it_refuses(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    watched: Callable[[str, Road], Watch],
    case: Case,
) -> None:
    watch = watched(case.who.id, case.road)
    monkeypatch.setattr(project_access, "position", lambda _: "log")
    done = case.send(world, case.who, None)
    assert done.status_code in (200, 201, 204), done.text
    assert watch.asked[-1] == [(case.who.id, case.action)]
    if case.action == "project.image" and case.road[0] == "PUT":
        return  # its refusal comes after the upload: the test below
    which = len(watch.asked)
    watch.asked.clear()
    watch.refuse = which
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    refused = case.send(world, case.who, None)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["detail"] == {"reason": "no_role", "action": case.action}


def test_a_refused_picture_leaves_no_file_and_no_row(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = world.client.app.state.chl.services["uploads"]  # type: ignore[attr-defined]
    stored, gone = Path("stored"), []
    monkeypatch.setattr(entity_images.store, "commit", lambda *_: stored)
    monkeypatch.setattr(entity_images.store, "discard", gone.append)
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    with pytest.raises(ApiError) as refused:
        entity_images._swap(
            service, OWNER, OWNER.id, "project", PROJECT, "at_no", "key", Path("up"), 1, "digest"
        )
    assert refused.value.detail == {"reason": "no_role", "action": "project.image"}
    assert gone == [stored] and entity_images.current(service, "project", PROJECT) is None
    assert service.db.query("SELECT 1 FROM attachments WHERE id = 'at_no'") == []


@pytest.fixture
def on_with_a_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[role_asks.Answer]]:
    """The roles are on; the installation lead comes in with its admin key. What it was answered."""
    said: list[role_asks.Answer] = []
    judge = role_asks._enforced

    def answer(tx: Tx, who: str, *more: Any) -> role_asks.Answer:
        got = judge(tx, who, *more)
        said.extend([got] if who == CREWHUB_LEAD.id else [])
        return got

    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(
        held_roles,
        "kinds",
        lambda _, who, __: ("admin_key",) if who == CREWHUB_LEAD.id else ("admin",),
    )
    monkeypatch.setattr(role_asks, "_enforced", answer)
    yield said


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.confirmed], ids=lambda c: f"{c.confirmed} {c.action}"
)
def test_what_the_owner_confirmed_goes_on_without_a_role(
    world: World,  # noqa: F811
    on_with_a_key: list[role_asks.Answer],
    case: Case,
) -> None:
    got = case.send(world, WHO["admin_key"], "delegation")
    assert got.status_code in (200, 201, 204), got.text
    assert [(a.action, a.why) for a in on_with_a_key] == [(case.action, "confirmed")]


def test_the_switch_of_a_feature_is_for_a_person_also_behind_the_route(world: World) -> None:  # noqa: F811
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    for who in (CREWHUB_LEAD, WHO["agent"]):
        with pytest.raises(ApiError, match="Only a person"):
            features.switch_feature(
                db, None, PROJECT, "milestones", True, revision=0, principal=who
            )


def test_a_held_ticket_that_starts_with_the_ready_label_is_counted_apart(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        role_asks, "note_ready_label", lambda _, who, __, on: seen.append((who, on))
    )
    url = f"/api/milestones/{parity.milestone(world)['key']}/tickets/new"
    for labels in ([], [AWAITING_DEPLOY_ID]):
        got = world.send(ADMIN2, "POST", url, json={"title": "H", "labels": labels})
        assert got.status_code == 201, got.text
    assert seen == [(ADMIN2.id, True)]


def test_an_older_page_hears_so_before_the_roles_are_asked(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    base = f"/api/projects/{PROJECT}"
    rule = world.admin("GET", f"{base}/rules").json()["rules"][0]
    old = {"key": rule["key"], "value": rule["value"], "revision": rule["revision"] + 7}
    got = world.send(ADMIN2, "PUT", f"{base}/rules", json={"changes": [old]})
    assert got.status_code == 409, got.text


def test_an_edit_that_changes_nothing_asks_nothing(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w, asked = world, []
    project, repo, target = parity.new_project(w), parity.new_repo(w), parity.milestone(w)
    base = f"/api/projects/{PROJECT}"
    body = {"name": f"Same {next(parity.COUNTER)}", "color": "coral"}
    label = w.admin("POST", f"{base}/labels", json=body).json()["label"]
    ask = role_asks.ask
    monkeypatch.setattr(role_asks, "ask", lambda *a, **k: asked.append(a[2]) or ask(*a, **k))
    for url, sent in (
        (
            f"/api/projects/{project['slug']}",
            {"revision": project["revision"], "name": project["name"]},
        ),
        (
            f"{base}/repos/{repo['id']}",
            {
                "revision": repo["revision"],
                "defaultBranch": repo["defaultBranch"],
                "seen": {"repo": repo["fullName"], "branch": repo["defaultBranch"]},
            },
        ),
        (f"{base}/labels/{label['id']}", {"revision": label["revision"], **body}),
        (
            f"/api/milestones/{target['key']}",
            {"revision": target["revision"], "title": target["title"]},
        ),
    ):
        got = w.admin("PATCH", url, json=sent)
        assert got.status_code == 200, got.text
    already = w.admin("PUT", f"/api/agents/{WHO['agent'].id}/projects/{PROJECT}")
    assert already.status_code == 200, already.text
    made = w.admin("POST", "/api/labels", json={**body, "name": body["name"] + " all"})
    assert made.status_code == 201, made.text  # for all projects: no project to ask
    assert asked == []
    sent = {
        "revision": project["revision"],
        "name": "Other",
        "appNote": "own",
        "leadId": "loop-lead",
    }
    done = w.admin("PATCH", f"/api/projects/{project['slug']}", json=sent)
    assert done.status_code == 200, done.text
    assert asked == ["project.configure", "project.admin_fields", "project.lead"]


# -- the installation lead chooses the lead of a project without a click ------------------------


def own_agent(w: World) -> str:
    name = f"made-{next(parity.COUNTER)}"
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    with write_tx(db) as tx:
        agent_admin.create_agent_rows(
            tx, actor_id=CREWHUB_LEAD.id, name=name, display_name=name, herdr_session="main"
        )
    return name


def choose(w: World, name: str, confirmed: bool = False) -> Any:
    p = parity.new_project(w)
    url, body = f"/api/projects/{p['slug']}", {"revision": p["revision"], "leadId": name}
    if confirmed:
        return parity.delegated(w, "PATCH", url, json=body)
    return w.send(CREWHUB_LEAD, "PATCH", url, json=body)


OWN = (
    "Only with the owner's click may you make yourself the lead of a project, or an agent that you"
    " made, gave a key or asked to start. Ask with the owner's message."
)
OTHERS = (
    "Only with the owner's click may you choose the lead of a project."
    " Ask with the owner's message."
)


@pytest.mark.parametrize("which", ["itself", "its own", "another"])
def test_choosing_a_lead_takes_the_click_and_the_click_helps(
    world: World,  # noqa: F811
    on_with_a_key: list[role_asks.Answer],
    which: str,
) -> None:
    name = {"itself": CREWHUB_LEAD.id, "another": "loop-lead"}.get(which) or own_agent(world)
    refused = choose(world, name)
    assert (refused.status_code, refused.json()["error"]) == (
        403,
        {
            "code": "forbidden",
            "message": OTHERS if which == "another" else OWN,
            "detail": {"reason": "owner_click"},
        },
    )
    done = choose(world, name, confirmed=True)
    assert done.status_code == 200 and done.json()["project"]["lead"]["id"] == name, done.text
    assert [a.why for a in on_with_a_key] == ["confirmed"]


@pytest.mark.parametrize("position", ["off", "log", "on"])
@pytest.mark.parametrize("which", ["itself", "its own", "another"])
def test_a_new_project_takes_the_click_whoever_becomes_its_lead(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    position: str,
    which: str,
) -> None:
    """The way around `lead_by_key`: a project of its own, with itself as the lead from the start."""
    name = {"itself": CREWHUB_LEAD.id, "another": "loop-lead"}.get(which) or own_agent(world)
    monkeypatch.setattr(project_access, "position", lambda _: position)
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    n = next(parity.COUNTER)
    key = "N" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    body = {"slug": f"new{n}", "key": key, "name": f"new{n}", "leadId": name}
    refused = world.send(CREWHUB_LEAD, "POST", "/api/projects", json=body)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["message"] == "A request message is required"
    assert db.query_one("SELECT 1 FROM projects WHERE slug = ?", (body["slug"],)) is None
    made = parity.delegated(world, "POST", "/api/projects", json=body)
    assert made.status_code == 201 and made.json()["project"]["lead"]["id"] == name, made.text


def test_nobody_hears_of_the_click_when_it_would_not_help(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = parity.new_project(world)
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    url = f"/api/projects/{p['slug']}"
    body = {"revision": p["revision"], "leadId": "loop-lead"}
    ordinary = world.send(ADMIN2, "PATCH", url, json=body)  # somebody without the role
    assert ordinary.json()["error"]["detail"] == {"reason": "no_role", "action": "project.lead"}
    for who, sent in (
        (WHO["agent"], body),  # may not even with a message
        (CREWHUB_LEAD, {**body, "leadId": "nobody-here"}),  # no such agent
        (CREWHUB_LEAD, {**body, "revision": p["revision"] + 1}),  # an older page
        (CREWHUB_LEAD, {**body, "leadId": p["lead"]["id"]}),  # changes nothing
    ):
        got = world.send(who, "PATCH", url, json=sent)
        assert "click" not in got.text, got.text


def test_on_log_every_such_choice_is_counted_apart_and_off_counts_nothing(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[role_asks.Answer] = []
    remember = role_asks.replace

    def listen(answer: Any, **more: Any) -> Any:
        got = remember(answer, **more)
        seen.extend([got] if got.apart else [])
        return got

    monkeypatch.setattr(role_asks, "replace", listen)
    names = (CREWHUB_LEAD.id, own_agent(world), "loop-lead")
    for position in ("log", "off"):
        monkeypatch.setattr(project_access, "position", lambda _, now=position: now)
        for name in names:
            assert choose(world, name).status_code == 200
    who = (CREWHUB_LEAD.id, "project.lead")
    assert [(a.apart, (a.actor_id, a.action)) for a in seen] == [
        ("lead: itself", who),
        ("lead: its own", who),
        ("lead: another", who),
    ]


@pytest.mark.parametrize("position", ["log", "on"])
def test_a_bond_that_cannot_be_read_refuses_nothing_on_log(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    position: str,
) -> None:
    said: list[str] = []
    note = role_asks.note_lead
    monkeypatch.setattr(project_access, "position", lambda _: position)
    monkeypatch.setattr(lead_by_key, "whose", lambda *_: 1 / 0)
    monkeypatch.setattr(
        role_asks,
        "note_lead",
        lambda *a: said.append(a[3]) or note(*a),  # type: ignore[func-returns-value]
    )
    if position == "log":
        assert choose(world, "loop-lead").json()["project"]["lead"]["id"] == "loop-lead"
        assert said == ["unreadable"]
    else:
        with pytest.raises(ZeroDivisionError):
            choose(world, "loop-lead")
        assert said == []


BONDS = {
    "a key it registered": "INSERT INTO audit_entries (ts, actor_id, action, target_id, outcome)"
    " VALUES ('t', :actor, 'keys.register', :agent, 'registered')",
    "a key it made": "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, made_by)"
    " VALUES ('f-test', :agent, 'd-test', 't', :actor)",
    "a start it asked": "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at)"
    " VALUES ('ls_test', :agent, :actor, 't')",
    "a start of the old kind": "INSERT INTO agent_actions (id, kind, lane_id, target_agent_id,"
    " params, params_hash, expected_revision, state, requested_by, created_at)"
    " VALUES ('ac_test', 'start', 'la_test', :agent, '{}', printf('%064d', 0), 1, 'done', :actor, 't')",
}


@pytest.mark.parametrize("bond", BONDS)
def test_what_crewhub_can_see_of_the_bond(world: World, bond: str) -> None:  # noqa: F811
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    ids = {"agent": PROJECT_LEAD, "actor": CREWHUB_LEAD.id}
    with pytest.raises(RuntimeError, match="undone"), write_tx(db) as tx:
        assert lead_by_key.whose(tx, CREWHUB_LEAD.id, PROJECT_LEAD) == "another"
        tx.execute("PRAGMA defer_foreign_keys = ON")  # the lane of the old kind is not made
        tx.execute(BONDS[bond], ids)
        assert lead_by_key.whose(tx, CREWHUB_LEAD.id, PROJECT_LEAD) == "its own"
        assert lead_by_key.whose(tx, "loop-lead", PROJECT_LEAD) == "another"
        raise RuntimeError("undone")


def test_a_renamed_agent_is_the_same_agent_under_every_name(world: World) -> None:  # noqa: F811
    """Renamed twice, on both sides: the bond was made under any of the names."""
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    leads, agents = ([f"{who}-{n}" for n in (1, 2, 3)] for who in ("renamed-lead", "renamed-made"))
    whose = lead_by_key.whose

    def rename(tx: Tx) -> None:
        for old, new in [*pairwise(leads), *pairwise(agents)]:
            tx.execute(
                "UPDATE agents SET disabled = 1, successor_id = ? WHERE principal_id = ?",
                (new, old),
            )

    with pytest.raises(RuntimeError, match="undone"), write_tx(db) as tx:
        for name in (*leads, *agents):
            agent_admin.create_agent_rows(
                tx, actor_id=OWNER.id, name=name, display_name=name, herdr_session="main"
            )
        tx.execute("PRAGMA defer_foreign_keys = ON")
        for sql, lead, agent in product(BONDS.values(), leads, agents):
            with contextlib.suppress(LookupError), tx.savepoint():
                tx.execute(sql, {"agent": agent, "actor": lead})
                rename(tx)
                for two in product((leads[0], leads[-1]), (agents[0], agents[-1])):
                    assert whose(tx, *two) == "its own"
                assert whose(tx, "loop-lead", agents[-1]) == "another"
                assert whose(tx, leads[-1], PROJECT_LEAD) == "another"
                raise LookupError  # undone: the next bond stands alone
        rename(tx)
        assert {whose(tx, *two) for two in product(leads, leads)} == {"itself"}
        assert {whose(tx, *two) for two in product(leads, agents)} == {"another"}
        raise RuntimeError("undone")


def test_two_rights_make_a_ticket_without_the_right_to_make_one(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The roles page says so in two sentences (`roleContents.alsoMembers`, `alsoDraft`). When this
    turns red, one of them is not true any more: change both the page and this."""
    who, ms, right = WHO["member"], parity.milestone(world), ["milestone.members"]
    kinds, roles = held_roles.kinds, held_roles.roles_or_fault

    def one_right(*args: Any) -> Any:
        mine = (Role("made-up", "", frozenset(right)),)
        return mine if who.id in args else roles(*args)

    monkeypatch.setattr(held_roles, "kinds", lambda *a: ("member",) if who.id in a else kinds(*a))
    monkeypatch.setattr(held_roles, "roles_or_fault", one_right)
    monkeypatch.setattr(project_access, "position", lambda _: "on")

    def makes_a_plain_one() -> bool:
        plain = {"project": PROJECT, "title": "Plain"}
        return bool(world.send(who, "POST", "/api/tickets", json=plain).status_code != 403)

    assert not makes_a_plain_one()
    url = f"/api/milestones/{ms['key']}/tickets/new"
    held_one = made(world.send(who, "POST", url, json={"title": "H"}))["ticket"]
    assert (held_one["status"], held_one["milestone"]["key"]) == ("backlog", ms["key"])

    right[:] = ["release.draft"]
    assert not makes_a_plain_one()
    draft = made(parity.make_draft(world, who)[0])["release"]
    carrier = world.admin("GET", f"/api/tickets/{draft['carrier']['key']}").json()["ticket"]
    parity.discard_draft(world, draft)
    assert carrier["createdBy"]["id"] == who.id
