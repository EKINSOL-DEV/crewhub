"""CL-285 piece A: `scripts/team-probe.py`, the Python team probe for a machine that cannot run the bash one (a Mac). herdr is a FAKE function (never started): for the snapshot the probe reads only
`session list --json` and `agent list` (these tests turn the CL-781 input and runtime passes off with CHL_PROBE_INPUTS=0 and CHL_PROBE_RUNTIME=0; those passes have their own file, `test_team_probe_passes.py`), reduces what it read to the snapshot the server accepts (`blocked` kept; no secret, escape or control character in a context line), and PUTs it as the
agent `team-probe` through the real app. A session that does not answer is skipped; none answering is exit 1 and no PUT; a refusal prints the client's sentence and never a key."""

import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain.team import SnapshotIn
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
KEY = "chl_" + "P" * 43  # made here: never a real key
ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def load_probe() -> tuple[ModuleType, ModuleType]:
    sys.path.insert(0, str(ROOT / "clients"))
    spec = importlib.util.spec_from_file_location(
        "team_probe_under_test", ROOT / "scripts" / "team-probe.py"
    )
    assert spec and spec.loader
    probe = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(probe)
        client = probe.load_client()
    except SystemExit:
        pytest.skip(
            "the CLI refuses to load from this checkout (a directory above it is writable by others)"
        )
    return probe, client


def entry(
    name: str, status: str, pane: str = "w1:p1", title: str | None = "a line", **more: Any
) -> dict[str, Any]:
    return {
        "name": name,
        "agent_status": status,
        "pane_id": pane,
        "workspace_id": "w1",
        "terminal_title": title,
        **more,
    }


