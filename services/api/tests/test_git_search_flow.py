"""CL-521: "Search older" end to end, in memory: the Git plugin's own code (loaded from the repo) over a migrated in-memory database, with the core's real host-task rows. No app start, no HTTP, no disk
database. A member's click makes ONE `git.gh.search` task row (a second click while it is open asks nothing), the core checks the machine's answer again (a link of another kind is refused whole), and the
card read settles it into a row of `p_git_search` and lists what the search found. Guards the road a test of the pieces cannot: the task row, the answer, the card and the kept row.
CL-768 slice 4: the plugin asks THIS computer (the install's working host), never the container road's folders-only key, and no project names a computer."""

import importlib.util
import json
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import host_tasks
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.plugins import migrations as plugin_migrations
from crewhub_loops.plugins.click import run_timer
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import read_manifest
from crewhub_loops.timeutil import now_iso
from sdk2_context import clicked, opened_sdk2_context, our_git
from world_db import migrated

FOLDER = Path(__file__).resolve().parents[3] / "plugins" / "git"
MEMBER = Principal(
    id="member-a", kind="user", display_name="Member A", via="session", role="member"
)
OUTSIDER = Principal(id="bot", kind="agent", display_name="b", via="key", agent_role="lead")


Endpoint = Any


def _world(
    local_label: str,
) -> tuple[Database, Sdk2Context, dict[tuple[str, str], Endpoint], str, str]:
    """A migrated in-memory database with the project `demo` (a repo, the plugin on, switched on by a member), ONE enrolled local host
    labelled `local_label`, and the Git plugin's own code registered on a bare router: (db, ctx, routes, the host's id, a ticket key)."""
    db = Database(":memory:")
    migrated(db)
    plugin_migrations.apply(db, "git", FOLDER)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES"
            " ('lead', 'agent', 'L', ?), ('member-a', 'user', 'Member A', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('member-a', 'member', ?)",
            (now,),
        )
    create_project(db, slug="demo", key="DM", name="Demo", lead_id="lead")
    host, _, _ = HostKeys(db).enroll(local_label, host_key_digest("chh_" + "T" * 43), local=True)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_repos (id, project_id, owner, name, default_branch, position, created_at, updated_at)"
            " SELECT 'rp_1', id, 'acme', 'tiny', 'main', 1, ?, ? FROM projects WHERE slug = 'demo'",
            (now, now),
        )
        conn.execute(
            "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at, updated_by)"
            " SELECT id, 'git', 1, 1, ?, 'member-a' FROM projects WHERE slug = 'demo'",
            (now,),
        )
    key = str(create_ticket(db, None, actor_id="lead", project="demo", title="t")["key"])

    # the plugin's own code, registered on a bare router
    spec = importlib.util.spec_from_file_location("git_plugin_under_test", FOLDER / "plugin.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ctx = opened_sdk2_context(read_manifest(FOLDER), db, Bus())  # the class git now runs on
    module.register(ctx)
    project = db.query_one("SELECT id FROM projects WHERE slug = 'demo'")["id"]  # type: ignore[index]
    routes = {
        (m, r.path): in_a_click(r.endpoint, project) for r in ctx.router.routes for m in r.methods
    }  # type: ignore[attr-defined]
    return db, ctx, routes, host, key


def in_a_click(endpoint: Any, project: str) -> Any:
    """The route without its guard: the click that the guard keeps is made here."""

    def call(*args: Any) -> Any:
        with clicked("git", next(a.id for a in args if isinstance(a, Principal)), project):
            return endpoint(*args)

    return call


SEARCH = ("POST", "/projects/{slug}/tickets/{ref}/git/search")


def test_a_search_is_asked_once_answered_checked_and_kept() -> None:
    db, _ctx, routes, host, key = _world("mac")
    card = routes[("GET", "/projects/{slug}/tickets/{ref}/git")]
    search = routes[SEARCH]
    base = "https://github.com/acme/tiny"

    def answer(result: dict[str, Any]) -> None:
        task = db.query_one("SELECT id FROM host_tasks")
        assert task is not None
        host_tasks.answer(db, None, host, task["id"], "ok", 1, result)

    # reading the card asks nothing; a member's click asks ONE task, a second click while it is open asks nothing
    assert card("demo", key, MEMBER)["search"]["state"] == "idle"
    assert search("demo", key, MEMBER)["search"]["state"] == "open"
    assert search("demo", key, MEMBER)["search"]["state"] == "open"
    assert [r["task"] for r in db.query("SELECT task FROM host_tasks")] == ["git.gh.search"]
    assert len(host_tasks.claim_for_host(db, host)) == 1  # this computer's own watch pass takes it

    # a link of another kind than the row's: the core refuses the whole answer, nothing is kept
    wrong = {
        "commits": [],
        "pullRequests": [{"id": 3, "title": f"{key} older", "url": f"{base}/issues/3"}],
    }
    with pytest.raises(ApiError) as refused:
        answer(wrong)
    assert refused.value.status == 422
    assert (
        db.query_one("SELECT count(*) AS n FROM p_git_search WHERE kept_result IS NOT NULL")["n"]
        == 0
    )  # type: ignore[index]

    # the right answer: settled by the card read into a kept row; the key is matched again (DM-1 is not DM-10)
    answer({
        "commits": [
            {"sha": "a" * 40, "message": f"{key}: old work", "url": f"{base}/commit/{'a' * 40}"},
            {"sha": "b" * 40, "message": f"{key}0 other", "url": f"{base}/commit/{'b' * 40}"},
        ],
        "pullRequests": [{"id": 3, "title": f"{key} older", "state": "closed", "url": f"{base}/pull/3"}],
    })  # fmt: skip
    found = card("demo", key, MEMBER)
    assert found["search"]["state"] == "done"
    assert [c["sha"][0] for c in found["foundCommits"]] == ["a"]
    assert [(p["id"], p["state"]) for p in found["foundPullRequests"]] == [(3, "closed")]
    row = db.query_one("SELECT last_word, task_id, kept_result FROM p_git_search")
    assert row is not None and row["last_word"] == "ok" and row["task_id"] is None
    assert len(json.loads(row["kept_result"])["commits"]) == 2

    # the minute: this ticket was searched a moment ago (the check and the reservation are one transaction)
    with pytest.raises(ApiError) as again:
        search("demo", key, MEMBER)
    assert again.value.status == 429

    # an agent that is not a member of the project gets the answer for a missing project
    with pytest.raises(ApiError) as outsider:
        card("demo", key, OUTSIDER)
    assert outsider.value.status == 404


def test_git_never_takes_the_folders_only_key_as_this_computer_and_asks_the_hand_enrolled_one() -> (
    None
):
    """The coordinator's row (CL-768 slice 4): on the container road before the flip, the ONLY local host is the folders-only
    `deploy-folders` key. The Git plugin's cycle and "Search older" ask nothing there (`no_machine`, 409) and no task row names that
    host. Once the hand-enrolled computer is the local host, the same flow asks IT, and the allowance is kept under its id alone."""
    db, ctx, routes, folders, key = _world(FOLDERS_ONLY_LABEL)
    our_git(ctx)
    (_, fn), *_ = ctx.timers
    tick = partial(run_timer, "git", fn)  # as the loader runs it
    overview = routes[("GET", "/projects/{slug}/overview")]
    assert ctx.this_machine() is None
    tick()
    assert overview("demo", MEMBER)["problem"] == "no_machine"
    with pytest.raises(ApiError) as refused:
        routes[SEARCH]("demo", key, MEMBER)
    assert refused.value.status == 409
    assert db.query("SELECT host_id FROM host_tasks") == [], (
        "nothing was asked of the folders-only key"
    )
    assert db.query("SELECT host_id FROM p_git_rate") == []

    with (
        db.write() as conn
    ):  # the flip: deploy-folders is no longer local, the hand-enrolled computer is
        conn.execute("UPDATE hosts SET is_local = 0 WHERE id = ?", (folders,))
    mac, _, _ = HostKeys(db).enroll("mac", host_key_digest("chh_" + "M" * 43), local=True)
    tick()
    assert overview("demo", MEMBER)["problem"] is None
    assert routes[SEARCH]("demo", key, MEMBER)["search"]["state"] == "open"
    asked = db.query("SELECT host_id, task FROM host_tasks ORDER BY task")
    assert [(r["host_id"], r["task"]) for r in asked] == [
        (mac, "git.gh.rate"),
        (mac, "git.gh.search"),
    ]
    assert [r["host_id"] for r in db.query("SELECT host_id FROM p_git_rate")] == [mac], (
        "one allowance row in use, this computer's"
    )

    # the rate answer comes (this computer's own watch pass takes the tasks and answers the rate one):
    # the next tick settles it and, the allowance being open, asks the three project tasks
    claimed = host_tasks.claim_for_host(db, mac)
    rate_task = next(t for t in claimed if t["task"] == "git.gh.rate")
    window = {"remaining": 5000, "reset": "2099-01-01T00:00:00Z"}
    host_tasks.answer(db, None, mac, rate_task["id"], "ok", 1, {"core": window, "graphql": window})
    tick()
    asked = db.query(
        "SELECT host_id, task FROM host_tasks WHERE task <> 'git.gh.search' ORDER BY task"
    )
    assert [(r["host_id"], r["task"]) for r in asked] == [
        (mac, "git.gh.commits"),
        (mac, "git.gh.issues"),
        (mac, "git.gh.prs"),
        (mac, "git.gh.rate"),
    ]
    kept = db.query("SELECT kind, task_id, page FROM p_git_last ORDER BY kind")
    assert [(r["kind"], r["page"], r["task_id"] is not None) for r in kept] == [
        ("commits", 1, True),
        ("issues", 1, True),
        ("prs", 1, True),
    ], "each of the three tasks has its own p_git_last row, waiting for its answer"
    rate = db.query_one("SELECT core_remaining, graphql_remaining, task_id FROM p_git_rate")
    assert rate is not None and rate["task_id"] is None and rate["core_remaining"] < 5000, (
        "the rate answer was settled, and the dispatch spent against it"
    )
