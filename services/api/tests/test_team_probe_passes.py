"""CL-781: on a service install the team probe (`scripts/team-probe.py`) also sends the unsent-input pass (A) and the runtime pass (B), as the container road's bash probe does.

What a person sees: a draft left unsent in an idle lane's input box shows on the Team page (and notifies), and each lane's program, model, effort and permission mode
show as observed, now on a service install too; the snapshot is never delayed or lost for it, and a machine where herdr cannot read process info never wipes what
is known. In memory: `team-probe.py` is loaded by path with a FAKE client (`sys.modules["crewhub_client"]`, the hook at `load_client`): no herdr, no API, no key
file. The screens are real codex screens (`fixtures/codex-screens.json`, CL-754), judged by the REAL parser (`clients/crewhub_input.py`) with a fixed test key;
the bodies are validated by the SERVER's own request models."""

import importlib.util
import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.domain.runtime import RuntimeIn
from crewhub_loops.domain.team import InputsIn, SnapshotIn

ROOT = Path(__file__).resolve().parents[3]
SCREENS: dict[str, str] = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "codex-screens.json").read_text()
)["screens"]
KEY = b"k" * 32
SECRETS = "/fake/secrets"
CONVERSATION = "0f8fad5b-d9cb-469f-a165-70867728950e"
AGENTS: list[
    dict[str, Any]
] = [  # one session: a draft in an idle lane, an empty box in a done lane, a dialog in an idle lane, a working lane (never read for input)
    {
        "name": "draft-lane",
        "pane_id": "w1:p1",
        "agent_status": "idle",
        "workspace_id": "w1",
        "agent_session": {"value": CONVERSATION},
    },
    {"name": "empty-lane", "pane_id": "w1:p2", "agent_status": "done", "workspace_id": "w1"},
    {"name": "dialog-lane", "pane_id": "w1:p3", "agent_status": "idle", "workspace_id": "w1"},
    {"name": "busy-lane", "pane_id": "w1:p4", "agent_status": "working", "workspace_id": "w1"},
    {
        "name": "odd-lane",
        "pane_id": "w1:p5",
        "agent_status": "idle",
        "workspace_id": "w1",
    },  # Sol r2 P3: a draft holding a literal U+FFFD
]
REPLACEMENT = chr(0xFFFD)  # a valid UTF-8 character (EF BF BD) a person can have in a draft
ODD_SCREEN = SCREENS["03-wrapped-draft-176"].replace(
    "Please start", "Pl" + REPLACEMENT + "ase start", 1
)
SCREEN_OF = {
    "draft-lane": "03-wrapped-draft-176",
    "empty-lane": "01-empty-box",
    "dialog-lane": "00-trust-dialog",
    "odd-lane": "odd",
}
REGISTERED = {
    "agents": [
        {"id": "draft-lane", "herdrSession": "s1"},
        {"id": "busy-lane", "lane": {"session": "s1"}},
        {"id": "elsewhere", "herdrSession": "s2"},
    ]
}
PRIVATE_ARG = "--append-system-prompt=private words"  # an argument that must never leave the probe
PROCESSES = {  # each pane's foreground processes, as `pane process-info` gives them
    "w1:p1": [
        {"argv": ["/bin/zsh"]},
        {
            "argv": [
                "/usr/local/bin/claude",
                "--model",
                "claude-opus-5-5",
                "--effort",
                "high",
                "--dangerously-skip-permissions",
                PRIVATE_ARG,
            ]
        },
    ],
    "w1:p4": [
        {
            "argv": [
                "codex",
                "-m",
                "gpt-5.5",
                "-c",
                'model_reasoning_effort="xhigh"',
                "-m",
                "gpt-5.5",
            ]
        }
    ],  # the model twice: unknown, never a guess
}


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeClient(ModuleType):
    """What team-probe.py uses of clients/crewhub.py, recorded."""

    class CliError(Exception):
        def __init__(self, message: str, status: int | None = None) -> None:
            super().__init__(message)
            self.status = status

    class HerdrDown(Exception):  # noqa: N818 - the client's own name
        pass

    class Answer(Exception):  # noqa: N818 - the client's own name
        pass

    class ParserBroken(Exception):  # noqa: N818 - the client's own name
        pass

    def __init__(
        self, parser: ModuleType, case: str = "", clock: list[float] | None = None
    ) -> None:
        super().__init__("crewhub_client")
        self.parser, self.case, self.clock = parser, case, clock
        self.reads: list[list[str]] = []
        self.sent: list[tuple[str, str, Any]] = []
        self.keys: list[tuple[Path, int]] = []
        client = self

        class Api:
            def __init__(self, agent: str) -> None:
                assert agent == "team-probe"

            def request(self, method: str, path: str, body: Any, timeout: float) -> Any:
                assert 0 < timeout <= 10
                client.sent.append((method, path, body))
                if client.clock is not None and path == "/api/team/snapshot":
                    client.clock[0] += 17.5  # a slow snapshot PUT: the run's 18 s are nearly gone
                if client.case == "inputs refused" and path == "/api/team/inputs":
                    raise client.CliError("validation_error: refused", 422)
                if client.case == "runtime 409" and path == "/api/team/runtime":
                    raise client.CliError("owner_unavailable: no owner", 409)
                return None

            def get_stream(self, path: str, timeout: float, method: str) -> tuple[Any, Any]:
                assert 0 < timeout <= 10 and (method, path) == ("GET", "/api/agents")
                client.sent.append((method, path, None))
                roster = dict(REGISTERED)
                if (
                    client.case == "roster over 64 KiB"
                ):  # bash skips the pass above 65536 bytes (sh:308-313)
                    roster["agents"] = REGISTERED["agents"] + [
                        {"id": f"x{i:05d}"} for i in range(4000)
                    ]
                raw = json.dumps(roster).encode()
                return SimpleNamespace(close=lambda: None), SimpleNamespace(read=lambda n: raw[:n])

        self.Api = Api

    def check_herdr_program(self) -> str:
        return "/usr/bin/herdr"

    def herdr_agents(self, session: str, *, timeout: float, max_bytes: int) -> list[dict[str, Any]]:
        assert session == "s1"
        return [dict(a) for a in AGENTS]

    def run_herdr(
        self, argv: list[str], timeout: float, max_bytes: int
    ) -> subprocess.CompletedProcess[str]:
        self.reads.append(argv)
        if argv[2:4] == ["agent", "read"]:
            assert 0 < timeout <= 2 and max_bytes == self.parser.MAX_READ
            return subprocess.CompletedProcess(
                argv,
                0,
                ODD_SCREEN if SCREEN_OF[argv[4]] == "odd" else SCREENS[SCREEN_OF[argv[4]]],
                "",
            )
        assert (
            argv[2:5] == ["pane", "process-info", "--pane"]
            and 0 < timeout <= 0.6
            and max_bytes == 65536
        )
        if self.case == "no pane answers":
            return subprocess.CompletedProcess(
                argv, 1, "", ""
            )  # herdr cannot read process info on this machine
        info = {"pane_id": argv[5], "foreground_processes": PROCESSES.get(argv[5], [])}
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"result": {"process_info": info}}), ""
        )

    def input_module(self) -> ModuleType:
        return self.parser

    def secrets_dir(self) -> str:
        return SECRETS


