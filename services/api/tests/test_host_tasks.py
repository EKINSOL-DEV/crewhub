"""CL-259 step 5 (A), in memory, the REAL app and a fake host client with host keys made in the test: a plugin asks the machine for a fixed task, the machine reads it and answers
with its host key. A host reads and answers only ITS tasks; only a task the plugin declares AND the core's closed list knows; an oversized, extra-key or foreign-url answer is refused
and the task stays claimed; a second ask returns the open one; 2 minutes and it is `expired`; the report fact twg; and neither the result nor the body is echoed or audited."""

import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.fit import LeftOut
from crewhub_loops.plugins.loader import PluginRegistry, discover_plugins, read_manifest
from crewhub_loops.timeutil import now_iso
from other_host import record_other_host
from owner_id import OWNER_ID
from sdk2_context import clicked, on_everywhere, opened_sdk2_context
from shared_app import served, shared_app

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
ROOT = Path(__file__).resolve().parents[3]
KEY_A = "chh_" + "A" * 43
KEY_B = "chh_" + "B" * 43
TASK = "twg.bitbucket.prs"
PR = {"id": 44, "title": "Fix it", "author": "Member A", "source": "fix", "target": "main", "state": "OPEN",
      "created": "2026-10-07T10:00:00Z", "updated": "2026-10-07T11:00:00Z", "url": "https://bitbucket.org/ws/repo/pull-requests/44"}  # fmt: skip
SECRET_MARK = "Zq9-marker-never-echoed"


def make_plugin(directory: Path, plugin_id: str, manifest: dict[str, object]) -> None:
    folder = directory / plugin_id
    folder.mkdir(parents=True)
    body = {
        "id": plugin_id,
        "version": "0.1.0",
        "title": plugin_id,
        "sdk": 2,
        "requires": {"hooks": ">=2.0.0 <3.0.0"},
        **manifest,
    }
    if manifest.get("hostTasks"):
        body["commands"] = ["host_task.ask"]
    (folder / "plugin.json").write_text(json.dumps(body))
    (folder / "plugin.py").write_text("def register(ctx):\n    pass\n")


class World:
    def __init__(self, client: TestClient, origin: str) -> None:
        self.client, self.origin = client, origin
        self.db = client.app.state.chl.db  # type: ignore[attr-defined]
        registry: PluginRegistry = client.app.state.chl.services["plugins"]  # type: ignore[attr-defined]
        self.bb = registry.get("bbplug").context  # declares the task
        self.other = registry.get("quiet").context  # declares none
        self.host_a, _, _ = HostKeys(self.db).enroll("mac-a", host_key_digest(KEY_A), local=True)
        self.host_b, _ = record_other_host(self.db, "mac-b", host_key_digest(KEY_B))

    def ask(self, host: str | None = None, repo: str = "repo") -> dict[str, Any]:
        return self.bb.host_task(
            TASK, {"workspace": "ws", "repo": repo}, host or self.host_a, asked_by=ADMIN
        )  # type: ignore[union-attr]

    def host(self, method: str, path: str, key: str = KEY_A, **kw: Any) -> Any:
        return self.client.request(
            method, path, headers={"authorization": f"Bearer {key}", "origin": self.origin}, **kw
        )

    def answer(
        self, task_id: str, body: Any, host_id: str | None = None, key: str = KEY_A, **kw: Any
    ) -> Any:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.host(
            "POST",
            f"/api/hosts/{host_id or self.host_a}/tasks/{task_id}/answer",
            key,
            content=raw,
            **kw,
        )

    def read(self, host_id: str | None = None, key: str = KEY_A) -> list[dict[str, Any]]:
        got = self.host("GET", f"/api/hosts/{host_id or self.host_a}/tasks", key)
        assert got.status_code == 200, got.text
        return got.json()["tasks"]

    def state(self, task_id: str) -> str:
        return self.db.query_one("SELECT state FROM host_tasks WHERE id = ?", (task_id,))["state"]


def door_settings(tmp_path: Path) -> dict[str, Any]:
    plugins = tmp_path / "plugins"
    make_plugin(plugins, "bbplug", {"hostTasks": [TASK]})
    make_plugin(plugins, "quiet", {})
    return {"plugins_dir": plugins}


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """One app for the module (tests/shared_app.py): before every test its database is put back."""
    yield from shared_app(real_door, monkeypatch)