def test_the_client_is_this_checkouts_file_whatever_the_environment_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CL-610.8: `CREWHUB_CLIENT` chose the file a key-holding watcher loads; it is gone. A person who still sets it sees
    no difference: the file next to the script is loaded. (The same line is in scripts/postman-watch and scripts/lane-watch.)"""
    probe, _ = load_probe()
    asked: list[str] = []

    def no_spec(name: str, path: Any) -> None:
        asked.append(str(path))

    monkeypatch.setenv("CREWHUB_CLIENT", str(tmp_path / "another.py"))
    monkeypatch.delitem(sys.modules, "crewhub_client")
    monkeypatch.setattr(probe.importlib.util, "spec_from_file_location", no_spec)
    with pytest.raises(SystemExit):
        probe.load_client()
    assert asked == [str(ROOT / "clients" / "crewhub.py")]
    for script in ("postman-watch", "lane-watch", "team-probe.py"):
        assert "CREWHUB_CLIENT" not in (ROOT / "scripts" / script).read_text()


def test_the_reduction_keeps_blocked_and_leaves_no_secret_escape_or_control_character() -> None:
    probe, _ = load_probe()
    long_line = "x" * 500
    entries = [
        entry(
            "postman",
            "blocked",
            title="\x1b[31mThis command requires approval: crewhub deliver next\x1b[0m\x07",
        ),
        entry("loop-lead", "idle", "w1:p2", title="token = abc123 and a key " + KEY),
        entry("weird", "dancing", "w1:p3", title=long_line),
        entry("loop-lead", "working", "w1:p4"),  # a repeated name: the first wins
        {"agent_status": "idle", "pane_id": "not a pane!"},  # no usable name and no pane
        "not a dict",
        entry("w1:p9", "done", "w1:p9", title=None, tokens={"context": "ctx line"}),
    ]
    body = probe.build_snapshot(
        [("main", entries), ("main", []), ("bad name!", [])],
        datetime(2026, 10, 7, 12, 0, tzinfo=UTC),
    )
    assert body["ts"] == "2026-10-07T12:00:00Z" and [s["name"] for s in body["sessions"]] == [
        "main"
    ]
    SnapshotIn.model_validate(body)  # the server's own model accepts it
    by = {a["name"]: a for a in body["sessions"][0]["agents"]}
    assert by["postman"]["status"] == "blocked" and by["weird"]["status"] == "unknown"
    assert "\x1b" not in json.dumps(by["postman"]) and "\x07" not in json.dumps(by["postman"])
    assert (
        KEY not in json.dumps(body)
        and "abc123" not in json.dumps(body)
        and "[redacted]" in by["loop-lead"]["contextLine"]
    )
    assert (
        len(by["weird"]["contextLine"]) <= 200
        and by["loop-lead"]["status"] == "idle"
        and by["w1:p9"]["contextLine"] == "ctx line"
    )
    assert len(by) == 4


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[dict[str, Any]]:
    probe, client = load_probe()
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=ROOT / "config",
        watchdog_mode="off",
    )
    app = create_app(settings)
    for name in ("CREWHUB_AGENT", "CHL_TEAM_SESSIONS"):
        monkeypatch.delenv(name, raising=False)
    for name in ("CHL_PROBE_INPUTS", "CHL_PROBE_RUNTIME"):
        monkeypatch.setenv(
            name, "0"
        )  # CL-781: the snapshot half only (the input and runtime passes read screens, process info and a key: test_team_probe_passes.py, with fakes)
    herdr: dict[str, Any] = {
        "calls": [],
        "sessions": {"main": [entry("postman", "blocked"), entry("loop-lead", "idle", "w1:p2")]},
    }

    def run_herdr(
        argv: list[str], timeout: float, max_bytes: int | None = None
    ) -> subprocess.CompletedProcess[str]:
        herdr["calls"].append(list(argv))  # a FAKE: nothing is started
        if argv == ["session", "list", "--json"]:
            rows = [{"name": n, "running": True, "default": False} for n in herdr["sessions"]] + [
                {"name": "stopped", "running": False}
            ]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"sessions": rows}), "")
        session = argv[1]
        if (
            argv[2:] == ["agent", "list"]
            and session in herdr["sessions"]
            and herdr["sessions"][session] is not None
        ):
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"result": {"agents": herdr["sessions"][session]}}), ""
            )
        return subprocess.CompletedProcess(argv, 1, "", "no")

    monkeypatch.setattr(client, "run_herdr", run_herdr)
    monkeypatch.setattr(
        client, "check_herdr_program", lambda: "/usr/bin/herdr"
    )  # CL-651: the real check looks at this machine's herdr; the rule has its own tests
    puts: list[dict[str, Any]] = []
    with TestClient(app, base_url="http://localhost") as web:
        AgentKeys(app.state.chl.db).register("team-probe", KEY, scope="agent")

        class BridgeApi:
            def __init__(self, agent: str) -> None:
                self.agent = agent

            def request(
                self, method: str, path: str, body: Any = None, timeout: float = 30.0
            ) -> Any:
                puts.append({"method": method, "path": path, "agent": self.agent})
                got = web.request(
                    method,
                    path,
                    json=body,
                    headers={"authorization": f"Bearer {KEY}", "origin": settings.public_url},
                )
                if got.status_code >= 400:
                    raise client.CliError(f"HTTP {got.status_code}")
                return None

        monkeypatch.setattr(client, "Api", BridgeApi)
        yield {
            "probe": probe,
            "client": client,
            "web": web,
            "app": app,
            "herdr": herdr,
            "puts": puts,
            "capsys": capsys,
        }


def team(world: dict[str, Any]) -> dict[str, Any]:
    app = world["app"]
    app.dependency_overrides[current_principal] = lambda: ADMIN
    try:
        return world["web"].get("/api/team").json()
    finally:
        app.dependency_overrides.pop(current_principal, None)


def test_one_pass_reads_only_and_the_real_app_shows_blocked(world: dict[str, Any]) -> None:
    assert world["probe"].main() == 0
    assert world["herdr"]["calls"] == [
        ["session", "list", "--json"],
        ["--session", "main", "agent", "list"],
    ]  # reads only, the stopped session untouched
    assert world["puts"] == [{"method": "PUT", "path": "/api/team/snapshot", "agent": "team-probe"}]
    seen = {a["name"]: a["status"] for s in team(world)["sessions"] for a in s["agents"]}
    assert seen == {"postman": "blocked", "loop-lead": "idle"}
    out = world["capsys"].readouterr()
    assert out.out == "" and out.err == "" and KEY not in out.out + out.err  # silent on success


def test_a_herdr_that_must_not_be_run_stops_the_pass_before_any_call_with_exit_two(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = world["client"]

    def refuse() -> str:
        raise client.CliError("herdr is not run: /opt/x/herdr is writable by group or others", 3)

    monkeypatch.setattr(client, "check_herdr_program", refuse)  # CL-651
    assert world["probe"].main() == 2
    assert (
        world["herdr"]["calls"] == [] and world["puts"] == []
    )  # nothing was asked of herdr, nothing was sent
    assert (
        "team-probe: herdr is not run: /opt/x/herdr is writable by group or others"
        in world["capsys"].readouterr().err
    )


def test_a_session_that_does_not_answer_is_skipped_and_none_answering_is_exit_one_without_a_put(
    world: dict[str, Any],
) -> None:
    world["herdr"]["sessions"]["gone"] = None  # listed as running, but `agent list` fails
    assert world["probe"].main() == 0
    assert [s["name"] for s in team(world)["sessions"]] == ["main"]
    said = world["capsys"].readouterr().err
    assert (
        "herdr agent list failed for 1 session(s)" in said and "gone" not in said
    )  # CL-439: the count, never the person's own session name
    world["puts"].clear()
    world["herdr"]["sessions"] = {"a": None, "b": None}
    assert world["probe"].main() == 1 and world["puts"] == []
    assert "no herdr session answered" in world["capsys"].readouterr().err


def test_a_refused_snapshot_prints_the_clients_sentence_and_never_a_key(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "CHL_TEAM_SESSIONS", "main other"
    )  # named sessions: `session list` is not even asked
    world["client"].Api = lambda agent: type(
        "Refusing",
        (),
        {
            "request": lambda self, *a, **k: (_ for _ in ()).throw(
                world["client"].CliError("HTTP 403")
            )
        },
    )()
    assert world["probe"].main() == 1
    err = world["capsys"].readouterr().err
    assert "the snapshot was not accepted (HTTP 403)" in err and KEY not in err
    assert ["session", "list", "--json"] not in world["herdr"]["calls"]
    monkeypatch.setenv("CREWHUB_AGENT", "Bad Name!")
    assert world["probe"].main() == 2


def test_a_herdr_that_floods_or_hangs_costs_a_bounded_amount_of_bytes_and_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-295, in memory: no process, no pipe, no wait. A fake Popen, a fake selector and a fake `os.read` and clock stand in for herdr; `os.killpg` is a RECORDER (the real one is never called)."""
    import selectors
    import signal

    _, client = load_probe()
    state: dict[str, Any] = {"mode": "ok", "now": 0.0, "killed": [], "reads": 0}

    class Out:
        def fileno(self) -> int:
            return 99

        def close(self) -> None:
            pass

    class Proc:
        pid = 4242
        returncode = 0
        stdout = Out()

        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    class Sel:
        def __enter__(self) -> "Sel":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def register(self, *a: Any) -> None:
            pass

        def select(self, timeout: float | None = None) -> list[Any]:
            return [] if state["mode"] == "silent" else [("ready", selectors.EVENT_READ)]

    def read(fd: int, n: int) -> bytes:
        state["reads"] += 1
        state["now"] += 1.0  # every read costs a second of the fake clock
        if state["mode"] == "ok":
            return b'{"result":{"agents":[]}}' if state["reads"] == 1 else b""
        return b"x" * n  # flood / endless: stdout is ready for ever

    monkeypatch.setattr(client.subprocess, "Popen", Proc)
    monkeypatch.setattr(client.selectors, "DefaultSelector", Sel)
    monkeypatch.setattr(client.os, "read", read)
    monkeypatch.setattr(client.os, "killpg", lambda pgid, sig: state["killed"].append((pgid, sig)))
    monkeypatch.setattr(client.time, "monotonic", lambda: state["now"])
    assert client.herdr_agents("main", timeout=5.0, max_bytes=1024) == []
    assert state["killed"] == [(4242, signal.SIGKILL)]  # the group of the call is always cleaned up
    state.update(mode="flood", reads=0, killed=[])
    with pytest.raises(
        client.HerdrDown
    ):  # more than the cap is a failed call, never half an answer
        client.herdr_agents("main", timeout=60.0, max_bytes=3 * 65536)
    assert state["reads"] == 4 and state["killed"]  # stopped at the first read over the cap
    state.update(mode="endless", reads=0, now=0.0, killed=[])
    with pytest.raises(
        client.HerdrDown
    ):  # ready for ever, under the cap per read: the DEADLINE stops it
        client.herdr_agents("main", timeout=3.0, max_bytes=10**12)
    assert state["reads"] == 3 and state["killed"]  # checked before each read: no read after 3 s
    state.update(mode="silent", reads=0, now=0.0, killed=[])
    with pytest.raises(client.HerdrDown):  # a herdr that says nothing: the select times out
        client.herdr_agents("main", timeout=3.0, max_bytes=1024)
    assert state["reads"] == 0 and state["killed"]


