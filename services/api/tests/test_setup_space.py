"""A person's `crewhub setup` makes the space (CL-268 piece 3), against the fake herdr and a stub of the admin API.

Nothing real is touched: `herdr` on PATH is clients/fixtures/fake_herdr.py with its own state directory, the API is an in-memory stub, and the
doctor's and `agent start`'s machine checks are answered ok. What is asserted is what setup SAYS to herdr and to the API.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"
LEAD = "crewhub-lead"
POSTMAN = "postman"


def load_fake_herdr() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "fake_herdr", CLIENTS / "fixtures" / "fake_herdr.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_crewhub() -> ModuleType:
    spec = importlib.util.spec_from_file_location("crewhub", CLIENTS / "crewhub.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["crewhub"] = module
    spec.loader.exec_module(module)
    return module


class StubApi:
    """The admin API as setup sees it: the crewhub lead, the postman's keys, the lane write. A key is 'used' once the agent is in the fake herdr."""

    def __init__(self, fake_dir: Path, postman_keys: bool = True) -> None:
        self.fake_dir = fake_dir
        self.postman_keys = postman_keys
        self.lanes: list[Any] | None = None  # None: the lane rows are the PUTs made so far
        self.admin_moves = False
        self.admin_uses = 0
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[tuple[str, str, Any]] = []
        self.account_dir = "/accounts/second"  # the folder of claude account 2

    def started(self, name: str) -> bool:
        config = json.loads((self.fake_dir / "config.json").read_text())
        return any(name in agents for agents in config["sessions"].values())

    def request(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path))
        self.bodies.append((method, path, body))
        if (method, path) == ("GET", "/api/claude-accounts"):
            return {
                "accounts": [{"id": 1, "configDir": None}, {"id": 2, "configDir": self.account_dir}]
            }
        if (method, path) == ("GET", "/api/agents"):
            return {"agents": [{"id": LEAD, "isCrewhubLead": True, "disabled": False}]}
        if method == "GET" and path.endswith("/keys"):
            name = path.split("/")[3]
            if name == POSTMAN and not self.postman_keys:
                return {"keys": []}
            keys = [
                {
                    "fingerprint": f"fp-{name}",
                    "scope": "agent",
                    "revokedAt": None,
                    "lastUsedAt": "t1" if self.started(name) else None,
                }
            ]
            if (
                name == LEAD and self.admin_moves
            ):  # the person's own admin key, used by every call setup makes: it moves during the wait
                self.admin_uses += 1
                admin = {"fingerprint": "fp-admin", "scope": "admin", "revokedAt": None}
                keys.append({**admin, "lastUsedAt": f"a{self.admin_uses}"})
            return {"keys": keys}
        if (method, path) == ("GET", "/api/lanes"):
            made = [p.split("/")[3] for m, p in self.calls if m == "PUT" and p.endswith("/lane")]
            return {
                "lanes": [
                    n if isinstance(n, dict) else {"agentId": n, "kind": "claude"}
                    for n in (made if self.lanes is None else self.lanes)
                ]
            }
        if method == "PUT" and path.endswith("/lane"):
            return {}
        if method == "GET" and path.endswith("/lane/program-dir"):  # CL-744: no saved home here
            return {"name": path.split("/")[3], "lane": False, "kind": None, "programDir": None}
        raise AssertionError(f"unexpected call {method} {path}")


