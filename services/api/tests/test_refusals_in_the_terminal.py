"""CL-246: what the owner's terminal says when the server refuses a request with `conflict`: the
server's own sentence, one case per refusal. None shows a key, a folder or a name nobody gave."""

import os
import re
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import owner_requests as engine
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from shared_app import shared_app
from test_cli_logins import make_login, new_key

HERE, FOLDER = "crewhub-loops", "/home/tester/one/work"
KEY = new_key()
LANE: dict[str, Any] = {
    "name": "shop-lead", "session": "default", "pane": "w1:p1", "kind": "codex",
    "model": "gpt", "cwd": "/home/tester/Work/p",
}  # fmt: skip
CLAUDE = {**LANE, "kind": "claude", "model": "opus"}
START = (
    "INSERT INTO project_starts (project_id, owner, repo, state, word, branch_done, head,"
    " created_by, created_at) SELECT id, 'acme', 'site', {}, '{}', '{}' FROM projects WHERE slug='{}'"
)
CLONED = START.format("'cloned', 'cloned', 'main', '0123456789ab'", OWNER_ID, "{now}", HERE)
WAITS = START.format("'pending', NULL, NULL, NULL", OWNER_ID, "{now}", HERE)
ASKED = (
    "INSERT INTO host_tasks (id, host_id, plugin, task, task_values, asked_by, state, requested_at)"
    " SELECT 'ht_1', 'ho_1', 'crewhub-core', 'git.clone', json_object('project', id),"
    f" '{OWNER_ID}', 'open', '{{now}}' FROM projects WHERE slug = '{HERE}'"
)
A_LANE = (
    "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd,"
    " desired_model, desired_program_dir, lifecycle, sort) VALUES ('ln_x', 'shop-lead', 'default',"
    " 'shop-lead', 'codex', 'w1:p1', 'w1', '/home/tester/Work/p', 'gpt', {}, 'fixed', 1)"
)
SEEN = (
    "INSERT INTO lane_observations (host, session, name, pane, status, state_class, episode_seq,"
    " seq, observed_at, received_at, status_since, appeared_at, jobs_state) VALUES ('h', 'default', 'shop-lead', 'w1:p1',"
    " 'idle', 'quiet', 1, 1, '{now}', '{now}', '{now}', '{now}', 'unknown')"
)
CASES: dict[str, tuple[list[str], str, dict[str, Any], str]] = {
    "another session": (
        [], "lane.set", {**LANE, "session": "other"},
        "this agent belongs to another herdr session: give that one with --session",
    ),
    "switched off": (
        ["UPDATE agents SET disabled = 1 WHERE principal_id = 'shop-lead'"],
        "lead.key", {"name": "shop-lead", "keyDigest": KEY},
        "The agent is switched off. Switch it on first",
    ),
    "a key before": (
        [f"INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at) VALUES ('fp', 'shop-lead', '{KEY}', '{{now}}')"],
        "lead.key", {"name": "shop-lead", "keyDigest": KEY},
        "This agent has or had a key",
    ),
    "no account": (
        [], "lane.set", CLAUDE,
        "a claude lane needs an account: send accountId (1 is the standard account) or accountDir",
    ),
    "an account for codex": (
        [], "lane.set", {**LANE, "accountId": 1}, "only a claude lane has an account",
    ),
    "no such number": (
        [], "lane.set", {**CLAUDE, "accountId": 99}, "there is no claude account with that number",
    ),
    "no such account": (
        [], "lane.set", {**CLAUDE, "accountDir": FOLDER}, "no such claude account",
    ),
    "two accounts": (
        [f"INSERT INTO claude_accounts (id, label, config_dir) VALUES (7, 'a', '{FOLDER}'), (8, 'b', '/home/tester/two/work')"],
        "lane.set", {**CLAUDE, "accountDir": "work"},
        "more than one claude account ends like that: give the whole folder",
    ),
    "another program": (
        [A_LANE.format("'/home/tester/.codex-two'")], "lane.set", {**CLAUDE, "accountId": 1},
        "this lane has a program folder, which belongs to its kind (a codex home or an opencode"
        " settings folder): clear it first (PUT /api/agents/{name}/lane/program-dir with programDir"
        " null, the owner or an operator); nothing was written",
    ),
    "leads it already": (
        [f"UPDATE projects SET lead_id = 'shop-lead', revision = 5 WHERE slug = '{HERE}'"],
        "project.lead", {"slug": HERE, "revision": 5, "leadId": "shop-lead"},
        "That agent already leads the project",
    ),
    "cloned": ([CLONED], "project.checkout", {"slug": HERE}, "The repo is already cloned"),
    "cloning": (
        [WAITS, f"UPDATE projects SET root_folder = '/home/tester/Work/p' WHERE slug = '{HERE}'", "INSERT INTO hosts (id, label, is_local, created_at) VALUES ('ho_1', 'mac', 0, 1)", ASKED],
        "project.checkout", {"slug": HERE}, "The web is already cloning this project",
    ),
    "a member": (
        [f"INSERT INTO agent_projects (agent_id, project_id, added_by, added_at) SELECT 'shop-lead', id, '{OWNER_ID}', '{{now}}' FROM projects WHERE slug = '{HERE}'"],
        "agent.remove", {"name": "shop-lead"},
        f"this agent is a member of {HERE}: remove it from the project first",
    ),
    "running": (
        [A_LANE.format("NULL"), SEEN], "agent.remove", {"name": "shop-lead"},
        "this agent's lane is running in herdr just now: stop it first",
    ),
    "with history": (
        [f"INSERT INTO tickets (id, project_id, number, key, title, status, kind, created_by, position, created_at, updated_at, status_changed_at) SELECT 'tk_x', id, 9001, 'CL-9001', 'x', 'done', 'task', 'shop-lead', 1, '{{now}}', '{{now}}', '{{now}}' FROM projects WHERE slug = '{HERE}'"],
        "agent.remove", {"name": "shop-lead"},
        "this agent has history (tickets, messages, actions or rights point at it): switch it off"
        " instead; nothing was removed",
    ),
}  # fmt: skip


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    yield from shared_app(real_door, monkeypatch)


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    from test_start_proof import load_crewhub

    return load_crewhub()