def test_the_pass_reads_at_most_64_sessions_and_stops_at_its_deadline(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    probe, client = world["probe"], world["client"]
    asked: list[str] = []
    clock = {"now": 0.0}

    def agents(session: str, **bounds: Any) -> list[dict[str, Any]]:
        asked.append(session)
        assert (
            bounds["max_bytes"] == probe.HERDR_MAX_BYTES and bounds["timeout"] <= probe.HERDR_CALL_S
        )
        clock["now"] += 8.0  # a slow herdr
        return [entry("loop-lead", "idle")]

    monkeypatch.setattr(client, "herdr_agents", agents)
    monkeypatch.setattr(probe.time, "monotonic", lambda: clock["now"])
    monkeypatch.setenv("CHL_TEAM_SESSIONS", " ".join(f"s{i}" for i in range(70)))
    assert probe.main() == 0
    assert (
        asked
        == [
            "s0",
            "s1",
        ]
    )  # CL-781: the snapshot's reads stop at 10 s of the 18 s run: two 8 s calls, then the rest is left for the next pass
    assert "out of time" in world["capsys"].readouterr().err
    assert [p["path"] for p in world["puts"]] == [
        "/api/team/snapshot"
    ]  # what was read in time is sent
    clock["now"] = 0.0
    asked.clear()
    monkeypatch.setattr(client, "herdr_agents", lambda session, **b: asked.append(session) or [])
    assert probe.session_names(client, lambda: 5.0) == [
        f"s{i}" for i in range(64)
    ]  # cut BEFORE any session is queried