class World:
    def __init__(
        self,
        tmp: Path,
        monkeypatch: pytest.MonkeyPatch,
        sessions: dict[str, Any] | None = None,
        stopped: list[str] | None = None,
        lead: str = LEAD,
        stub: bool = True,
    ) -> None:
        self.fake = tmp / "fake"
        self.fake.mkdir()
        (self.fake / "config.json").write_text(
            json.dumps({"sessions": {} if sessions is None else sessions, "stopped": stopped or []})
        )
        wrapper = tmp / "bin" / "herdr"
        wrapper.parent.mkdir()
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{CLIENTS / "fixtures" / "fake_herdr.py"}" "$@"\n'
        )
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
        self.secrets = tmp / "secrets"
        self.secrets.mkdir(mode=0o700)
        self.lead = lead
        for name in (lead, POSTMAN):
            key = self.secrets / f"agent-{name}.key"
            key.write_text("chl_" + "x" * 43 + "\n")
            key.chmod(0o400)
        self.work = tmp / "work"
        self.work.mkdir()
        monkeypatch.setenv("PATH", f"{wrapper.parent}:{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_HERDR_DIR", str(self.fake))
        monkeypatch.setenv("CREWHUB_ADMIN", lead)
        monkeypatch.setenv(
            "CHL_HOST_CONFIG_DIR", str(tmp / "conf")
        )  # claude's settings file goes here, never into the real home
        monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(self.secrets))
        monkeypatch.setenv("CREWHUB_SOCKET", str(tmp / "api.sock"))
        for variable in [*os.environ]:
            if variable.startswith(
                ("HERDR_", "CREWHUB_AGENT", "CREWHUB_HERDR", "CLAUDE_CONFIG", "CREWHUB_LOOPBACK")
            ):
                monkeypatch.delenv(variable, raising=False)
        monkeypatch.setattr(time, "sleep", lambda _s: None)
        self.crewhub = load_crewhub()
        fake_herdr = load_fake_herdr()
        self.herdr_main = (
            fake_herdr.main
        )  # the fake server a detached start "starts" (see the detached-start test)

        def run_herdr(argv: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            """`herdr` is the fake, called in this process (CL-289: a child process per call cost 25 ms): same code, same state directory, same answers."""
            hung = json.loads((self.fake / "config.json").read_text()).get("hang_agent_list", [])
            if argv[:1] == ["--session"] and argv[2:4] == ["agent", "list"] and argv[1] in hung:
                raise subprocess.TimeoutExpired(
                    ["herdr", *argv], _timeout
                )  # a server that never answers: the caller's timeout, at once
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = fake_herdr.main(list(argv))
            return subprocess.CompletedProcess(
                ["herdr", *argv], code, out.getvalue(), err.getvalue()
            )

        monkeypatch.setattr(self.crewhub, "run_herdr", run_herdr)
        ok = SimpleNamespace(answer="ok", detail="")
        for check in (
            "check_herdr",
            "check_program",
            "check_login",
            "check_api",
            "check_folder_trust",
        ):
            monkeypatch.setattr(self.crewhub, check, lambda *_a, **_k: "ok")
        monkeypatch.setattr(self.crewhub, "_look_command", lambda: ok)
        monkeypatch.setattr(self.crewhub, "run_doctor", lambda *_a, **_k: [])
        # CL-786: an opencode start puts crewhub's gate file first on the pane's PATH: not written here
        monkeypatch.setattr(
            self.crewhub, "ensure_opencode_gate", lambda: str(tmp / "conf" / "opencode-gate")
        )
        self.api = StubApi(self.fake)
        self.answers = True  # the agents reply `proof-<nonce>-0` on their screens (False: a pane that never answers)
        monkeypatch.setattr(self.crewhub, "pane_screen", self.screen)
        monkeypatch.setattr(
            self.crewhub, "box_wait_until", lambda now, *_a: now
        )  # F4: no time for the box wait: the start types exactly as main (this file is about setup, not the box)
        if stub:
            monkeypatch.setattr(self.crewhub, "AdminApi", lambda *_a, **_k: self.api)

    def screen(self, _session: str, _pane: str) -> str:
        """What a started agent's pane shows: its reply to the typed proof line, found by the nonce in the line herdr was given."""
        markers = "".join(  # CL-355: the typed chain `cd <folder> && ... && echo cdok-<n>-$((1+1))` has reached its last command: the shell printed the marker
            f"{m.group(1)}-2\n"
            for argv in self.calls()
            if "run" in argv
            for m in [re.search(r"echo (cdok-[0-9a-f]+)-\$\(\(1\+1\)\)", " ".join(argv))]
            if m
        )
        if not self.answers:
            return markers
        found = [
            re.search(r"`crewhub me --proof ([0-9a-f]{8})`", " ".join(argv))
            for argv in self.calls()
            if "prompt" in argv
        ]
        nonces = [m.group(1) for m in found if m]
        return markers + (
            f"> Run exactly this one command, on its own: `crewhub me --proof {nonces[-1]}`, then reply with the line it prints.\nproof-{nonces[-1]}-0-{nonces[-1]}"
            if nonces
            else ""
        )  # F3: the typed line's echo, then the token

    def config(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads((self.fake / "config.json").read_text())
        return loaded

    def calls(self) -> list[list[str]]:
        lines = (
            (self.fake / "calls.jsonl").read_text().splitlines()
            if (self.fake / "calls.jsonl").exists()
            else []
        )
        return [json.loads(line)["argv"] for line in lines]

    def setup(
        self,
        session: str = "s1",
        cwd: Path | None = None,
        kind: str = "claude",
        model: str = "opus",
    ) -> list[dict[str, str]]:
        args = self.crewhub.build_parser().parse_args(
            [
                "setup",
                "--session",
                session,
                "--kind",
                kind,
                "--model",
                model,
                "--cwd",
                str(cwd or self.work),
            ]
        )
        steps: list[dict[str, str]] = self.crewhub.run_setup(args)
        return steps


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_person_makes_one_space_with_the_lead_and_the_postman_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    steps = world.setup()
    assert [s["answer"] for s in steps if s["answer"] != "ok"] == [], steps
    made = world.config()["created"]
    assert [m["call"] for m in made] == [
        "workspace create",
        "pane split",
    ]  # ONE workspace, and the postman's pane split from the lead's
    workspace, split = made
    assert (
        workspace["label"] == "crewhub" and workspace["no_focus"] and split["no_focus"]
    )  # no focus taken
    assert (
        f"CREWHUB_AGENT={LEAD}" in workspace["env"] and f"CREWHUB_AGENT={POSTMAN}" in split["env"]
    )
    assert all(
        not v.startswith(("CREWHUB_AGENT=chl", "CREWHUB_KEY")) and "chl_" not in v
        for v in workspace["env"] + split["env"]
    )  # a path, never a secret
    typed = [
        c[-1] for c in world.calls() if c[:2] == ["--session", "s1"] and c[2:4] == ["pane", "run"]
    ]
    assert typed and all(
        line.startswith("cd ") and "export " not in line and "chl_" not in line for line in typed
    )  # CL-355: only the chain `cd <folder> && echo marker` is typed: no `export`, no secret
    assert set(world.config()["sessions"]["s1"]) == {LEAD, POSTMAN}
    assert [c for c in world.api.calls if c[0] == "PUT"] == [
        ("PUT", f"/api/agents/{LEAD}/lane"),
        ("PUT", f"/api/agents/{POSTMAN}/lane"),
    ]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_second_run_starts_only_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    world.setup()
    before = len(world.config()["created"])
    calls_before = len(world.calls())
    again = world.setup()
    assert (
        all(s["answer"] in ("ok", "already_running") for s in again)
        and len(world.config()["created"]) == before
    )
    assert not [
        c
        for c in world.calls()[calls_before:]
        if c[2:4] in (["workspace", "create"], ["pane", "split"]) or c[2:4] == ["agent", "start"]
    ]
    config = world.config()  # the postman is gone but its lane row exists: that is the lead-start road, setup makes no pane and writes no lane
    del config["sessions"]["s1"][POSTMAN]
    (world.fake / "config.json").write_text(json.dumps(config))
    gone = world.setup()
    assert gone[-1]["answer"] == "lane_exists" and len(world.config()["created"]) == before
    world.api.lanes = []  # ... and with NO lane row yet: only the postman is made again, in the workspace of the lead that runs
    world.setup()
    made = world.config()["created"][before:]
    assert [m["call"] for m in made] == ["pane split"] and made[0]["pane"].split(":")[
        0
    ] == world.config()["panes"][LEAD].split(":")[0]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_a_lead_with_a_lane_row_of_this_session_and_no_pane_is_restarted_by_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    """CL-408: the lead is gone, its lane row (the shape GET /api/lanes serves) is of this session and complete:
    setup restarts it through the lead-start road and says so. Another session's row, or no key file, stays a stop."""
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    world.setup()
    monkeypatch.setattr(  # the skill goes under the real home folder: not in a test
        world.crewhub, "install_project_lead_skill", lambda *_a, **_k: ("ok", "")
    )
    config = world.config()
    del config["sessions"]["s1"][LEAD]
    (world.fake / "config.json").write_text(json.dumps(config))
    row = {
        "agentId": LEAD,
        "kind": "claude",
        "session": "s1",
        "cwd": str(world.work),
        "desired": {"model": "opus", "effort": "high", "permissionMode": "default"},
        "where": "split",
        "closedAt": None,
        "revision": 3,
    }
    row["desired"]["account"] = 2  # type: ignore[index]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/accounts/callers-own")  # NOT the saved account
    world.api.lanes = [row, POSTMAN]
    elsewhere = world.setup()
    assert world.config()["sessions"]["s1"].get(LEAD) is not None
    assert [s["answer"] for s in elsewhere if LEAD in s["step"]] == [
        "restarted"
    ]  # CL-419: a restart has its own fixed word, a first start stays `ok`
    assert "now names the new pane" in elsewhere[-1]["detail"]
    lead_put = [b for m, p, b in world.api.bodies if (m, p) == ("PUT", f"/api/agents/{LEAD}/lane")][
        -1
    ]
    assert lead_put["revision"] == 3 and lead_put["accountId"] == 2 and lead_put["effort"] == "high"
    assert "callers-own" not in json.dumps(
        world.calls()
    )  # the pane is told the SAVED account, not the caller's
    assert "/accounts/second" in json.dumps(world.calls())

    def chains(
        start: int = 0,
    ) -> list[str]:  # the typed `cd ... && ... && echo cdok-...` lines, in order
        return [
            c[-1] for c in world.calls()[start:] if c[2:4] == ["pane", "run"] and "cdok-" in c[-1]
        ]

    folder_chain = chains()[-1]
    assert "export CLAUDE_CONFIG_DIR=/accounts/second" in folder_chain
    assert (
        "unset CLAUDE_CONFIG_DIR" not in folder_chain
    )  # CL-428: a folder account exports its folder and unsets nothing
    config = world.config()  # CL-428: the same lane pinned to the STANDARD account (account 1: no folder) UNSETS CLAUDE_CONFIG_DIR in the chain it types
    del config["sessions"]["s1"][LEAD]
    (world.fake / "config.json").write_text(json.dumps(config))
    row["desired"]["account"] = 1  # type: ignore[index]
    world.api.lanes = [row, POSTMAN]
    before = len(world.calls())
    world.setup()
    standard = chains(before)
    assert standard and all(
        "unset CLAUDE_CONFIG_DIR" in c and "export CLAUDE_CONFIG_DIR" not in c for c in standard
    )
    assert re.search(
        r"cd \S+ && .*unset CLAUDE_CONFIG_DIR.* && echo cdok-[0-9a-f]+-\$\(\(1\+1\)\)", standard[0]
    )
    config = world.config()  # the postman too: its lane row is complete and of this session
    del config["sessions"]["s1"][POSTMAN]
    (world.fake / "config.json").write_text(json.dumps(config))
    prow = {
        **row,
        "agentId": POSTMAN,
        "desired": {"model": "haiku", "account": 2, "permissionMode": "default"},
    }
    world.api.lanes = [row, prow]
    puts = world.api.calls.count(("PUT", f"/api/agents/{POSTMAN}/lane"))
    # A standalone Mac without the watcher also gets a separate setup reminder.
    with monkeypatch.context() as patch:
        patch.delenv("CHL_APP_DATA", raising=False)
        patch.setattr(world.crewhub, "POSTMAN_WATCH_PLIST", str(tmp_path / "watcher.plist"))
        # Keep the skill installer's native atomic rename and the interpreter unchanged.
        patch.setattr(world.crewhub, "sys", SimpleNamespace(**(vars(sys) | {"platform": system})))
        back = world.setup()
    assert world.config()["sessions"]["s1"].get(POSTMAN) is not None
    expected = [("postman (claude haiku)", "restarted")]
    if system == "darwin":
        expected.append(("postman watcher", "ok"))
    assert [(s["step"], s["answer"]) for s in back if "postman" in s["step"]] == expected
    assert world.api.calls.count(("PUT", f"/api/agents/{POSTMAN}/lane")) == puts + 1
    post_put = [
        b for m, p, b in world.api.bodies if (m, p) == ("PUT", f"/api/agents/{POSTMAN}/lane")
    ][-1]
    assert (
        post_put["cwd"] == str(world.work) and post_put["revision"] == 3
    )  # the saved folder, bound to the row read
    assert post_put["accountDir"] == "second" and "callers-own" not in json.dumps(world.calls())
    config = world.config()  # ... but never twice: it runs in ANOTHER session
    config["sessions"]["s2"] = {POSTMAN: "idle"}
    del config["sessions"]["s1"][POSTMAN]
    (world.fake / "config.json").write_text(json.dumps(config))
    twice = world.setup()
    assert twice[-1]["answer"] == "name_taken" and "s2" in twice[-1]["detail"]
    assert POSTMAN not in world.config()["sessions"]["s1"]
    config = world.config()
    del config["sessions"]["s2"]
    (world.fake / "config.json").write_text(json.dumps(config))
    world.api.lanes = [row, prow]
    world.setup()  # the postman is back in s1 for the cases below
    config = world.config()
    del config["sessions"]["s1"][LEAD]
    (world.fake / "config.json").write_text(json.dumps(config))
    puts = world.api.calls.count(("PUT", f"/api/agents/{LEAD}/lane"))
    real_start = world.crewhub.start_lead

    def stopped_after_start(*a: Any, **k: Any) -> Any:
        answer = real_start(*a, **k)
        config = world.config()  # the owner stops it again right after the start
        config["sessions"]["s1"].pop(LEAD, None)
        (world.fake / "config.json").write_text(json.dumps(config))
        return answer

    monkeypatch.setattr(world.crewhub, "start_lead", stopped_after_start)
    moved = world.setup()
    assert "no longer runs in" in next(x for x in moved if LEAD in x["step"])["detail"]
    assert world.api.calls.count(("PUT", f"/api/agents/{LEAD}/lane")) == puts  # nothing written
    monkeypatch.setattr(world.crewhub, "start_lead", real_start)
    config = world.config()
    config["sessions"]["s1"].pop(LEAD, None)
    (world.fake / "config.json").write_text(json.dumps(config))
    world.api.lanes = [{**row, "session": "other"}, POSTMAN]
    refused = world.setup()
    assert refused[-1]["answer"] == "lane_exists" and LEAD not in world.config()["sessions"]["s1"]
    world.api.lanes = [row, POSTMAN]
    (world.secrets / f"agent-{LEAD}.key").unlink()
    nokey = world.setup()
    assert nokey[-1]["answer"] == "no_key" and "crewhub lead start" in nokey[-1]["again"]


def test_the_postman_without_a_key_is_never_given_one_by_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    world.api.postman_keys = False
    steps = world.setup()
    last = steps[-1]
    assert (
        last["step"] == "postman" and last["answer"] == "no_key" and "installer" in last["detail"]
    )
    assert not [c for c in world.api.calls if c[0] == "POST"]  # no POST /api/agents/postman/keys
    assert "created" not in world.config()  # and no space was made for a run that could not finish


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_new_session_is_started_detached_and_a_stopped_one_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-289: no real child and no waiting. The detached start is a `Popen` the test replaces: it records WHAT was started and HOW (the argv and the detaching arguments), and
    stands in for the server by registering the session in the fake herdr at once. A real detached child, if ever wanted, is a proof script outside the set."""
    world = World(tmp_path, monkeypatch)
    started: list[tuple[list[str], dict[str, Any]]] = []

    class FakePopen:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            started.append((list(argv), kwargs))
            world.herdr_main(
                list(argv[1:])
            )  # `herdr --session NAME server`: the session is running from now on

    monkeypatch.setattr(world.crewhub.subprocess, "Popen", FakePopen)
    steps = world.setup("fresh")
    session = steps[0]
    assert (
        session["step"] == "herdr session"
        and session["answer"] == "ok"
        and "herdr session stop fresh" in session["detail"]
    )
    assert len(started) == 1
    argv, kwargs = started[0]
    assert Path(argv[0]).name == "herdr" and argv[1:] == ["--session", "fresh", "server"]
    assert kwargs == {  # fully detached: its own session, nothing inherited, never in this folder
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "start_new_session": True,
        "cwd": "/",
    }
    assert "fresh" in world.config()["sessions"]
    (tmp_path / "second").mkdir()
    stopped = World(tmp_path / "second", monkeypatch, stopped=["old"])
    steps = stopped.setup("old")
    assert steps[0]["answer"] == "no_herdr" and "stopped" in steps[0]["detail"]
    assert len(started) == 1  # a stopped session started nothing
    assert ["--session", "old", "server"] not in stopped.calls()


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_persons_own_admin_key_use_is_never_the_proof_of_a_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The crewhub lead's ADMIN key is the person's road; its last use moves during the wait, the agent key's does not: the start is unproven."""
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    world.api.admin_moves = True
    original = world.api.started
    world.api.started = lambda name: False if name == LEAD else original(name)  # type: ignore[method-assign]
    monkeypatch.setattr(world.crewhub, "START_PROOF_WAIT_S", 0.002)
    steps = world.setup()
    lead = next(s for s in steps if s["step"].startswith("crewhub lead"))
    assert lead["answer"] == "start_unproven" and "stamp did not move" in lead["detail"]
    assert world.api.admin_uses >= 2  # the admin key's last use did move


def test_a_plan_that_moved_makes_setup_answer_stale_before_anything_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-398 (the outside review): `--expect-lead` and `--expect-session` are what the desktop app's card showed; `setup` reads the lead and its session first, and when they differ answers `stale` with nothing
    written or started (the only calls are reads)."""
    world = World(tmp_path, monkeypatch)
    cli = world.crewhub
    calls: list[tuple[str, str]] = []

    class Api:
        lead, session = LEAD, "work"

        def request(self, method: str, path: str, body: Any = None) -> Any:
            calls.append((method, path))
            if (method, path) == ("GET", "/api/agents"):
                return {
                    "agents": [
                        {
                            "id": self.lead,
                            "isCrewhubLead": True,
                            "disabled": False,
                            "herdrSession": self.session,
                        }
                    ]
                }
            raise AssertionError(f"a write or an unexpected call: {method} {path}")

    api = Api()
    monkeypatch.setattr(cli, "setup_admin", lambda args: api)
    monkeypatch.setattr(cli, "validate_login_first", lambda: None)

    def args(lead: str, session: str) -> SimpleNamespace:
        return SimpleNamespace(expect_lead=lead, expect_session=session, session=None)

    cli.check_expected_plan(args(LEAD, "work"))  # what was approved is what is there: nothing said
    cli.check_expected_plan(
        SimpleNamespace(expect_lead=None, expect_session=None, session=None)
    )  # no flag, no check
    for lead, session in (("other-lead", "work"), (LEAD, "moved")):
        steps = cli.run_setup(args(lead, session))
        assert [(s["step"], s["answer"]) for s in steps] == [("crewhub lead", "stale")], (
            lead,
            session,
        )
    assert set(calls) == {("GET", "/api/agents")}  # reads only
    assert not any(
        (world.fake / "config.json").read_text().count(w) for w in ("pane run",)
    )  # herdr was not asked to do anything


def test_a_lead_that_changes_during_the_doctor_makes_setup_answer_stale_before_acting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-409 (the outside review on CL-398): the entry check passes, then another owner tab changes the lead while the doctor runs; the lead read AFTER the doctor is not the approved one, on both roads, and `setup` answers
    `stale` having made only reads."""
    world = World(tmp_path, monkeypatch)
    cli = world.crewhub
    calls: list[tuple[str, str]] = []

    class Api:
        lead = LEAD

        def request(self, method: str, path: str, body: Any = None) -> Any:
            calls.append((method, path))
            if (method, path) == ("GET", "/api/agents"):
                return {
                    "agents": [
                        {
                            "id": self.lead,
                            "isCrewhubLead": True,
                            "disabled": False,
                            "herdrSession": "work",
                        }
                    ]
                }
            if (method, path) == ("GET", "/api/lanes"):
                return {"lanes": []}  # CL-744: the saved homes, judged before herdr
            raise AssertionError(f"a write or an unexpected call: {method} {path}")

    api = Api()

    def doctor(kinds: Any, other: Any, session: Any) -> list[Any]:
        api.lead = "other-lead"  # changed while the doctor ran
        return []

    monkeypatch.setattr(cli, "setup_admin", lambda args: api)
    monkeypatch.setattr(cli, "validate_login_first", lambda: None)
    monkeypatch.setattr(cli, "run_doctor", doctor)
    monkeypatch.setattr(cli, "herdr_session_rows", lambda: [])
    monkeypatch.setattr(cli, "choose_session", lambda args, rows, lead_session: "work")
    monkeypatch.setattr(cli, "ensure_session", lambda *a, **k: None)
    for person in (True, False):
        api.lead = LEAD
        calls.clear()
        monkeypatch.setattr(cli, "person_mode", lambda person=person: person)
        args = SimpleNamespace(
            expect_lead=LEAD,
            expect_session="work",
            session="work",
            kind="claude",
            postman_kind=None,
            postman_model=None,
            postman_effort=None,
        )
        steps = cli.run_setup(args)
        assert [(s["step"], s["answer"]) for s in steps] == [
            ("doctor", "ok"),
            ("crewhub lead", "stale"),
        ], person
        assert set(calls) == {("GET", "/api/agents"), ("GET", "/api/lanes")}, person  # reads only


def test_the_setup_child_arms_a_deadline_of_its_own_and_ends_its_group_when_it_runs_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-409: `--deadline-s` arms an interval timer in the child itself, so a stalled run ends without the program that started it: one `timeout` answer, its process group killed, exit 124."""
    import os
    import signal

    world = World(tmp_path, monkeypatch)
    cli = world.crewhub
    armed: dict[str, Any] = {}
    monkeypatch.setattr(
        signal, "signal", lambda sig, handler: armed.update(sig=sig, handler=handler)
    )
    monkeypatch.setattr(
        signal, "setitimer", lambda which, seconds: armed.update(which=which, seconds=seconds)
    )
    seen: dict[str, Any] = {}

    def fake_run_setup(args: Any) -> list[dict[str, str]]:
        seen["armed_before_the_run"] = dict(armed)
        return []

    monkeypatch.setattr(cli, "run_setup", fake_run_setup)
    monkeypatch.setattr(cli, "setup_closing_block", lambda *a, **k: None, raising=False)
    try:
        cli.cmd_setup(None, SimpleNamespace(deadline_s=230, json=True))
    except Exception:  # noqa: BLE001 - only the arming before the run matters here
        pass
    assert (
        seen["armed_before_the_run"]["sig"] == signal.SIGALRM
        and seen["armed_before_the_run"]["seconds"] == 230
    )
    # the handler: one timeout answer on stdout, the process group killed (it leads one), exit 124
    written: list[bytes] = []
    killed: list[tuple[int, int]] = []
    exits: list[int] = []
    monkeypatch.setattr(os, "write", lambda fd, data: written.append(data) or len(data))
    monkeypatch.setattr(os, "getpgrp", lambda: 4242)
    monkeypatch.setattr(os, "getpid", lambda: 4242)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed.append((pgid, sig)))
    monkeypatch.setattr(os, "_exit", lambda code: exits.append(code))
    armed["handler"](signal.SIGALRM, None)
    assert (
        written == [b'{"answer":"timeout","steps":[]}\n']
        and killed == [(4242, signal.SIGKILL)]
        and exits == [124]
    )
    # not a group leader (a person's run): only the process itself ends
    killed.clear()
    monkeypatch.setattr(os, "getpid", lambda: 7)
    armed["handler"](signal.SIGALRM, None)
    assert killed == [] and exits == [124, 124]
