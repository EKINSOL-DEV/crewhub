"""CL-853: releases, deploys, reports, automations, scheduled tasks and plugins ask the roles for exactly the action that the
list of routes names. The requests are those of the parity table: the real routes, in memory. With these every route of a
project asks, but for a move between columns (the status rules) and Intake (which asks the roles itself)."""

import itertools
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import test_permission_parity as parity
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.domain import (
    automation_decider,
    automation_recovery,
    held_roles,
    project_access,
    report_export,
    ties,
)
from crewhub_loops.plugins.errors import CoreRefusal
from crewhub_loops.plugins.loader import read_manifest
from permission_parity_world import ADMIN2
from sdk2_context import clicked, opened_sdk2_context
from test_copied_text_redact import _open_ticket, _person
from test_permission_parity import PROJECT, PROJECT_LEAD, VARIANT_PROBES, WHO, World
from test_permission_parity import world as world
from test_report_system import _world
from test_role_asks_projects import CASES as OF_PROJECTS
from test_role_asks_projects import GLOBAL_LABELS, Case, Road, Watch, probed, variant
from test_role_asks_projects import watched as watched
from test_role_asks_tickets import CASES as OF_TICKETS

P, R = "/api/projects/{slug}", "/api/releases/{release_id}"
AUTOMATIONS, TASKS = f"{P}/automations", f"{P}/scheduled-tasks"
OWNER, AGENT = WHO["admin"], WHO["agent"]
LEAD = next(who for who in WHO.values() if who.id == PROJECT_LEAD)
RULE = {
    "name": "Label new tickets",
    "when": {"type": "created"},
    "actions": [{"type": "add_label", "label": "board"}],
}
TASK = {"agent": "@lead", "instruction": "Summarize.", "schedule": {"kind": "every_hours", "n": 6}}
FAMILY: dict[str, tuple[str, dict[str, Any]]] = {
    "automation": (f"/api/projects/{PROJECT}/automations", RULE),
    "task": (f"/api/projects/{PROJECT}/scheduled-tasks", TASK),
}


def body_of(kind: str, version: int | None = None) -> dict[str, Any]:
    body = {**FAMILY[kind][1], "name": f"Rule {next(parity.COUNTER)}", "state": "draft"}
    return body | ({} if version is None else {"version": version})


def made(w: World, kind: str) -> dict[str, Any]:
    w.label("board")
    got = w.admin("POST", FAMILY[kind][0], json=body_of(kind))
    assert got.status_code == 201, got.text
    return dict(got.json()[kind])


def create(kind: str) -> Any:
    def send(w: World, who: Any, _: str | None) -> Any:
        w.label("board")
        return w.send(who, "POST", FAMILY[kind][0], json=body_of(kind))

    return send


def change(kind: str, method: str) -> Any:
    def send(w: World, who: Any, _: str | None) -> Any:
        row = made(w, kind)
        url = f"{FAMILY[kind][0]}/{row['id']}"
        if method == "PUT":
            return w.send(who, "PUT", url, json=body_of(kind, row["version"]))
        return w.send(who, "DELETE", f"{url}?version={row['version']}")

    return send


def settle(kind: str, op: str) -> Any:
    def send(w: World, who: Any, _: str | None) -> Any:
        w.label("board")
        url = f"{FAMILY[kind][0]}/proposals"
        body = {k: v for k, v in body_of(kind).items() if k != "state"}
        with parity.proposal_membership(w, AGENT, True), pytest.MonkeyPatch.context() as mp:
            mp.setattr(project_access, "position", lambda _: "off")  # only the preparation
            row = w.send(AGENT, "POST", url, json={"reason": "r", kind: body})
        assert row.status_code == 201, row.text
        row = row.json()[kind]
        return w.send(who, "POST", f"{url}/{row['id']}/{op}", json={"version": row["version"]})

    return send


def layout(w: World, who: Any, _: str | None) -> Any:
    url = f"{FAMILY['automation'][0]}/layout"
    now = w.admin("GET", url).json()["layout"]
    return w.send(who, "PUT", url, json={"nodes": now["nodes"], "version": now["version"]})


