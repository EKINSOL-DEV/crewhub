"""CL-853: whoever may not do something hears that first. A built-in plugin is not asked for them, and whether it is paused is
not what they hear. The roads come from the code: a new one that can reach a plugin is red until it has a case. In memory.
What only leaves a note to be asked after the write (`Decider.ask_rules`) never holds or refuses one, so it is no road here."""

import ast
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import crewhub_loops
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.contracts.deploys import PressRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    deploys,
    features,
    held_roles,
    lifecycle,
    milestone_handoff,
    milestone_members,
    milestones,
    project_access,
    ready_for_deploy,
    release_actions,
    releases,
    tickets,
)
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID
from crewhub_loops.timeutil import now_iso
from lifecycle_world import failed

SRC = Path(crewhub_loops.__file__).parent
MODULES = {path.stem for path in (SRC / "domain").glob("*.py")} | {"made_up"}
Road = tuple[str, str]  # the function that opens the write, and the plugin it can reach
READY = [AWAITING_DEPLOY_ID]


# -- the roads, from the code --------------------------------------------------------------------


Functions = dict[str, list[tuple[str, ast.Call]]]  # `module.name`, with what each calls


@cache
def _of_module(module: str, text: str) -> Functions:
    tree = ast.parse(text)
    under = {  # what a name in this module stands for, also one that was imported as another
        a.asname or a.name: a.name
        if a.name in MODULES
        else f"{(n.module or '').split('.')[-1]}.{a.name}"
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom)
        for a in n.names
    } | {"self": module}

    def name(of: ast.AST) -> str:
        if isinstance(of, ast.Attribute):
            before = getattr(of.value, "id", "?")
            return f"{under.get(before, before)}.{of.attr}"
        bare = getattr(of, "id", "?")
        return under.get(bare, f"{module}.{bare}")

    return {
        f"{module}.{node.name}": [
            (name(call.func), call) for call in ast.walk(node) if isinstance(call, ast.Call)
        ]
        for top in tree.body
        for node in (top.body if isinstance(top, ast.ClassDef) else [top])
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }


def _reaching(start: set[str], functions: Functions) -> set[str]:
    """`start` and everything that calls it, directly or through another function."""
    found = set(start)
    while more := {
        name
        for name, calls in functions.items()
        if name not in found and any(called in found for called, _ in calls)
    }:
        found |= more
    return found


def _feature(call: ast.Call) -> str:
    """The plugin that a call is about, in so many words: a variable would hide a road."""
    [feature] = [
        a.value for a in call.args if isinstance(a, ast.Constant) and a.value in lifecycle.FEATURES
    ]
    return str(feature)


def roads(texts: dict[str, str]) -> set[Road]:
    own = _of_module("lifecycle", texts["lifecycle"])
    judging = {n for n, calls in own.items() if any(c.endswith(".judge") for c, _ in calls)}
    asking = _reaching({"lifecycle.require_available", *judging}, own)
    functions: Functions = {}
    read, names = {"lifecycle"}, {"lifecycle"}
    found: dict[str, set[str]] = {}
    # Only modules that name a function on a road are read, until there is no other one.
    while more := {m for m in texts.keys() - read if any(n in texts[m] for n in names)}:
        read |= more
        for module in more:
            functions |= _of_module(module, texts[module])
        start: dict[str, set[str]] = {feature: set() for feature in lifecycle.FEATURES}
        for name, calls in functions.items():
            for called, call in calls:
                if called in asking:
                    start[_feature(call)].add(name)
        found = {feature: _reaching(here, functions) for feature, here in start.items()}
        names = {name.split(".")[1] for reached in found.values() for name in reached}
    return {
        (name, feature)
        for feature, reached in found.items()
        for name in reached
        if any(called == "tx.write_tx" for called, _ in functions[name])
    }


@pytest.fixture(scope="module")
def domain() -> dict[str, str]:
    return {path.stem: path.read_text() for path in (SRC / "domain").glob("*.py")}