def _run(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> int:
    def fixed_key(path: Path, mode: int) -> bytes:
        client.keys.append((path, mode))
        return KEY

    monkeypatch.setattr(client.parser, "load_key", fixed_key)
    monkeypatch.setitem(sys.modules, "crewhub_client", client)
    for name, value in {
        "CHL_TEAM_SESSIONS": "s1",
        "CHL_PROBE_SLOT": "0",
        "CREWHUB_AGENT": "team-probe",
    }.items():
        monkeypatch.setenv(name, value)
    for name in (
        "CHL_PROBE_INPUTS",
        "CHL_PROBE_INPUT_BATCH",
        "CHL_PROBE_INPUT_BUDGET_S",
        "CHL_PROBE_SLOT_S",
        "CHL_PROBE_RUNTIME",
        "CHL_PROBE_RUNTIME_BATCH",
        "CHL_PROBE_RUNTIME_BUDGET_S",
    ):
        monkeypatch.delenv(name, raising=False)
    probe = _load("team_probe_under_test", ROOT / "scripts" / "team-probe.py")
    if client.clock is not None:
        clock = client.clock
        monkeypatch.setattr(
            probe, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: 0.0)
        )
    return int(probe.main())


@pytest.fixture
def parser() -> ModuleType:
    return _load("crewhub_input_for_probe", ROOT / "clients" / "crewhub_input.py")