def tasks_settings(w: World, who: Any, _: str | None) -> Any:
    now = w.admin("GET", FAMILY["task"][0]).json()["settings"]
    body = {"enabled": now["enabled"], "version": now["version"]}
    return w.send(who, "PUT", f"/api/projects/{PROJECT}/scheduled-tasks-settings", json=body)


def drafts_url(w: World) -> str:
    slug = parity.new_project(w)["slug"]
    with w.client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE projects SET type = 'development' WHERE slug = ?", (slug,))
    return f"/api/projects/{slug}/automations/drafts/install"


def drafts(w: World, who: Any, _: str | None) -> Any:
    got = w.send(who, "POST", drafts_url(w))
    assert got.status_code != 201 or got.json()["created"]
    return got


def dismiss(w: World, who: Any, _: str | None) -> Any:
    """The missed event itself is made up; the route and the function around it are the real ones."""
    url = f"{FAMILY['automation'][0]}/recovery"
    revision = w.admin("GET", url).json()["recovery"]["revision"]
    with pytest.MonkeyPatch.context() as mp:
        records = automation_recovery.store.records
        missed = SimpleNamespace()
        mp.setattr(
            automation_recovery.store,
            "records",
            lambda *a, sequence=None, **k: [missed] if sequence else records(*a, **k),
        )
        mp.setattr(automation_recovery.store, "dismiss", lambda *_: None)
        return w.send(who, "POST", f"{url}/7/dismiss", json={"revision": revision})


def of(name: str, road: Road, action: str, who: Any = ADMIN2) -> Case:
    return variant(road, action, VARIANT_PROBES[name], who)


REPORT = f"{P}/reports/{{number}}"
CHANGE_REPORT = "project.reports_change:delete-archive-restore-comment-roads"
DRAFT_RELEASE = "release.draft:create-and-withdraw-roads"
STOP_DEPLOY = "deploy.manage:cancel-and-force-release"
MANAGE = "project.automations"
CASES = [
    of(DRAFT_RELEASE, ("POST", f"{P}/releases"), "release.draft"),
    probed(("POST", f"{R}/publish-request"), "release.draft"),
    of(DRAFT_RELEASE, ("DELETE", f"{R}/publish-request"), "release.draft"),
    probed(("DELETE", R), "release.delete"),
    probed(("PATCH", R), "release.edit"),
    probed(("POST", f"{R}/publish"), "release.publish"),
    probed(("POST", f"{R}/tag"), "release.tag"),
    probed(("POST", f"{R}/app-note"), "release.app_note"),
    probed(("POST", f"{P}/deploys"), "deploy.manage", OWNER),
    of(STOP_DEPLOY, ("POST", "/api/deploys/{ident}/cancel"), "deploy.manage", OWNER),
    of(STOP_DEPLOY, ("POST", "/api/deploys/{ident}/force-release"), "deploy.manage", OWNER),
    probed(("POST", f"{P}/reports"), "project.reports"),
    probed(("POST", f"{P}/reports/export"), "project.reports_export"),
    of("project.reports:comment-road", ("POST", f"{REPORT}/comments"), "project.reports"),
    *(
        of("comment.create:threads-roads", road, "comment.create")
        for road in (("POST", f"{P}/threads"), ("POST", "/api/threads/{thread_id}/messages"))
    ),
    *(
        of(
            "comment.create:close-thread-roads",
            ("POST", f"/api/threads/{{thread_id}}/{end}"),
            "comment.create",
        )
        for end in ("close", "reopen")
    ),
    *(
        of(
            "comment.erase_text:threads-roads",
            ("POST", f"/api/threads/{{thread_id}}/{end}"),
            "comment.erase_text",
        )
        for end in ("messages/{number}/erase", "title/erase")
    ),
    probed(("PATCH", REPORT), "project.reports_change"),
    of(CHANGE_REPORT, ("DELETE", REPORT), "project.reports_change"),
    of(CHANGE_REPORT, ("POST", f"{REPORT}/archive"), "project.reports_change"),
    of(CHANGE_REPORT, ("POST", f"{REPORT}/restore"), "project.reports_change"),
    of(CHANGE_REPORT, ("DELETE", f"{REPORT}/comments/{{comment_id}}"), "project.reports_change"),
    Case(
        ("PATCH", f"{REPORT}/comments/{{comment_id}}"),
        "project.report_comment_edit",
        lambda w, who, _: parity.PROBES["project.report_comment_edit"](w, who, "author"),
    ),
    probed(("POST", f"{P}/reports/archive"), "project.reports_bulk"),
    of(
        "project.reports_bulk:undo-road",
        ("POST", f"{P}/reports/archive/{{batch}}/undo"),
        "project.reports_bulk",
    ),
    Case(("POST", AUTOMATIONS), MANAGE, create("automation")),
    Case(("PUT", f"{AUTOMATIONS}/{{automation_id}}"), MANAGE, change("automation", "PUT")),
    Case(("DELETE", f"{AUTOMATIONS}/{{automation_id}}"), MANAGE, change("automation", "DELETE")),
    Case(("PUT", f"{AUTOMATIONS}/layout"), MANAGE, layout),
    probed(("PUT", f"{AUTOMATIONS}/settings"), MANAGE),
    Case(("POST", f"{AUTOMATIONS}/drafts/install"), MANAGE, drafts),
    Case(("POST", f"{AUTOMATIONS}/recovery/{{sequence}}/dismiss"), MANAGE, dismiss),
    *(
        Case(("POST", f"{url}/proposals/{{proposal_id}}/{op}"), MANAGE, settle(kind, op))
        for (kind, url), op in itertools.product(
            (("automation", AUTOMATIONS), ("task", TASKS)), ("open", "decline")
        )
    ),
    Case(("POST", TASKS), MANAGE, create("task")),
    Case(("PUT", f"{TASKS}/{{task_id}}"), MANAGE, change("task", "PUT")),
    Case(("DELETE", f"{TASKS}/{{task_id}}"), MANAGE, change("task", "DELETE")),
    Case(("PUT", f"{TASKS}-settings"), MANAGE, tasks_settings),
    *(
        Case(road, "automation.propose", lambda w, _, __, send=send: send(w, AGENT), AGENT)
        for road, send in (
            (
                ("POST", f"{AUTOMATIONS}/proposals"),
                lambda w, who: parity.PROBES["automation.propose"](w, who, "project_member"),
            ),
            (
                ("POST", f"{TASKS}/proposals"),
                lambda w, who: parity._scheduled_proposal(w, who, "project_member", ("", "")),
            ),
        )
    ),
]
MOVE = ("POST", "/api/tickets/{ref}/move")  # the status rules ask, in the piece about moving
HELLO = catalogue.HELLO_COMMENT_ROAD  # its case is in `test_plugins`, where the plugin is loaded