@pytest.fixture(scope="module")
def found(domain: dict[str, str]) -> set[Road]:
    return roads(domain)


@pytest.fixture(scope="module")
def found_with_a_new_one(domain: dict[str, str]) -> set[Road]:
    """The same, and somebody wrote three more: one asks itself, one through a function of another
    module, and one is in a class and imports that module as something else."""
    write = "from crewhub_loops.domain.tx import write_tx\n"
    itself = """
from crewhub_loops.domain import lifecycle as who

def pause_all(db, bus):
    with write_tx(db, bus) as tx:
        _look(db)

def _look(db):
    who.require_started(db, "releases")

def look_at_all(db):
    who.require_started(db, "deploy")
"""
    through = """
from crewhub_loops.domain.made_up import look_at_all as look

def tidy(db, bus):
    with write_tx(db, bus) as tx:
        look(db)
"""
    renamed = """
class Desk:
    def clear(self, db, bus):
        from crewhub_loops.domain import made_up as other
        with write_tx(db, bus) as tx:
            other.look_at_all(db)
"""
    made = {"made_up": itself, "made_up_too": through, "made_up_desk": renamed}
    return roads({**domain, **{module: write + text for module, text in made.items()}})


# -- one request for each ------------------------------------------------------------------------


class Shop:
    """A project with everything on, and what the requests are about."""

    def __init__(self, db: Database) -> None:
        self.db = db
        for feature in lifecycle.FEATURES:
            features.set_feature(db, None, "alpha", feature, True, revision=0, actor_id="ada")

    def milestone(self) -> Any:
        return milestones.create_milestone(self.db, None, "alpha", actor_id="ada", title="M")

    def ticket(self, status: str = "backlog") -> Any:
        return tickets.create_ticket(
            self.db, None, actor_id="ada", project="alpha", title="T", status=status
        )

    def release(self, asked: bool = False) -> Any:
        done = self.ticket("done")
        row = releases.create_release(
            self.db, None, "alpha", actor_id="ada", snapshot=[(done["id"], done["version"])],
            public_url="https://example.invalid",
        )  # fmt: skip
        return self.on(release_actions.request_publish, row)() if asked else row

    def on(self, act: Callable[..., Any], row: Any, **more: Any) -> Callable[[], Any]:
        """`act` on what `row` is, at the revision it has."""
        sent = {"actor_id": "ada", "revision": row["revision"], **more}
        return lambda: act(self.db, None, row["id"], **sent)

    def edit(self, row: Any, act: Any = tickets.update_ticket, **more: Any) -> Callable[[], Any]:
        sent = {"actor_id": "ada", "version": row["version"], "deploy_unavailable": True, **more}
        return lambda: act(self.db, None, row["id"], **sent)

    def make(self, **more: Any) -> Callable[[], Any]:
        sent = {"actor_id": "ada", "project": "alpha", "title": "New", **more}
        return lambda: tickets.create_ticket(self.db, None, **sent)

    def deploy(self) -> dict[str, Any]:
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO deploys (id, project_id, state, repo, branch, sha, requested_by, requested_at)"
                " VALUES ('dp', 'pr_1', 'requested', 'team/app', 'main', ?, 'ada', ?)",
                ("a" * 40, now_iso()),
            )
        return {"id": "dp", "revision": 1}


def attach(s: Shop) -> Callable[[], Any]:
    ticket = s.ticket()
    return s.on(
        milestone_members.attach_tickets, s.milestone(), tickets=[(ticket["id"], ticket["version"])]
    )


def held(s: Shop, **more: Any) -> Callable[[], Any]:
    ms = s.milestone()
    return lambda: milestone_members.create_held_ticket(
        s.db, None, ms["id"], actor_id="ada", title="Held", **more
    )


def hand_off(s: Shop) -> Callable[[], Any]:
    ms = s.milestone()
    ticket = milestone_members.create_held_ticket(s.db, None, ms["id"], actor_id="ada", title="H")
    ms = milestones.get_milestone(s.db, ms["id"])
    sent = {"tickets": [(ticket["id"], ticket["version"])], "request_id": "first-batch"}
    return s.on(milestone_handoff.hand_off, ms, **sent)