def test_a_service_install_sends_the_snapshot_the_unsent_input_and_the_runtime(
    monkeypatch: pytest.MonkeyPatch, parser: ModuleType
) -> None:
    client = FakeClient(parser)
    assert _run(monkeypatch, client) == 0
    # the API counts an input lane only in the CURRENT snapshot: the snapshot goes first; the runtime pass asks which lanes are registered
    assert [(m, p) for m, p, _ in client.sent] == [
        ("PUT", "/api/team/snapshot"),
        ("PUT", "/api/team/inputs"),
        ("GET", "/api/agents"),
        ("PUT", "/api/team/runtime"),
    ]
    SnapshotIn.model_validate(client.sent[0][2])
    inputs = InputsIn.model_validate(client.sent[1][2])
    runtime = RuntimeIn.model_validate(client.sent[3][2])
    # every idle/done lane's screen read once, exactly as the bash probe reads it (sh:273); then the registered lanes' process info (sh:351)
    assert client.reads == [
        *(
            [
                "--session",
                "s1",
                "agent",
                "read",
                lane,
                "--source",
                "visible",
                "--format",
                "ansi",
                "--lines",
                "12",
            ]
            for lane in ("dialog-lane", "draft-lane", "empty-lane", "odd-lane")
        ),
        *(
            ["--session", "s1", "pane", "process-info", "--pane", pane]
            for pane in ("w1:p4", "w1:p1")
        ),
    ]
    # A: only the drafts are reported: ids, a hash and the length; the empty box and the dialog are not. A draft holding a literal U+FFFD is a draft (as in bash)
    assert [(i.session, i.name, i.pane, i.status, i.state, i.length) for i in inputs.inputs] == [
        ("s1", "draft-lane", "w1:p1", "idle", "typed", 176),
        ("s1", "odd-lane", "w1:p5", "idle", "typed", 176),
    ]
    assert inputs.inputs[0].hash == parser.input_state(SCREENS["03-wrapped-draft-176"], KEY).hash
    assert (
        inputs.inputs[1].hash == parser.input_state(ODD_SCREEN, KEY).hash != inputs.inputs[0].hash
    )
    # B: the allowlisted values per registered lane; a flag given twice is unknown; an unregistered lane is not reported
    assert [lane.model_dump(by_alias=True) for lane in runtime.lanes] == [
        {
            "session": "s1",
            "name": "busy-lane",
            "kind": "codex",
            "model": None,
            "effort": "xhigh",
            "account": None,
            "permissionMode": None,
            "sessionId": None,
            "pane": "w1:p4",
        },
        {
            "session": "s1",
            "name": "draft-lane",
            "kind": "claude",
            "model": "claude-opus-5-5",
            "effort": "high",
            "account": None,
            "permissionMode": "bypassPermissions",
            "sessionId": CONVERSATION,
            "pane": "w1:p1",
        },
    ]
    # the text, the argv and the paths never leave the probe
    sent = json.dumps([body for _, _, body in client.sent])
    assert (
        "ticket CL-9001" not in sent
        and "private words" not in sent
        and "/usr/local/bin" not in sent
    )
    # the hash key is the install's own: the secrets folder, 0400
    assert client.keys == [(Path(SECRETS) / "probe-input.key", 0o400)]


@pytest.mark.parametrize(
    "case",
    ["inputs refused", "no time left", "no pane answers", "runtime 409", "roster over 64 KiB"],
)
def test_a_later_pass_never_costs_the_snapshot_and_never_wipes_what_is_known(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    parser: ModuleType,
    case: str,
) -> None:
    client = FakeClient(parser, case, clock=[100.0] if case == "no time left" else None)
    assert _run(monkeypatch, client) == 0  # the snapshot was taken: the exit is the snapshot's
    err = capsys.readouterr().err.strip().splitlines()
    paths = [p for _, p, _ in client.sent]
    if case == "inputs refused":
        assert paths == [
            "/api/team/snapshot",
            "/api/team/inputs",
            "/api/agents",
            "/api/team/runtime",
        ]  # the runtime pass still runs
        assert err == [
            "team-probe: the input pass failed: the inputs were not accepted (validation_error: refused) (the snapshot was sent)"
        ]
    elif case == "no time left":
        assert (
            paths == ["/api/team/snapshot"] and client.reads == []
        )  # under 1 s left of the 18: nothing more is read
        assert err == [
            "team-probe: no time left for the input pass (the snapshot was sent)",
            "team-probe: no time left for the runtime pass (the snapshot was sent)",
        ]
    elif case == "no pane answers":
        assert (
            paths == ["/api/team/snapshot", "/api/team/inputs", "/api/agents"] and err == []
        )  # no process info at all: no rows of nulls overwrite what is known
    elif (
        case == "roster over 64 KiB"
    ):  # as bash: no runtime observations from an answer over the cap, said once
        assert paths == ["/api/team/snapshot", "/api/team/inputs", "/api/agents"]
        assert err == [
            "team-probe: the runtime pass failed: the agents answer is over 64 KiB (the snapshot was sent)"
        ]
    else:
        assert (
            paths[-1] == "/api/team/runtime" and err == []
        )  # no owner who is an enabled admin yet: expected, silent