def test_with_these_every_route_of_a_project_has_a_case() -> None:
    roads = {
        (road, action)
        for road, actions in catalogue.ROADS.items()
        for action in actions
        if catalogue.action(action).scope == "project"
        and road not in (MOVE, HELLO)
        and road not in GLOBAL_LABELS
        and not action.startswith("intake.")
    }
    cases = [(c.road, c.action) for c in (*OF_TICKETS, *OF_PROJECTS, *CASES)]
    assert set(cases) - roads == {(("POST", "/api/projects"), "project.lead")} - roads
    assert roads - set(cases) == set()


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.road[0]} {c.action} {c.road[1]}")
def test_a_route_asks_its_action_and_without_it_refuses(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    watched: Callable[[str, Road], Watch],  # noqa: F811
    case: Case,
) -> None:
    monkeypatch.setattr(automation_decider, "paused", lambda *_: False)
    watch = watched(case.who.id, case.road)
    monkeypatch.setattr(project_access, "position", lambda _: "log")
    done = case.send(world, case.who, None)
    assert done.status_code in (200, 201, 204), done.text
    assert watch.asked[-1] == [(case.who.id, case.action)]
    which = len(watch.asked)
    watch.asked.clear()
    watch.refuse = which
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    refused = case.send(world, case.who, None)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["detail"] == {"reason": "no_role", "action": case.action}