def new_release(s: Shop) -> Callable[[], Any]:
    done = s.ticket("done")
    return lambda: releases.create_release(
        s.db, None, "alpha", actor_id="ada", snapshot=[(done["id"], done["version"])],
        public_url="https://example.invalid",
    )  # fmt: skip


def press(s: Shop) -> Callable[[], Any]:
    state: Any = SimpleNamespace(db=s.db, bus=None, services=failed("deploy"))
    return lambda: deploys.request_deploy(
        state, "alpha", PressRequest(), actor_id="ada", owner_user_id="ada"
    )


def edited(s: Shop, **more: Any) -> Callable[[], Any]:
    return s.on(release_actions.patch_release, s.release(), is_admin=True, **more)


def other_members(s: Shop) -> Callable[[], Any]:
    return edited(s, ticket_ids=[s.ticket("done")["id"]])


def tagged(s: Shop) -> Callable[[], Any]:
    release, tag = s.release(), "https://github.com/team/app/releases/tag/v1.0.0"
    with s.db.write() as conn:
        conn.execute(
            "UPDATE releases SET version = '1.0.0', repo_owner_name = 'team/app', repo_release_scheme = 'semver'"
        )
    return s.on(release_actions.record_tag, release, is_admin=True, url=tag, sha="a" * 40)


def noted(s: Shop) -> Callable[[], Any]:
    with s.db.write() as conn:
        conn.execute("UPDATE projects SET app_note = 'own'")
    more = {"is_admin": True, "url": None, "skipped": "Not needed"}
    return s.on(release_actions.record_app_note, s.release(), **more)


CASES: list[tuple[Road, Callable[[Shop], Callable[[], Any]]]] = [
    (("milestones.create_milestone", "milestones"), lambda s: s.milestone),
    (("milestones.patch_milestone", "milestones"), lambda s: s.on(milestones.patch_milestone, s.milestone(), changes={"title": "New"})),
    (("milestones.patch_milestone", "milestones"), lambda s: s.on(milestones.patch_milestone, s.milestone(), changes={"state": "cancelled"})),
    (("milestone_members.attach_tickets", "milestones"), attach),
    (("milestone_members.create_held_ticket", "milestones"), held),
    (("milestone_members.create_held_ticket", "deploy"), lambda s: held(s, label_ids=READY, deploy_unavailable=True)),
    (("milestone_handoff.hand_off", "milestones"), hand_off),
    (("tickets.create_ticket", "milestones"), lambda s: s.make(milestone_id=s.milestone()["id"], held=True)),
    (("tickets.create_ticket", "deploy"), lambda s: s.make(label_ids=READY, deploy_unavailable=True)),
    (("tickets.update_ticket", "milestones"), lambda s: s.edit(s.ticket(), changes={"milestone_id": s.milestone()["id"]})),
    (("tickets.update_ticket", "deploy"), lambda s: s.edit(s.ticket(), changes={"labels": READY})),
    (("ready_for_deploy.set_ready", "deploy"), lambda s: s.edit(s.ticket("in_progress"), ready_for_deploy.set_ready, ready=True)),
    (("releases.create_release", "releases"), new_release),
    (("release_actions.patch_release", "releases"), lambda s: edited(s, title="Another name")),
    (("release_actions.patch_release", "releases"), other_members),
    (("release_actions.request_publish", "releases"), lambda s: s.on(release_actions.request_publish, s.release())),
    (("release_actions.withdraw_publish_request", "releases"), lambda s: s.on(release_actions.withdraw_publish_request, s.release(asked=True))),
    (("release_actions.publish_release", "releases"), lambda s: s.on(release_actions.publish_release, s.release(), is_admin=True, force=True)),
    (("release_actions.record_tag", "releases"), tagged),
    (("release_actions.record_app_note", "releases"), noted),
    (("deploys.request_deploy", "deploy"), press),
    (("deploys.cancel_deploy", "deploy"), lambda s: s.on(deploys.cancel_deploy, s.deploy(), owner_user_id="ada")),
]  # fmt: skip
# What an operator's program does with a deploy: no role of a project gives it, so none is asked.
BY_PROGRAM = {
    "deploys.claim_deploy": ("POST", "/api/deploys/{ident}/claim"),
    "deploys.report_deploy": ("POST", "/api/deploys/{ident}/report"),
}