def test_an_api_that_keeps_refusing_never_holds_the_run_past_its_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sol r1 (CL-781): the REAL client's `Api` retries a missing or refusing socket on its own for up to 20 s, and its socket timeout holds per blocking call.
    `api_call` bounds both by the run's deadline. (1) A fake socket that keeps refusing, on a fake clock the client's wait and the probe share: the client
    tries again, and stops AT the deadline (5 s here), not at its own 20 s. (2) A call that blocks inside the request is stopped by the alarm: on a fake timer and
    fake signal handling (Sol r2 P2: no real waiting), the timer is armed for the time left, its handler raises OutOfTime, then both are put back. Nothing real is reached: the connection is a fake, the key a made-up value."""
    from test_team_probe_py import load_probe

    probe, client = load_probe()
    monkeypatch.setenv("CREWHUB_SOCKET", "/fake/run/api.sock")
    monkeypatch.delenv("CREWHUB_LOOPBACK_PORT", raising=False)
    monkeypatch.delenv("CREWHUB_SOCKET_WAIT_S", raising=False)
    api = client.Api("team-probe", bearer=lambda: "chl_" + "T" * 43)

    # (2) the alarm, on a FAKE timer (no real sleep, no real signal): api_call arms ONE ITIMER_REAL for the time left with a handler that raises OutOfTime;
    # the request blocks and the timer fires; afterwards the timer is disarmed and the previous handler is back
    armed: list[tuple[int, float]] = []
    handlers: dict[int, Any] = {signal.SIGALRM: "previous"}

    def fake_signal(sig: int, handler: Any) -> Any:
        old, handlers[sig] = handlers[sig], handler
        return old

    fake = SimpleNamespace(
        SIGALRM=signal.SIGALRM,
        ITIMER_REAL=signal.ITIMER_REAL,
        signal=fake_signal,
        setitimer=lambda which, s: armed.append((which, s)),
    )
    monkeypatch.setattr(probe, "signal", fake)

    class Stuck:
        _wait_until: float | None = None

        def request(self, *_args: Any) -> None:
            handlers[signal.SIGALRM](
                signal.SIGALRM, None
            )  # the timer fires while the request blocks

    with pytest.raises(probe.OutOfTime):
        probe.api_call(Stuck(), "PUT", "/api/team/inputs", {}, time.monotonic() + 3.0)
    assert (
        armed[0][0] == signal.ITIMER_REAL
        and 2.5 < armed[0][1] <= 3.0
        and armed[1:] == [(signal.ITIMER_REAL, 0)]
    )
    assert handlers[signal.SIGALRM] == "previous"
    monkeypatch.setattr(
        probe, "signal", signal
    )  # the real module again for part (1), where no alarm can fire (a fake clock, nothing blocks)

    # (1) the client's own socket wait: a socket that keeps refusing, on one fake clock
    clock = [0.0]
    tries: list[float] = []

    class Refusing:
        def request(self, *_args: Any, **_kwargs: Any) -> None:
            tries.append(clock[0])
            raise ConnectionRefusedError

        def close(self) -> None:
            pass

    monkeypatch.setattr(client, "api_connection", lambda timeout: Refusing())
    monkeypatch.setattr(client, "_now", lambda: clock[0])
    monkeypatch.setattr(client, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(
        probe, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: 0.0)
    )
    with pytest.raises(client.ApiUnreachable):
        probe.api_call(api, "PUT", "/api/team/inputs", {}, 5.0)
    assert (
        len(tries) > 1 and clock[0] <= 5.0
    )  # it did wait for the socket, and stopped at the run's deadline
    assert api._wait_until is None  # the client's own wait deadline is put back after the call