def test_a_comment_of_another_plugin_asks_the_ordinary_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _world()
    _person(db)
    key, _ = _open_ticket(db, 1)
    project = db.query_one("SELECT project_id FROM tickets WHERE key = ?", (key,))["project_id"]
    hello = read_manifest(Path(__file__).resolve().parents[3] / "plugins" / "hello")
    manifest = hello.model_copy(update={"id": "another"})
    ctx = opened_sdk2_context(manifest, db, Bus())
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    with pytest.raises(ApiError) as refused, clicked("another", "lead", project):
        ctx.comment(key, actor_id="lead", text="hello")
    assert refused.value.detail == {"reason": "no_role", "action": "comment.create"}
    for position in ("off", "log", "on"):  # no question is asked about crewhub itself
        monkeypatch.setattr(project_access, "position", lambda _, at=position: at)
        with pytest.raises(CoreRefusal, match="cannot write as crewhub itself"):
            ctx.comment(key, actor_id="system", text="hello")
    assert db.query_one("SELECT count(*) AS n FROM comments")["n"] == 0
    on = ("ticket", db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"])
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ("agent",))
    monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: ())
    monkeypatch.setattr(ties, "held", lambda *asked: "mention" if asked[-1] == on else None)
    with clicked("another", "lead", project):
        assert ctx.comment(key, actor_id="lead", text="hello")["ticket_id"] == on[1]


def test_what_changes_nothing_asks_nothing(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same report, the same comment and drafts that are there already, by who holds no role."""
    number = parity.report_by(world, ADMIN2)
    url = f"/api/projects/{PROJECT}/reports/{number}"
    now = world.admin("GET", url).json()["report"]
    said = world.send(ADMIN2, "POST", f"{url}/comments", json={"bodyMarkdown": "hello"})
    assert said.status_code == 201, said.text
    installed = drafts_url(world)
    assert world.admin("POST", installed).json()["created"]
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    for method, path, body in (
        ("PATCH", url, {"title": now["title"]}),
        ("PATCH", f"{url}/comments/{said.json()['comment']['id']}", {"bodyMarkdown": "hello"}),
        ("POST", installed, None),
    ):
        got = world.send(ADMIN2, method, path, json=body)
        assert got.status_code in (200, 201), got.text


def test_only_a_new_file_on_a_report_asks_too_and_a_refusal_leaves_nothing(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    number = parity.report_by(world, ADMIN2)
    url = f"/api/projects/{PROJECT}/reports/{number}"
    title = world.admin("GET", url).json()["report"]["title"]
    said = world.send(ADMIN2, "POST", f"{url}/comments", json={"bodyMarkdown": "hello"})
    comment = f"{url}/comments/{said.json()['comment']['id']}"
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    for path, body, action in (
        (url, {"title": title}, "project.reports_change"),
        (comment, {"bodyMarkdown": "hello"}, "project.report_comment_edit"),
    ):
        file = parity.draft_attachment(world, ADMIN2)
        got = world.send(ADMIN2, "PATCH", path, json={**body, "attachmentIds": [file]})
        assert got.status_code == 403 and got.json()["error"]["detail"]["action"] == action, (
            got.text
        )
        row = db.query_one("SELECT report_id FROM attachments WHERE id = ?", (file,))
        assert row["report_id"] is None


def test_who_may_not_export_never_takes_the_turn(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One export runs at a time, so a refusal comes before it. At the save the right is looked at
    again: gone in the meantime, then no file stays and the turn is free."""
    has, taken, files = [False], [], []
    acquire, build = report_export.acquire, report_export.build_to_file

    def turn(*args: Any) -> str:
        taken.append(1)
        return acquire(*args)

    def built(*args: Any) -> Any:
        made = build(*args)
        files.append(made[0])
        has[0] = False
        return made

    def export() -> Any:
        return world.send(ADMIN2, "POST", f"/api/projects/{PROJECT}/reports/export")

    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ("admin",) if has[0] else ())
    monkeypatch.setattr(report_export, "acquire", turn)
    said = export()
    assert (said.status_code, taken) == (403, [])
    monkeypatch.setattr(report_export, "build_to_file", built)
    has[0] = True
    late = export()
    assert late.status_code == 403 and late.json() == said.json()
    assert len(files) == 1 and not files[0].exists()
    monkeypatch.setattr(report_export, "build_to_file", build)
    has[0] = True
    assert export().status_code == 200 and taken == [1, 1]