@pytest.mark.parametrize("case", CASES)
def test_the_terminal_says_why_the_server_refused(app: FastAPI, cli: Any, case: str) -> None:
    rows, operation, payload, says = CASES[case]
    db = app.state.chl.db
    _, _, who = make_login(db)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = 'db'",
            (now_iso(),),
        )
        create_agent_rows(
            Tx(conn),
            actor_id=OWNER_ID,
            name="shop-lead",
            display_name="shop-lead",
            herdr_session="default",
        )
        for row in rows:
            conn.execute(row.replace("{now}", now_iso()))
    with pytest.raises(ApiError) as refused:
        engine.submit(db, None, who, operation, payload, OWNER_ID)
    answer = refused.value
    assert (answer.code, answer.status) == ("conflict", 409)
    said = cli.owner_error(cli.CliError(f"{answer.code}: {answer.message}", 1, None, answer.status))
    assert (str(said), said.code) == (says, cli.EXIT_ERROR)
    assert not re.search(r"/home/|chl_|[0-9a-f]{32}", str(said))


@pytest.mark.parametrize(
    ("refusal", "status", "ends"),
    [
        ("conflict: The repo is already cloned", 409, "(The repo is already cloned)"),
        (
            "not_found: Project not found",
            404,
            "(not_found: Project not found): the project still says the repo is not cloned",
        ),
    ],
)
def test_a_clone_report_that_is_refused_never_contradicts_itself(
    cli: Any, monkeypatch: pytest.MonkeyPatch, refusal: str, status: int, ends: str
) -> None:
    def request(*_: Any) -> None:
        raise cli.CliError(refusal, 1, None, status)

    told: list[str] = []
    monkeypatch.setattr(cli, "err_line", told.append)
    monkeypatch.setattr(cli, "clone_lock", lambda _: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setattr(cli, "clone_values", lambda _: ("acme", "site", None))
    monkeypatch.setattr(cli, "clone_checkout", lambda *_: ("failed", None, None))
    plan = {"slug": "alpha", "api": SimpleNamespace(request=request), "start": {}, "folder": "/x"}
    assert cli.lead_checkout_run(plan) == "failed"
    assert told[-1] == f"crewhub: the server did not take the report {ends}"
