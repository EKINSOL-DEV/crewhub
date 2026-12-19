"""CL-544 (in memory: fake herdr, fake process facts, no tool): a host watch that is handed a request whose lead already sits in a pane FINISHES its own half-started start (the trust step by the same proof, the proof, ONE answer)
instead of answering `name_taken`; a pane of another request, or with no marker, stays `name_taken`; a stop that is asked while a start is in flight waits for it (the drain) and takes up no new request; and the request id the
server sends is the one the runner puts into the pane and reads back."""

import argparse
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.contracts.lead_starts import HostLeadLane, HostLeadStart, HostLeadStartsResponse
from test_pane_channel import FakeFS
from test_start_proof import Harness

REQUEST = "ls_274AVEB8FWVA"
OTHER = "ls_00000000000B"
PANE = "w1C:p1"


class Run(Harness):
    """A start of the host-watch road (`lead_start`) with a request id. `agent start` puts the agent into the herdr list AND its program into an in-memory /proc (`FakeFS`, the real process proof of the terminal view reads it):
    what the first run typed and made (the exports, `--env` on the pane's create) is the program's environment."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp, monkeypatch, "boing")
        self.typed_env: dict[str, str] = {}
        self.trusts: list[str] = []
        self.fs = FakeFS()
        self.fs.files["/opt/claude/claude"] = b"\x7fELF"
        self.foreground: dict[
            str, int | None
        ] = {}  # the pid herdr says is alone in the foreground of a pane
        self.panes: list[dict[str, Any]] = []  # `pane list`
        self.infos: dict[str, dict[str, Any]] = {}  # `pane process-info` per pane
        self.shells: dict[
            int, Any
        ] = {}  # the process reader for a bare shell: a dict, None, or a list (one per read)
        real, read = self.cli.pane_process_proven, self.cli.read_process
        monkeypatch.setattr(
            self.cli,
            "pane_process_proven",
            lambda s, p, a, k: real(s, p, a, k, foreground=lambda *_: self.foreground.get(p), read=lambda n: read(n, fs=self.fs), which=lambda _k: "/usr/local/bin/claude", uid=lambda: 1000, fs=self.fs, darwin=False),
        )  # fmt: skip
        monkeypatch.setattr(self.cli, "read_process", lambda pid, fs=None: self.shell(pid))

    def shell(self, pid: int) -> dict[str, Any] | None:
        got = self.shells.get(pid)
        return got.pop(0) if isinstance(got, list) else got

    def install(
        self,
        pane: str,
        env: dict[str, str] | None = None,
        exe: str = "/opt/claude/claude",
        cwd: str | None = None,
        pid: int = 4242,
    ) -> None:
        """The program of a pane: its start environment is the exports typed and the marker made at the create, plus what the test adds."""
        merged = {**self.typed_env, "CREWHUB_AGENT": "boing", **(env or {})}
        self.fs.add(pid, exe, ["claude"], merged, cwd=cwd or str(Path.home()))
        self.foreground[pane] = pid

    def herdr(self, session: str, args: list[str], timeout: float = 30.0) -> Any:
        if args[:2] == ["pane", "list"]:
            self.calls.append(args)
            return {"result": {"panes": self.panes}}
        if args[:2] == ["pane", "process-info"]:
            self.calls.append(args)
            return {"result": {"process_info": self.infos[args[-1]]}}
        for marker in re.findall(
            r"CREWHUB_START_REQUEST=(ls_\w+)", " ".join(args)
        ):  # `--env` on a create: the shell's start environment
            self.typed_env["CREWHUB_START_REQUEST"] = marker
        if args[:2] == ["pane", "run"]:
            for name, value in re.findall(r"\b([A-Z_]+)=([^\s&]+)", args[-1]):
                self.typed_env[name] = value.strip("'\"")  # the exports the shell took
        if args[:2] == ["agent", "start"]:
            pane = args[args.index("--pane") + 1]
            self.agents.append({"name": args[2], "pane_id": pane})
            self.install(pane)
        return super().herdr(session, args, timeout)

    def begin(
        self, request: str | None = REQUEST, trust: Any = None, proof: Any = lambda: True
    ) -> tuple[str, str, dict[str, Any]]:
        args = argparse.Namespace(
            name="boing", kind="claude", model="opus", effort="medium", session="s1", pane=None, where="space", cwd=str(Path.home()), worker=False, message=None, ticket=None, allow_bare_folder=True,
            claude_config_dir=None, lead_start=True, proof=proof, never_make_key=False, first_message_extra=None, env_in_pane=False, request_id=request,
            extra_env=[("CREWHUB_START_REQUEST", request)] if request else [], trust_step=trust,
        )  # fmt: skip
        try:
            return self.cli.agent_start(args)
        except self.cli.Answer as stopped:
            return stopped.word, stopped.detail, {}

    def launches(self) -> list[list[str]]:
        return [
            c
            for c in self.calls
            if c[:2]
            in (
                ["pane", "run"],
                ["agent", "start"],
                ["workspace", "create"],
                ["pane", "split"],
                ["tab", "create"],
            )
        ]


def trust_step(run: Run) -> Any:
    def step(_session: str, pane: str) -> str:
        run.trusts.append(pane)
        return "answered"

    return step


@pytest.mark.usefixtures("private_home")  # CL-836: the lead's folder is the home, which must exist
def test_a_retry_of_the_same_request_finishes_its_own_half_started_start_and_every_other_pane_is_name_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the first run: the pane opens (the marker on its create), the shell takes the exports, claude starts, and the runner DIES before the trust dialog is answered
    first = Run(tmp_path / "a", monkeypatch)

    def killed(_session: str, _pane: str) -> str:
        raise SystemExit("the restart killed the runner")

    with pytest.raises(SystemExit):
        first.begin(trust=killed)
    pane = first.agents[0]["pane_id"]
    assert (
        first.typed_env["CREWHUB_START_REQUEST"] == REQUEST and first.agents[0]["name"] == "boing"
    )
    # the restarted watch is handed the SAME request: the pane's program passes the terminal view's FULL process proof and carries this request's marker and folder: it goes on (trust step, proof), nothing new is made
    second = Run(tmp_path / "b", monkeypatch)
    second.agents, second.typed_env, second.reply = list(first.agents), dict(first.typed_env), True
    second.install(pane)
    word, detail, facts = second.begin(trust=trust_step(second))
    assert word == "ok", detail
    assert second.trusts == [pane] and facts["pane"] == pane
    assert second.launches() == []  # no pane, no export line, no `agent start`
    assert second.typed()  # the proof line IS typed, and only after the proof of the process
    # everything else is name_taken and NOTHING reaches the pane (no prompt, no key, no trust step): another request's marker, no marker, another lead, another folder, no request id, and a program that FAILS the full proof
    marked = {"CREWHUB_START_REQUEST": REQUEST}
    for label, env, kw, request in (
        ("another request", {"CREWHUB_START_REQUEST": OTHER}, {}, REQUEST),
        ("no marker", {"CREWHUB_START_REQUEST": ""}, {}, REQUEST),
        ("another lead", {**marked, "CREWHUB_AGENT": "someone"}, {}, REQUEST),
        ("another folder", marked, {"cwd": "/elsewhere"}, REQUEST),
        ("no request id", marked, {}, None),
        (
            "not the lane's program",
            marked,
            {"exe": "/usr/bin/vim"},
            REQUEST,
        ),  # the marker is right, the program is a text editor
        (
            "two foreground members",
            marked,
            {"fg": None},
            REQUEST,
        ),  # herdr does not name exactly one
    ):
        other = Run(tmp_path / label.replace(" ", "-"), monkeypatch)
        other.agents = [{"name": "boing", "pane_id": PANE}]
        other.install(PANE, env, **{k: v for k, v in kw.items() if k in ("exe", "cwd")})
        if "fg" in kw:
            other.foreground[PANE] = kw["fg"]
        word, detail, _ = other.begin(request=request, trust=trust_step(other))
        assert (
            word == "name_taken"
            and not other.trusts
            and other.launches() == []
            and not other.typed()
        ), label
    unreadable = Run(tmp_path / "unreadable", monkeypatch)
    unreadable.agents = [
        {"name": "boing", "pane_id": PANE}
    ]  # nothing is installed: the program cannot be read
    assert unreadable.begin(trust=trust_step(unreadable))[0] == "name_taken"


def orphan(
    run: Run,
    pane: str = "w9:p1",
    shell: int = 700,
    env: Any = "mine",
    foreground: list[int] | None = None,
    agent: str | None = None,
    uid: int | None = None,
) -> None:
    """A pane an earlier try of the request left: listed, its shell's own pid and what it runs, the shell's START environment."""
    run.panes.append({"pane_id": pane, **({"agent": agent} if agent else {})})
    run.infos[pane] = {
        "shell_pid": shell,
        "foreground_processes": [{"pid": p} for p in (foreground or [shell])],
    }
    pairs = [("CREWHUB_START_REQUEST", REQUEST)] if env == "mine" else env
    run.shells[shell] = (
        None
        if pairs is None
        else {"uid": os.getuid() if uid is None else uid, "start": "0123abcd:777", "env": pairs}
    )


@pytest.mark.usefixtures("private_home")  # CL-836: the lead's folder is the home, which must exist
def test_a_bare_shell_pane_of_this_request_is_named_in_a_true_sentence_and_nothing_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-544: the cleanup of such a pane is its own ticket (CL-553): the retry only says where it is."""
    # The harness creates real folders: match their owner in the fake process facts,
    # rather than changing the OS identity used by the real folder safety checks.
    uid = os.getuid()
    run = Run(tmp_path / "o", monkeypatch)
    orphan(run)
    word, detail, facts = run.begin(trust=trust_step(run))
    assert (
        word == "name_taken"
        and detail == "a pane of this start is left open (w9:p1): close it, then start again"
        and facts["pane"] == "w9:p1"
    )
    assert [
        c for c in run.calls if c[:2] == ["pane", "close"]
    ] == []  # NOTHING is closed, by id or by name
    assert (
        run.launches() == [] and not run.typed() and not run.trusts
    )  # and nothing new is made or typed
    two = Run(tmp_path / "two", monkeypatch)
    orphan(two)
    orphan(two, pane="w9:p2", shell=701)
    assert "(w9:p1 (and 1 more))" in two.begin(trust=trust_step(two))[1]
    changed = Run(
        tmp_path / "changed", monkeypatch
    )  # the shell is read twice: a process that is not the same one (another start time) is not named
    orphan(changed)
    changed.shells[700] = [
        {"uid": uid, "start": "0123abcd:777", "env": [("CREWHUB_START_REQUEST", REQUEST)]},
        {"uid": uid, "start": "0123abcd:999", "env": [("CREWHUB_START_REQUEST", REQUEST)]},
    ]
    assert "left open" not in changed.begin(trust=trust_step(changed))[1]
    # nothing else is named, and a start with no such pane goes on as before (a fresh pane is made); never anything closed: another request's marker, no marker, a program running in the pane (the resume road), an agent registered there, another user's process, an unreadable shell, no request id
    for label, kwargs, request in (
        ("another request", {"env": [("CREWHUB_START_REQUEST", OTHER)]}, REQUEST),
        ("no marker", {"env": [("HOME", "/h")]}, REQUEST),
        ("a program runs", {"foreground": [701]}, REQUEST),
        ("an agent is there", {"agent": "claude"}, REQUEST),
        ("another user", {"uid": uid + 1}, REQUEST),
        ("unreadable", {"env": None}, REQUEST),
        ("no request id", {}, None),
    ):
        other = Run(tmp_path / label.replace(" ", "-"), monkeypatch)
        orphan(other, **kwargs)
        word, detail, _ = other.begin(request=request, trust=trust_step(other))
        assert (
            "left open" not in detail
            and [c for c in other.calls if c[:2] == ["pane", "close"]] == []
        ), label


