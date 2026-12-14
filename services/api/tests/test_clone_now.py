"""CL-529: the owner's click on "Clone now" queues exactly ONE `git.clone` for the computer that holds the project's folder, with the server's own values, through the REAL authentication (the owner's session
cookie and an Origin; an agent key is 403); the computer's answer settles that project's start and no other; and the machine side (`run_git_clone`) checks the values again, stays under HOME, refuses native Windows and
takes the CLI's lock. The coordination cases: two projects on one folder and computer, a terminal clone running, the folders computer changed, an expired task. In memory, the real app, host keys made in the test."""

import sys
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import fingerprint_of, key_digest
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.domain import owner_requests
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from other_host import record_other_host
from owner_id import OWNER_ID
from test_cli_logins import login as terminal_login
from test_cli_logins import world as seed_session

KEY_A, KEY_B = "chh_" + "C" * 43, "chh_" + "D" * 43
AGENT_KEY = "chl_" + "a" * 43
SESSION = "owner-session-token"
FOLDER = "/home/user/work/acme-reach"
CLICK = "/api/projects/acme-reach/start/clone"
MORE = "/api/projects/crewhub-loops/start/clone"


class World:
    def __init__(self, client: TestClient, origin: str) -> None:
        self.client, self.origin = client, origin
        self.db = client.app.state.chl.db  # type: ignore[attr-defined]
        self.host_a, _, _ = HostKeys(self.db).enroll("mac-a", host_key_digest(KEY_A), local=True)
        self.host_b, _ = record_other_host(self.db, "mac-b", host_key_digest(KEY_B))
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)"
                f" VALUES (?, '{OWNER_ID}', ?, ?, ?)",
                (token_hash(SESSION), now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=1))),
            )
            digest = key_digest(AGENT_KEY)
            conn.execute(
                "INSERT INTO agent_keys (fingerprint, agent_id, digest, scope, created_at)"
                " VALUES (?, 'press-lead', ?, 'agent', ?)",
                (fingerprint_of(digest), digest, now_iso()),
            )
            for slug in ("acme-reach", "crewhub-loops"):  # two projects, ONE folder, ONE computer
                conn.execute(
                    "UPDATE projects SET root_folder = ?, folders_host_id = ? WHERE slug = ?",
                    (FOLDER, self.host_a, slug),
                )
                pid = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()[0]
                conn.execute(
                    "INSERT INTO project_starts (project_id, owner, repo, branch, created_by,"
                    f" created_at) VALUES (?, 'acme', 'site', 'feature/foo+bar', '{OWNER_ID}', ?)",
                    (pid, now_iso()),
                )

    def owner(self, path: str, origin: bool = True) -> Any:
        self.client.cookies.set(SESSION_COOKIE, SESSION)
        headers = {"origin": self.origin} if origin else {}
        return self.client.post(path, headers=headers)

    def agent(self, path: str) -> Any:
        self.client.cookies.clear()
        return self.client.post(
            path, headers={"authorization": f"Bearer {AGENT_KEY}", "origin": self.origin}
        )

    def host(self, method: str, path: str, key: str, **kw: Any) -> Any:
        self.client.cookies.clear()
        headers = {"authorization": f"Bearer {key}", "origin": self.origin}
        return self.client.request(method, path, headers=headers, **kw)

    def not_local(self, host: str, key: str) -> bool:
        """CL-768 3b: the key of a host that is not this install's computer is refused at the choke point."""
        got = self.host("GET", f"/api/hosts/{host}/tasks", key)
        return got.status_code == 403 and got.json()["error"]["code"] == "host_not_local"  # type: ignore[no-any-return]

    def tasks(self, host: str, key: str) -> list[dict[str, Any]]:
        return self.host("GET", f"/api/hosts/{host}/tasks", key).json()["tasks"]

    def answer(self, host: str, key: str, task_id: str, result: dict[str, Any]) -> Any:
        body = {"word": "ok", "version": 1, "result": result}
        return self.host("POST", f"/api/hosts/{host}/tasks/{task_id}/answer", key, json=body)

    def state(self, slug: str) -> str:
        return self.db.query_one(
            "SELECT s.state FROM project_starts s JOIN projects p ON p.id = s.project_id"
            " WHERE p.slug = ?",
            (slug,),
        )["state"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        yield World(client, settings.public_url)


CLONED = {"word": "cloned", "branch": "feature/foo+bar", "head": "0123456789ab"}


def test_only_the_owners_session_clicks_and_the_answer_settles_that_project_alone(
    world: World,
) -> None:
    assert world.agent(CLICK).status_code == 403
    assert world.owner(CLICK, origin=False).status_code == 403  # a click comes from the web app
    first = world.owner(CLICK)  # a branch only the clone's rule allows (`feature/foo+bar`)
    assert first.status_code == 200 and first.json()["start"]["clone"] == "waiting"
    assert world.owner(CLICK).status_code == 409  # a second click while one is waiting
    assert world.owner(MORE).status_code == 409  # one computer, one clone at a time
    [task] = world.tasks(world.host_a, KEY_A)
    assert task["task"] == "git.clone" and task["values"]["folder"] == FOLDER
    assert task["values"]["slug"] == "acme-reach" and task["values"]["branch"] == "feature/foo+bar"
    assert world.answer(world.host_a, KEY_A, task["id"], CLONED).status_code == 204
    assert (world.state("acme-reach"), world.state("crewhub-loops")) == ("cloned", "pending")


def test_the_clone_goes_to_this_computer_whatever_the_old_binding_says_and_an_expired_one_blocks_nothing(
    world: World,
) -> None:
    """CL-768 (one device): the clone is queued for this install's computer even when the old folders-computer column names
    another recorded host; when the local host changes (the flip), the former one is handed nothing and the click queues
    for the new one."""
    with world.db.write() as conn:
        conn.execute(
            "UPDATE projects SET folders_host_id = ? WHERE slug = 'acme-reach'", (world.host_b,)
        )
    assert world.owner(CLICK).status_code == 200  # queued for A (the local host), not yet read
    assert world.not_local(
        world.host_b, KEY_B
    )  # the old binding is not read; B's key opens nothing (3b)
    with world.db.write() as conn:  # the flip: B becomes the local host, A does not stay it
        conn.execute("UPDATE hosts SET is_local = 0 WHERE id = ?", (world.host_a,))
        conn.execute("UPDATE hosts SET is_local = 1 WHERE id = ?", (world.host_b,))
    assert world.not_local(
        world.host_a, KEY_A
    )  # A is no longer this computer: its key opens nothing
    assert world.owner(CLICK).status_code == 200  # B now
    [task] = world.tasks(world.host_b, KEY_B)
    with (
        world.db.write() as conn
    ):  # B never answers: past its time the web says so and nothing waits
        conn.execute(
            "UPDATE host_tasks SET requested_at = ?", (to_iso(utcnow() - timedelta(minutes=5)),)
        )
        conn.execute(
            "UPDATE host_tasks SET claimed_at = ?", (to_iso(utcnow() - timedelta(minutes=13)),)
        )
    with write_tx(world.db, None) as tx:
        facts = owner_requests._checkout_facts(tx, "acme-reach")  # the terminal road is free again
    assert facts["projectId"]
    assert world.owner(CLICK).status_code == 200  # and so is the web


def test_a_terminal_clone_that_is_running_blocks_the_click_until_it_reports(world: World) -> None:
    seed_session(world.db)
    login_id, _ = terminal_login(world.db)
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO owner_requests (id, login_id, user_id, session_id, operation, target,"
            " payload, expect, card, payload_hash, state, created_at, expires_at, consumed_at)"
            f" VALUES ('or_X', ?, '{OWNER_ID}', 's', 'project.checkout', 'acme-reach', '{{}}', '{{}}', '{{}}',"
            " ?, 'consumed', ?, ?, ?)",
            (login_id, "0" * 64, now_iso(), now_iso(), now_iso()),
        )
    blocked = world.owner(CLICK)
    assert (
        blocked.status_code == 409
        and blocked.json()["error"]["detail"]["reason"] == "checkout_open"
    )
    with world.db.write() as conn:  # the CLI's report ends it
        conn.execute(
            "UPDATE project_starts SET reported_at = ? WHERE state = 'pending'",
            (to_iso(utcnow() + timedelta(seconds=5)),),
        )
    assert world.owner(CLICK).status_code == 200


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    from test_start_proof import load_crewhub

    return load_crewhub()


GOOD = {
    "owner": "acme",
    "repo": "site",
    "folder": "/home/user/work/acme-reach",
    "project": "pr_0123456789AB",
    "slug": "acme-reach",
    "branch": "feature/foo+bar",
}


def test_the_machine_checks_again_stays_under_home_and_takes_the_clis_lock(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/home/user")
    seen: list[tuple[Any, ...]] = []

    def fake_clone(*args: Any) -> tuple[str, str | None, str | None]:
        seen.append(args)
        return "cloned", "feature/foo+bar", "0123456789ab"

    held: list[str] = []

    def lock(slug: str) -> int | None:
        held.append(slug)
        return (
            None if slug == "busy" else 2**20
        )  # a descriptor that is not ours: os.close fails below

    monkeypatch.setattr(cli.os, "close", lambda fd: None)
    word, result = cli.run_git_clone(GOOD, clone=fake_clone, lock=lock)
    assert (word, result) == (
        "ok",
        {"word": "cloned", "branch": "feature/foo+bar", "head": "0123456789ab"},
    )
    assert seen == [("acme", "site", "feature/foo+bar", "/home/user/work/acme-reach")] and held == [
        "acme-reach"
    ]
    for bad in (
        {**GOOD, "extra": "x"},
        {**GOOD, "owner": "-x"},
        {**GOOD, "branch": "a..b"},
        {**GOOD, "project": "acme-reach"},
        {**GOOD, "folder": "/home/user/../etc"},
    ):
        assert cli.run_git_clone(bad, clone=fake_clone, lock=lock) == ("bad_values", None)
    assert cli.run_git_clone({**GOOD, "folder": "/etc/x"}, clone=fake_clone, lock=lock) == (
        "ok",
        {"word": "no_folder"},
    )
    assert cli.run_git_clone({**GOOD, "slug": "busy"}, clone=fake_clone, lock=lock) == (
        "failed",
        None,
    )
    monkeypatch.setattr(sys, "platform", "win32")
    assert cli.run_git_clone(GOOD, clone=fake_clone, lock=lock) == ("failed", None)
    assert len(seen) == 1  # nothing else ever reached the engine


def test_the_whole_road_the_click_the_claim_the_machine_run_and_the_answer(
    world: World, cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/home/user")
    monkeypatch.setattr(cli.os, "close", lambda fd: None)
    ran: list[tuple[Any, ...]] = []

    def fake_clone(*args: Any) -> tuple[str, str | None, str | None]:
        ran.append(args)
        return "cloned", "feature/foo+bar", "0123456789ab"

    monkeypatch.setitem(
        cli.HOST_TASKS,
        "git.clone",
        lambda values: cli.run_git_clone(values, clone=fake_clone, lock=lambda slug: 2**20),
    )
    assert world.owner(CLICK).status_code == 200
    [task] = world.tasks(world.host_a, KEY_A)  # claimed by the (fake) computer
    assert world.owner(CLICK).status_code == 409  # a computer has it and may be writing
    assert world.owner(CLICK).json()["error"]["detail"]["reason"] == "cloning_now"
    word, result = cli.run_host_task(task["task"], task["values"])
    assert (word, ran[0][:3]) == ("ok", ("acme", "site", "feature/foo+bar"))
    assert world.answer(world.host_a, KEY_A, task["id"], result).status_code == 204
    assert world.state("acme-reach") == "cloned"


def test_a_folders_only_computer_gets_its_own_sentence_and_a_disabled_one_keeps_no_host(
    world: World,
) -> None:
    """CL-768: a disabled local host is no_host; the container road's folders-only key as the local host is folders_only."""
    with world.db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 1 WHERE id = ?", (world.host_a,))
    assert world.owner(CLICK).json()["error"]["detail"]["reason"] == "no_host"
    with world.db.write() as conn:
        conn.execute("UPDATE hosts SET is_local = 0 WHERE id = ?", (world.host_a,))
    HostKeys(world.db).enroll(FOLDERS_ONLY_LABEL, host_key_digest("chh_" + "F" * 43), local=True)
    refused = world.owner(MORE)
    assert (
        refused.status_code == 409 and refused.json()["error"]["detail"]["reason"] == "folders_only"
    )
    assert "only reports folders" in refused.json()["error"]["message"]