@pytest.fixture
def world(app: FastAPI) -> Iterator[World]:
    with served(app) as client:
        made = World(client, app.state.chl.settings.public_url)
        on_everywhere(made.bb)
        with clicked("bbplug", ADMIN.id):
            yield made


def test_the_task_of_a_plugin_that_is_left_out_is_not_handed_out(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked before an update that the plugin does not fit (CL-941)."""
    done = world.ask(repo="done")
    world.read()
    assert world.answer(done["id"], {"word": "failed", "version": 1}).status_code == 204
    waiting = world.ask(repo="waiting")
    with world.db.write() as conn:  # crewhub's own task
        conn.execute(
            "INSERT INTO host_tasks (id, host_id, plugin, task, task_values, asked_by, state, requested_at)"
            " VALUES ('ht_core', ?, 'crewhub-core', 'git.gh.rate', '{}', ?, 'open', ?)",
            (world.host_a, OWNER_ID, now_iso()),
        )
    registry = world.client.app.state.chl.services["plugins"]  # type: ignore[attr-defined]
    out = tuple(LeftOut(i, i, "1", "hook_version", "x") for i in ("bbplug", "crewhub-core"))
    monkeypatch.setattr(registry, "left_out", out)
    assert [t["id"] for t in world.read()] == ["ht_core"]
    assert (world.state(waiting["id"]), world.state(done["id"])) == ("open", "answered")


def test_a_task_is_asked_read_once_and_answered_and_the_audit_holds_no_result(world: World) -> None:
    task = world.ask()
    assert task["state"] == "open" and task["values"] == {"workspace": "ws", "repo": "repo"}
    assert world.read() == [
        {"id": task["id"], "task": TASK, "values": {"workspace": "ws", "repo": "repo"}}
    ]
    assert world.read() == []  # handed out once
    assert (
        world.answer(
            task["id"], {"word": "ok", "version": 1, "result": {"pullRequests": [PR]}}
        ).status_code
        == 204
    )
    done = world.bb.host_task_result(task["id"])  # type: ignore[union-attr]
    assert (
        done["state"] == "answered"
        and done["answer"] == "ok"
        and done["result"]["pullRequests"][0]["id"] == 44
    )
    assert (
        world.other.host_task_result(task["id"]) is None
    )  # another plugin's task is an unknown one  # type: ignore[union-attr]
    rows = world.db.query(
        "SELECT action, actor_id, transition, evidence FROM audit_entries WHERE action LIKE 'host_tasks.%'"
    )
    assert [r["action"] for r in rows] == ["host_tasks.ask", "host_tasks.answer"]
    assert {r["actor_id"] for r in rows} == {OWNER_ID} and all(
        r["transition"] == f"host {world.host_a}" for r in rows
    )
    assert json.loads(rows[1]["evidence"]) == {"plugin": "bbplug", "task": TASK, "word": "ok"}
    assert "Fix it" not in json.dumps([dict(r) for r in rows])


def test_a_host_reads_and_answers_only_its_own_tasks(world: World) -> None:
    task = world.ask()
    own = world.host(
        "GET", f"/api/hosts/{world.host_b}/tasks", KEY_B
    )  # CL-768 3b: B is another computer
    assert (own.status_code, own.json()["error"]["code"]) == (403, "host_not_local")
    other_host = world.host("GET", f"/api/hosts/{world.host_a}/tasks", KEY_B)
    assert other_host.status_code == 403  # the guard: a host key opens its own host id only
    body = {"word": "failed", "version": 1}
    real = world.answer(task["id"], body, world.host_b, KEY_B)  # B answers A's task on B's own path
    assert (real.status_code, real.json()["error"]["code"]) == (403, "host_not_local")
    unknown = world.answer("ht_" + "0" * 12, body)  # this computer, an unknown task
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "not_found")
    assert world.state(task["id"]) == "open"  # untouched
    assert (
        world.answer(task["id"], body).status_code == 404
    )  # its own host, but not read (claimed) yet


def test_a_folders_only_host_key_reads_and_answers_nothing_of_it(world: World) -> None:
    key = "chh_" + "F" * 43
    folders, _ = record_other_host(world.db, "deploy-folders", host_key_digest(key))
    with pytest.raises(ApiError):
        world.ask(folders)  # no task is assigned to it
    assert world.host("GET", f"/api/hosts/{folders}/tasks", key).status_code == 403
    assert (
        world.answer("ht_" + "0" * 12, {"word": "failed", "version": 1}, folders, key).status_code
        == 403
    )


def test_the_real_bitbucket_sdk2_context_asks_only_what_it_declared_for_a_person_on_this_computer(
    project_db: Any,
) -> None:
    """CL-858 (S5): the SDK 2 context of the real bitbucket manifest (`host_task.ask`, one task). It
    asks its own task, on the enrolled local computer, for a person. Every other task is refused
    (another plugin's, one the core does not know, a core-only one), also after the plugin widens
    the manifest it can see; an agent is refused; an unknown host and a registered computer that is
    not this one are `not_found`; another plugin's result is not readable."""
    db = project_db
    local, _, _ = HostKeys(db).enroll("mac-a", host_key_digest(KEY_A), local=True)
    elsewhere, _ = record_other_host(db, "mac-b", host_key_digest(KEY_B))
    bb = opened_sdk2_context(read_manifest(ROOT / "plugins" / "bitbucket"), db, Bus())
    other = opened_sdk2_context(
        PluginManifest.model_validate(
            {
                "id": "other",
                "version": "0.1.0",
                "title": "Other",
                "sdk": 2,
                "requires": {"hooks": ">=2.1.0 <3.0.0"},
                "commands": ["host_task.ask"],
                "hostTasks": ["git.gh.commits"],
            }
        ),
        db,
        Bus(),
    )
    values = {"workspace": "ws", "repo": "repo"}
    ada = Principal(id="ada", kind="user", display_name="ada", via="session", role="admin")
    leader = Principal(
        id="leader", kind="agent", display_name="leader", via="key", agent_role="lead"
    )
    with clicked("bitbucket", "ada"):
        asked = bb.host_task(TASK, values, asked_by=ada)  # this computer, a person: asked
    assert asked["values"] == values and bb.host_task_result(asked["id"]) is not None
    assert (
        db.query_one("SELECT host_id FROM host_tasks WHERE id = ?", (asked["id"],))["host_id"]
        == local
    )  # type: ignore[index]
    assert other.host_task_result(asked["id"]) is None  # another plugin's result is not its own
    bb.manifest.host_tasks.append(
        "git.gh.commits"
    )  # what the plugin sees is a copy: nothing widens
    for task in ("git.gh.commits", "twg.jira.issues", "git.clone"):
        with pytest.raises(PluginError, match="not a host task it declares"):
            bb.host_task(task, {}, asked_by=ada)
    with pytest.raises(PluginError, match="not a host task it declares"):
        other.host_task(TASK, values, asked_by=ada)  # the other plugin did not declare it
    with pytest.raises(ApiError) as agent:
        bb.host_task(TASK, values, asked_by=leader)
    assert agent.value.status == 403
    for host in ("hs_" + "0" * 12, elsewhere):  # no such host; a registered one that is not local
        with pytest.raises(ApiError) as wrong, clicked("bitbucket", "ada"):
            bb.host_task(TASK, values, host, asked_by=ada)
        assert wrong.value.code == "not_found", host


def test_only_a_declared_task_of_the_closed_list_a_person_and_checked_values(
    world: World, tmp_path: Path
) -> None:
    with pytest.raises(PluginError):
        world.other.host_task(TASK, {"workspace": "ws", "repo": "r"}, world.host_a, asked_by=ADMIN)  # type: ignore[union-attr]  # not declared
    with pytest.raises(PluginError):
        world.bb.host_task("twg.jira.issues", {}, world.host_a, asked_by=ADMIN)  # type: ignore[union-attr]  # not on the core's list
    for values in (
        {"workspace": "-x", "repo": "r"},
        {"workspace": "ws", "repo": "r", "cmd": "rm"},
        {"workspace": "ws"},
        {"workspace": "a b", "repo": "r"},
    ):
        with pytest.raises(ApiError):
            world.bb.host_task(TASK, values, world.host_a, asked_by=ADMIN)  # type: ignore[union-attr]
    with pytest.raises(ApiError) as refused:
        world.bb.host_task(TASK, {"workspace": "ws", "repo": "r"}, world.host_a, asked_by=LEAD)  # type: ignore[union-attr]
    assert refused.value.status == 403
    with pytest.raises(ApiError):
        world.bb.host_task(TASK, {"workspace": "ws", "repo": "r"}, "hs_" + "0" * 12, asked_by=ADMIN)  # type: ignore[union-attr]  # no such host
    make_plugin(
        tmp_path / "bad", "badtask", {"hostTasks": ["twg.jira.issues"]}
    )  # a plugin that declares what the core does not know never loads
    with pytest.raises(PluginError, match="does not know"):
        discover_plugins(tmp_path / "bad")
    make_plugin(tmp_path / "core", "rem", {"hostTasks": ["git.clone"]})  # a core-only task
    with pytest.raises(PluginError, match="does not know"):
        discover_plugins(tmp_path / "core")
    with pytest.raises(PluginError):  # and a plugin that DID get it declared could still not ask it
        world.bb.host_task("git.clone", {}, world.host_a, asked_by=ADMIN)  # type: ignore[union-attr]


def test_a_wrong_answer_is_refused_without_echo_and_the_task_stays_claimed(world: World) -> None:
    task = world.ask()
    world.read()
    ok = {"word": "ok", "version": 1}
    bad_pr = {**PR, "url": "https://evil.example.com/x"}
    cases = {
        "extra top key": {**ok, "result": {"pullRequests": [PR]}, "note": SECRET_MARK},
        "extra key in a result": {**ok, "result": {"pullRequests": [PR], "extra": SECRET_MARK}},
        "extra key in a pull request": {
            **ok,
            "result": {"pullRequests": [{**PR, "body": SECRET_MARK}]},
        },
        "a foreign url": {**ok, "result": {"pullRequests": [bad_pr]}},
        "a url with a port": {
            **ok,
            "result": {"pullRequests": [{**PR, "url": "https://bitbucket.org:8443/a"}]},
        },
        "51 entries": {**ok, "result": {"pullRequests": [PR] * 51}},
        "a null field": {**ok, "result": {"pullRequests": [{**PR, "title": None}]}},
        "a long title": {**ok, "result": {"pullRequests": [{**PR, "title": SECRET_MARK * 40}]}},
        "a bad state": {**ok, "result": {"pullRequests": [{**PR, "state": "WEIRD"}]}},
        "ok without a result": ok,
        "a result without ok": {"word": "failed", "version": 1, "result": {"pullRequests": []}},
        "another version": {"word": "ok", "version": 2, "result": {"pullRequests": [PR]}},
        "a word of the server": {"word": "expired", "version": 1},
        "a free word": {"word": f"{SECRET_MARK} it went fine", "version": 1},
    }
    for label, body in cases.items():
        got = world.answer(task["id"], body)
        assert got.status_code == 422, (label, got.status_code, got.text)
        assert SECRET_MARK not in got.text, label  # never echoed
        assert world.state(task["id"]) == "claimed", label
    big = world.answer(
        task["id"],
        b'{"word": "ok", "version": 1, "result": {"pullRequests": [], "pad": "'
        + b"x" * 70000
        + b'"}}',
    )
    assert (
        big.status_code == 413 and "xxxx" not in big.text and world.state(task["id"]) == "claimed"
    )
    assert (
        world.answer(task["id"], {**ok, "result": {"pullRequests": [PR]}}).status_code == 204
    )  # then the good one works
    assert (
        world.answer(task["id"], {"word": "no_twg", "version": 1}).status_code == 409
    )  # another word for an answered task


def test_a_second_ask_returns_the_open_one_with_its_values_and_a_new_ask_follows_an_answer(
    world: World,
) -> None:
    first = world.ask(repo="alpha")
    again = world.ask(repo="beta")  # other values, same plugin and host
    assert again["id"] == first["id"] and again["values"]["repo"] == "alpha"
    with pytest.raises(
        (ApiError, PluginError)
    ):  # CL-768: only this install's computer is asked; another recorded host never
        world.ask(world.host_b, "beta")
    world.read()
    assert world.ask(repo="gamma")["id"] == first["id"]  # still open (claimed)
    assert world.answer(first["id"], {"word": "no_twg", "version": 1}).status_code == 204
    assert world.ask(repo="gamma")["id"] != first["id"]
    assert (
        world.db.query_one(
            "SELECT count(*) AS n FROM audit_entries WHERE action = 'host_tasks.ask'"
        )["n"]
        == 2
    )


def test_a_task_nobody_answered_in_two_minutes_is_expired(world: World) -> None:
    task = world.ask()
    world.read()
    old = "2020-01-01T00:00:00.000Z"
    with world.db.write() as conn:
        conn.execute("UPDATE host_tasks SET requested_at = ? WHERE id = ?", (old, task["id"]))
    assert (
        world.answer(
            task["id"], {"word": "ok", "version": 1, "result": {"pullRequests": []}}
        ).status_code
        == 409
    )  # too late
    gone = world.bb.host_task_result(task["id"])  # type: ignore[union-attr]
    assert gone["state"] == "answered" and gone["answer"] == "expired" and gone["result"] is None
    assert world.ask()["id"] != task["id"]  # asking again makes a new one


def test_the_report_says_whether_twg_is_installed_and_an_older_report_says_nothing(
    world: World,
) -> None:
    def report(seq: int, **extra: Any) -> dict[str, Any]:
        return {"v": 2, "seq": seq, "observedAt": now_iso(), "doctorVersion": "crewhub-cli", "host": {"label": "mac", "os": "darwin", "arch": "arm64"},
                "herdr": {"installed": False}, "docker": {"installed": False}, "tailscale": {"installed": False}, "tools": [], "folders": [], **extra}  # fmt: skip

    def put(body: dict[str, Any], key: str = KEY_A, host: str | None = None) -> Any:
        return world.host("PUT", f"/api/hosts/{host or world.host_a}/report", key, json=body)

    def twg_of(host: str) -> Any:
        """CL-768: Tools v2 shows this install's computer only (`machine`); another recorded host is not shown."""
        world.client.app.dependency_overrides[current_principal] = lambda: ADMIN  # type: ignore[attr-defined]
        try:
            machine = world.client.get("/api/tools").json()["machine"]
        finally:
            world.client.app.dependency_overrides.pop(current_principal, None)  # type: ignore[attr-defined]
        return machine["twg"] if machine["id"] == host else "not shown"

    assert put(report(1, twg={"installed": True})).status_code in (200, 204)
    assert twg_of(world.host_a) == {"installed": True}
    assert (
        put(report(1), KEY_B, world.host_b).status_code == 403
    )  # CL-768 3b: another computer's report: host_not_local
    assert twg_of(world.host_b) == "not shown"
    assert (
        put(report(2, twg={"installed": False, "path": "/x"})).status_code == 400
    )  # exactly one key
    assert put(report(2, twg={"installed": "yes"})).status_code == 400
    assert twg_of(world.host_a) == {"installed": True}  # unchanged by the refused ones
    assert (
        os.environ.get("PYTEST_CURRENT_TEST") and sqlite3.sqlite_version
    )  # (nothing real is touched)


def test_at_most_three_tasks_are_handed_out_a_read_the_oldest_first(world: World) -> None:
    ids = []
    with world.db.write() as conn:
        for n in range(5):  # one open task per plugin and host: five plugins' worth, made directly
            task_id = f"ht_{n:012d}"
            ids.append(task_id)
            conn.execute(
                "INSERT INTO host_tasks (id, host_id, plugin, task, task_values, asked_by, state, requested_at)"
                f" VALUES (?, ?, ?, ?, ?, '{OWNER_ID}', 'open', ?)",
                (
                    task_id,
                    world.host_a,
                    f"plug-{n}",
                    TASK,
                    '{"workspace":"ws","repo":"r"}',
                    now_iso(),
                ),
            )
    assert [t["id"] for t in world.read()] == ids[:3]
    assert [t["id"] for t in world.read()] == ids[3:]  # the rest stayed open
    assert world.read() == []


def test_an_answer_to_an_answered_task_is_validated_before_the_same_word_return(
    world: World,
) -> None:
    task = world.ask()
    world.read()
    good = {"word": "ok", "version": 1, "result": {"pullRequests": [PR]}}
    assert world.answer(task["id"], good).status_code == 204
    assert world.answer(task["id"], good).status_code == 204  # the same answer again: fine
    for label, body in {
        "a wrong version": {**good, "version": 2},
        "an extra key": {**good, "result": {"pullRequests": [PR], "x": 1}},
        "a result with a failure word": {
            "word": "failed",
            "version": 1,
            "result": {"pullRequests": []},
        },
    }.items():
        assert world.answer(task["id"], body).status_code == 422, label


def test_the_wire_models_do_not_coerce_and_the_url_rule_reads_the_raw_text(world: World) -> None:
    task = world.ask()
    world.read()
    cases = {
        "an id as a string": {**PR, "id": "44"},
        "an id as a boolean": {**PR, "id": True},
        "an id too large": {**PR, "id": 2**53},
        "a space in the url": {**PR, "url": "https://bitbucket.org/ws/a b"},
        "a tab in the url": {**PR, "url": "https://bitbucket.org/ws/a\tb"},
        "a newline in the url": {**PR, "url": "https://bitbucket.org/ws/a\nb"},
        "a backslash in the url": {**PR, "url": "https://bitbucket.org/ws\\x"},
        "an empty port": {**PR, "url": "https://bitbucket.org:/ws/x"},
        "a port": {**PR, "url": "https://bitbucket.org:443/ws/x"},
        "user info": {**PR, "url": "https://user@bitbucket.org/ws/x"},
        "a look-alike host": {**PR, "url": "https://bitbucket.org.evil.com/x"},
        "http": {**PR, "url": "http://bitbucket.org/ws/x"},
    }
    for label, pr in cases.items():
        body = {"word": "ok", "version": 1, "result": {"pullRequests": [pr]}}
        assert world.answer(task["id"], body).status_code == 422, label
    assert (
        world.answer(
            task["id"], {"word": "ok", "version": "1", "result": {"pullRequests": []}}
        ).status_code
        == 422
    )  # a version as a string
    assert world.state(task["id"]) == "claimed"
    ok = {"word": "ok", "version": 1, "result": {"pullRequests": [PR]}}
    assert world.answer(task["id"], ok).status_code == 204


def test_the_body_cap_checks_the_room_before_it_appends_a_chunk() -> None:
    import anyio

    from crewhub_loops.api.body_cap import read_capped_body

    class Chunks:
        def __init__(self, *chunks: bytes) -> None:
            self.headers: dict[str, str] = {}
            self._chunks = chunks

        async def stream(self) -> Any:
            for chunk in self._chunks:
                yield chunk

    async def run(*chunks: bytes) -> bytes:
        return await read_capped_body(Chunks(*chunks), 100)  # type: ignore[arg-type]

    assert (
        anyio.run(run, b"a" * 60, b"b" * 40) == b"a" * 60 + b"b" * 40
    )  # exactly the cap: unchanged
    with pytest.raises(ApiError) as over:
        anyio.run(run, b"a" * 60, b"b" * 41)
    assert over.value.status == 413
    with pytest.raises(ApiError):
        anyio.run(run, b"c" * 5000)  # one chunk far over the cap


def test_a_member_sees_no_computer_on_a_session_or_an_agent(
    world: World,
) -> None:
    """CL-768 (one device; it replaces CL-459's computer field): every session and lead runs on this install's computer, so
    Team and the agents list carry no computer at all, and a member reads nothing of a host, an id or a check."""
    app: FastAPI = world.client.app  # type: ignore[assignment]
    member = Principal(
        id="member-c", kind="user", display_name="Member C", via="session", role="member"
    )
    agent = world.db.query_one("SELECT principal_id FROM agents LIMIT 1")["principal_id"]
    with world.db.write() as w:
        w.execute("UPDATE agents SET herdr_session = 'acme' WHERE principal_id = ?", (agent,))
    snap = {
        "v": 1,
        "ts": now_iso(),
        "sessions": [{"name": "windows", "agents": []}, {"name": "acme", "agents": []}],
    }
    with world.db.write() as w:
        w.execute(
            "INSERT OR REPLACE INTO team_snapshot (id, ts, received_at, payload) VALUES (1, ?, ?, ?)",
            (snap["ts"], now_iso(), json.dumps(snap)),
        )
    app.dependency_overrides[current_principal] = lambda: member
    try:
        team = world.client.get("/api/team")
        agents = world.client.get("/api/agents")
    finally:
        app.dependency_overrides.pop(current_principal, None)
    assert team.status_code == 200 and agents.status_code == 200
    assert sorted(s["name"] for s in team.json()["sessions"]) == ["acme", "windows"]
    assert all("computer" not in s for s in team.json()["sessions"])
    mine = next(a for a in agents.json()["agents"] if a["id"] == agent)
    assert "computer" not in mine
    for text in (team.text, agents.text):
        for secret in (world.host_a, "hostId", "alias", "remote"):
            assert secret not in text