def test_a_stop_in_flight_is_logged_once_the_drained_start_is_told_and_no_new_request_or_task_is_taken(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from test_start_proof import load_crewhub

    cli = load_crewhub()
    cli.START_DRAIN.stop.clear()
    log: list[str] = []
    answered: list[str] = []

    class Api:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            if method == "GET":
                return {
                    "requests": [
                        {"id": REQUEST, "agent": "boing", "lane": {"kind": "codex"}},
                        {"id": OTHER, "agent": "other", "lane": {"kind": "codex"}},
                    ]
                }
            answered.append(path.rsplit("/", 2)[-2])
            log.append("answer posted")
            return {}

    def start(name: str, lane: dict[str, Any], proof: Any) -> tuple[str, str | None]:
        log.append(f"start {name}")
        cli.START_DRAIN.request_stop()  # systemd's SIGTERM arrives in the middle of the start
        cli.START_DRAIN.request_stop()  # a second signal says nothing more
        log.append(f"in flight: {cli.START_DRAIN.in_flight}")
        return "ok", None

    asked: list[str] = []
    assert (
        cli.watch_once(Api(), start, tasks=lambda _api: asked.append("tasks") or 0) == 1
    )  # ONE request is started and answered; the second is not taken up, and NO host task is asked for
    assert (
        log == ["start boing", "in flight: 1", "answer posted"]
        and answered == [REQUEST]
        and asked == []
    )
    assert cli.START_DRAIN.in_flight == 0
    lines = [
        line
        for line in capsys.readouterr().err.splitlines()
        if "draining" in line or "drained" in line
    ]
    assert lines == [
        "crewhub host watch: draining: start of boing in flight",
        "crewhub host watch: drained: boing ok",
    ]
    # between two host tasks of one pass the stop flag is checked: the task in hand is answered, the next is not run
    ran: list[str] = []

    class TaskApi:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            return (
                {
                    "tasks": [
                        {"id": "ht_00000000000A", "task": "x", "values": {}},
                        {"id": "ht_00000000000B", "task": "x", "values": {}},
                    ]
                }
                if method == "GET"
                else {}
            )

    def run(task: Any, values: Any) -> tuple[str, Any]:
        ran.append("a task")
        cli.START_DRAIN.request_stop()
        return "failed", None

    cli.START_DRAIN.stop.clear()
    assert cli.answer_tasks(TaskApi(), run) == 1 and ran == ["a task"]
    args = argparse.Namespace(once=False, interval=1.0)
    assert (
        cli.host_watch_loop(Api(), args, 1.0, 1.0, None) == cli.EXIT_OK
    )  # the loop ends by itself once nothing is in flight; it never sleeps through a stop
    # CL-768: the stop timeout above the runner's longest deadline was pinned on the hand-installed unit (infra/user), which is gone; the
    # service's own host-watch job has none yet (a follow-up: `crewhub service stop` waits 120 s for systemctl), so no unit is read here.
    cli.START_DRAIN.stop.clear()


def test_contract_the_servers_real_lane_and_request_reach_the_runner_unchanged_and_the_id_is_the_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The server's real response model, built WITH its `HostLeadLane` (project root and account fields included), serialized and passed UNCHANGED into the host's watch: every key of the lane is one the runner knows (an unknown key
    would refuse the whole start), the request's `id` reaches the runner's spec, passes `check_spec` and is the value the real `LaneRealIO.start` exports. A renamed key fails."""
    from test_start_proof import load_crewhub

    cli = load_crewhub()
    cli.START_DRAIN.stop.clear()
    monkeypatch.setenv(
        "HOME", str(tmp_path)
    )  # a throwaway home whose project folder exists (CL-530: a folder that is not there is refused)
    (tmp_path / "proj").mkdir()
    home = str(Path.home())
    lane = HostLeadLane(
        session="s",
        kind="claude",
        model="opus",
        effort="medium",
        cwd=f"{home}/proj",
        where="space",
        claude_config_dir=None,
        account_id=1,
        project_root=f"{home}/proj",
    )
    served = HostLeadStartsResponse(
        requests=[
            HostLeadStart(id=REQUEST, agent="boing", last_seen_at=None, lane=lane, first_key=False)
        ]
    ).dump()  # exactly what the route sends
    assert {"projectRoot", "accountId", "where", "claudeConfigDir"} <= set(
        served["requests"][0]["lane"]
    )
    seen: list[Any] = []
    monkeypatch.setattr(
        cli, "load_lane_config", lambda: SimpleNamespace(secrets_dir=None, accounts={1: None})
    )  # the runner's own check judges the request before a key: it needs the accounts
    monkeypatch.setattr(
        cli,
        "lane_start_for_request",
        lambda name, lane_, proof, config, request_id=None: (
            seen.append((name, lane_, request_id)) or ("ok", None)
        ),
    )

    class Api:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            return served if method == "GET" else {}

    assert cli.watch_once(Api()) == 1
    name, got, request = seen[0]
    assert (name, request) == ("boing", REQUEST) and got == served["requests"][0][
        "lane"
    ]  # the lane crossed unchanged
    spec = cli.lane_spec_of(name, got, request)
    lane_module = cli.lane_module()
    checked = lane_module.check_spec(
        spec, SimpleNamespace(accounts={1: None}), Path.home()
    )  # no unknown key: the runner takes the whole lane
    assert (
        checked["request"] == REQUEST
        and checked["project_root"] == f"{home}/proj"
        and checked["account"] == 1
    )
    with pytest.raises(lane_module.LaneError):
        lane_module.check_spec(
            {**spec, "request": "not-a-request"}, SimpleNamespace(accounts={1: None}), Path.home()
        )
    captured: dict[str, Any] = {}

    def fake_start(
        lead: str, lane_row: dict[str, Any], proof: Any, **kw: Any
    ) -> tuple[str, str | None]:
        captured.update(kw["extras"])
        kw["result"].word, kw["result"].detail, kw["result"].facts = "ok", "", {}
        return "ok", None

    monkeypatch.setattr(cli, "start_lead", fake_start)
    config = SimpleNamespace(
        accounts={1: None},
        permission_mode=None,
        secrets_dir=None,
        socket=None,
        program_dirs=[],
        env_default={},
        env_lead={},
    )
    cli.LaneRealIO(None, 30.0).start(checked, config, False)
    assert ("CREWHUB_START_REQUEST", REQUEST) in captured["extra_env"] and captured[
        "request_id"
    ] == REQUEST
    assert set(captured) <= {
        f.name for f in cli.dataclasses.fields(cli.StartSpec)
    }  # CL-592.7 (D): the runner's extras keys are spec fields