def test_every_road_that_can_reach_a_plugin_has_a_case(found: set[Road]) -> None:
    assert {road for road, _ in CASES} == {r for r in found if r[0] not in BY_PROGRAM}
    assert not set(BY_PROGRAM.values()) & set(catalogue.ROADS)
    for path in SRC.rglob("*.py"):  # so nothing outside `domain` asks beside these
        if path.parent.name != "domain":
            assert not re.search(r"lifecycle\.(decide|require_)", path.read_text()), path
    asking = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "in_time.ask(" in path.read_text()
    }
    # the last two are asked for a rule or the clock when a write is done, for nobody who waits
    assert asking == {
        "domain/lifecycle.py",
        "domain/scheduled_tasks.py",
        "plugins/automation_host.py",
    }


def test_a_new_road_is_seen(found: set[Road], found_with_a_new_one: set[Road]) -> None:
    new = {("made_up.pause_all", "releases"), ("made_up_too.tidy", "deploy")}
    new.add(("made_up_desk.clear", "deploy"))
    assert found_with_a_new_one - found == new


@pytest.mark.parametrize(
    ("road", "prepare"), CASES, ids=[f"{r[0]} {r[1]} {n}" for n, (r, _) in enumerate(CASES)]
)
def test_who_may_not_hears_that_and_the_plugin_is_not_asked(
    project_db: Database,
    monkeypatch: pytest.MonkeyPatch,
    road: Road,
    prepare: Callable[[Shop], Callable[[], Any]],
) -> None:
    db, asked, roles = project_db, [], [()]
    send, paused = prepare(Shop(db)), lifecycle.require_available
    monkeypatch.setattr(deploys, "_precheck", lambda *_: ({"id": "pr_1"}, None))
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: roles[0])

    def looked(feature: Any, blocked: Any) -> None:
        asked.append(feature)
        paused(feature, blocked)

    def ask(*_: Any) -> Any:
        asked.append(road[1])
        raise RuntimeError

    def heard(ask: Any) -> ApiError | None:
        judges = {f: lifecycle.Decider(f, ask, decides=True) for f in lifecycle.FEATURES}
        lifecycle.use(db, judges)  # type: ignore[arg-type]
        try:
            send()
        except ApiError as refused:
            return refused
        return None

    monkeypatch.setattr(lifecycle, "require_available", looked)
    for package in (ask, None):  # it would be asked, and it is paused
        refused = heard(package)
        assert refused is not None and (refused.detail or {}).get("reason") == "no_role", refused
    assert asked == []
    roles[0] = ("admin",)
    heard(ask)
    assert road[1] in asked  # the same request does reach the plugin


def test_what_changes_nothing_in_a_milestone_asks_nobody(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop, asked = Shop(project_db), []
    ms = shop.milestone()
    made = {"actor_id": "ada", "title": "In it"}
    inside = milestone_members.create_held_ticket(project_db, None, ms["id"], **made)
    row = milestones.get_milestone(project_db, ms["id"])
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    pairs = [(inside["id"], inside["version"])]
    for ask in (lambda *a: asked.append(a), None):  # it can be asked, and it is paused
        judge = lifecycle.Decider("milestones", ask, decides=True)  # type: ignore[arg-type]
        lifecycle.use(project_db, {"milestones": judge})
        same = shop.on(milestones.patch_milestone, row, changes={"title": row["title"]})
        assert same() == row
        assert shop.on(milestone_members.attach_tickets, row, tickets=pairs)() == ([], [])
    assert asked == []
