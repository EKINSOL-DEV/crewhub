"""CL-786, in memory (the coordinator's choice A): an opencode start puts crewhub's gate file first on the
pane's PATH; when herdr types `opencode ...` the gate reads opencode's agents (`opencode debug config`) in the
pane's own environment and folder, sets OPENCODE_CONFIG_CONTENT to the deny for exactly those agents (an
inherited value never counts), checks each (`opencode debug agent`, case s2: a later "*" allow) and only then
execs opencode with that same environment; fail closed. No opencode runs: a fake `subprocess.run` answers
with outputs recorded from opencode 1.18.31 (offline lab, cl786-build), a fake `os.execve` takes the exec."""

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from test_lane_program_dir_opencode_pane import folder_with, start
from test_lane_program_dir_start import chain
from test_start_by_pane import refusal
from test_start_proof import Harness

DENY_LAST = [
    {"permission": "*", "action": "allow", "pattern": "*"},
    {"permission": "question", "action": "deny", "pattern": "*"},
    {"permission": "question", "action": "allow", "pattern": "*"},
    {"permission": "question", "action": "deny", "pattern": "*"},
]
S2 = [
    *DENY_LAST,
    {"permission": "*", "action": "allow", "pattern": "*"},
]  # "*" allow after the deny
INHERITED = '{"agent":{"sneak":{"permission":{"question":"allow"}}}}'
REAL = "/opt/oc/opencode"


class ExecCalledError(Exception):
    """The fake `os.execve`: this process would now BE opencode."""


class FakeOpencode:
    """`opencode debug config` / `debug agent <name>` as recorded; every call is kept (argv, cwd, env)."""

    def __init__(self, agents: dict[str, Any], rules: dict[str, list[dict[str, str]]]) -> None:
        self.agents, self.rules = agents, rules
        self.calls: list[tuple[list[str], str, dict[str, str]]] = []
        self.fail: str | None = None

    def run(self, argv: list[str], *, cwd: str, env: dict[str, str], **_k: Any) -> Any:
        self.calls.append((argv, cwd, dict(env)))
        out: Any
        if self.fail == "timeout":
            raise subprocess.TimeoutExpired(argv, 5)
        if self.fail == "exit":
            return subprocess.CompletedProcess(argv, 1, b"", b"Agent ghost not found\n")
        if argv[1:3] == ["debug", "config"]:
            out = {"agent": self.agents, "permission": {"question": "deny"}}
        else:
            name = argv[3]
            named = "OPENCODE_CONFIG_CONTENT" in env
            question = self.rules[name][-1]["action"] != "deny" or not named
            out = {
                "name": name,
                "permission": self.rules[name] if named else S2,
                "tools": {"question": question},
            }
            if self.fail == "shape":
                out.pop("tools")
            if (
                self.fail == "tools"
            ):  # the rules end in a deny, opencode's own map still offers the tool
                out["permission"], out["tools"] = DENY_LAST, {"question": True}
            if self.fail == "rules":  # the map says off, a "*" allow comes last
                out["permission"], out["tools"] = S2, {"question": False}
            if self.fail == "pattern":  # the last deny covers one pattern only
                out["permission"] = [
                    *DENY_LAST,
                    {"permission": "question", "action": "deny", "pattern": "x"},
                ]
                out["tools"] = {"question": False}
        body = b"not json {" if self.fail == "garbage" else json.dumps(out).encode()
        return subprocess.CompletedProcess(argv, 0, body, b"")


def pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeOpencode
) -> tuple[Any, list[Any]]:
    """The gate as the pane runs it: in the pane's folder, with an inherited OPENCODE_CONFIG_CONTENT."""
    lead = Harness(tmp_path / "h", monkeypatch, "boing", kind="opencode")
    cli: Any = lead.cli
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", INHERITED)
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", "/the/lanes/folder")
    monkeypatch.setattr(cli.subprocess, "run", fake.run)
    execs: list[Any] = []

    def execve(path: str, argv: list[str], env: dict[str, str]) -> None:
        execs.append((path, argv, env))
        raise ExecCalledError

    monkeypatch.setattr(cli.os, "execve", execve)
    return cli, execs


def test_the_gate_runs_opencode_with_exactly_the_environment_it_checked_never_an_inherited_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = FakeOpencode({}, {})
    cli, execs = pane(tmp_path / "clean", monkeypatch, clean)
    with pytest.raises(ExecCalledError):
        cli.main(["opencode-gate", REAL, "--model", "m"])  # what the gate file runs: no key, no API
    ((path, argv, env),) = execs
    assert (path, argv) == (REAL, ["opencode", "--model", "m"])
    assert (
        "OPENCODE_CONFIG_CONTENT" not in env
    )  # the inherited value was taken out, not passed through unseen
    assert env["OPENCODE_PERMISSION"] == '{"question":"deny"}'
    ((probe, cwd, seen),) = clean.calls
    assert (
        probe == [REAL, "debug", "config"] and cwd == os.getcwd() and seen == env
    )  # what was read is what runs
    assert seen["OPENCODE_CONFIG_DIR"] == "/the/lanes/folder"  # the pane's own environment
    named = FakeOpencode({"build": {}, "helper": {}}, {"build": DENY_LAST, "helper": DENY_LAST})
    cli, execs = pane(tmp_path / "named", monkeypatch, named)
    with pytest.raises(ExecCalledError):
        cli.opencode_gate([REAL, "--model", "m"])
    content = '{"agent":{"build":{"permission":{"question":"deny"}},"helper":{"permission":{"question":"deny"}}}}'
    assert execs[0][2]["OPENCODE_CONFIG_CONTENT"] == content  # set over the inherited one
    assert [c[0][1:] for c in named.calls] == [
        ["debug", "config"],
        ["debug", "agent", "build"],
        ["debug", "agent", "helper"],
    ]
    assert "OPENCODE_CONFIG_CONTENT" not in named.calls[0][2]
    assert all(
        c[2] == execs[0][2] for c in named.calls[1:]
    )  # each agent checked with the very environment opencode gets


@pytest.mark.parametrize(
    ("fail", "said"),
    [
        (
            None,
            "opencode agent build (from opencode's settings) allows the question tool or all tools",
        ),
        ("exit", "failed (exit 1: Agent ghost not found)"),
        ("timeout", "did not answer within 5 s"),
        ("garbage", "not the JSON this check reads"),
        ("shape", "an agent this check does not know"),
        ("tools", "opencode agent build (from opencode's settings) allows"),
        ("rules", "opencode agent build (from opencode's settings) allows"),
        ("pattern", "opencode agent build (from opencode's settings) allows"),
    ],
)
def test_what_cannot_be_denied_or_read_never_starts_opencode_and_the_doctor_says_the_same(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fail: str | None,
    said: str,
) -> None:
    fake = FakeOpencode({"build": {}}, {"build": S2})  # case s2: a "*" allow after the deny
    fake.fail = fail
    cli, execs = pane(tmp_path, monkeypatch, fake)
    assert cli.opencode_gate([REAL, "--model", "m"]) == 1 and execs == []  # the pane's shell stays
    line = capsys.readouterr().err
    assert (
        line.startswith("crewhub: opencode was not started: ")
        and said in line
        and line.count("\n") == 1
    )
    monkeypatch.setattr(cli, "host_program", lambda _kind: REAL)
    look = cli._look_opencode_agents(str(tmp_path), None)
    assert (
        look.answer == "folder_untrusted"
        and said in look.detail
        and "THIS shell's environment" in look.detail
    )


def test_the_gate_never_runs_itself_and_an_exec_that_fails_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeOpencode({}, {})
    cli, _execs = pane(tmp_path, monkeypatch, fake)
    assert (
        cli.opencode_gate(["/home/x/.config/crewhub-loops/opencode-gate/opencode"]) == 1
        and fake.calls == []
    )
    assert "crewhub's own gate" in capsys.readouterr().err

    def gone(*_a: Any) -> None:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(cli.os, "execve", gone)
    assert cli.opencode_gate([REAL]) == 1
    assert "could not be run (No such file or directory)" in capsys.readouterr().err


def test_an_opencode_start_puts_the_gate_first_and_says_when_the_gate_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder_with(tmp_path, monkeypatch)
    lead = Harness(tmp_path / "a", monkeypatch, "boing", kind="opencode")
    lead.reply = lead.key_moves = True
    assert start(lead, None)[0] == "ok"
    gate = str(lead.conf / "opencode-gate")  # type: ignore[attr-defined]
    parts = chain(lead).split(" && ")
    assert parts[-3] == f'export PATH={gate}:"$PATH"'  # typed last: first on the PATH
    # then an alias, a function or a remembered path named opencode (each beats PATH) is cleared; none is no error
    assert parts[-2] == (
        "{ unalias opencode 2>/dev/null; unset -f opencode 2>/dev/null; hash -r 2>/dev/null; true; }"
    )
    (agent_start,) = [c for c in lead.calls if c[:2] == ["agent", "start"]]
    assert (
        agent_start[agent_start.index("--timeout") + 1] == "90000"
    )  # the wait covers the gate's check
    refused = Harness(tmp_path / "b", monkeypatch, "boing", kind="opencode")
    cli: Any = refused.cli
    refused.reply = refused.key_moves = True
    refused.start_refusal = refusal(cli, "timeout", "timed out waiting for agent startup")
    monkeypatch.setattr(cli, "opencode_gate_refused", lambda *_a: True)
    word, detail = start(refused, None)
    colon = Harness(tmp_path / "c", monkeypatch, "boing", kind="opencode")
    colon.reply = colon.key_moves = True
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(tmp_path / "config:lanes"))  # PATH would split it
    with pytest.raises(colon.cli.CliError, match="holds a colon"):
        start(colon, None)
    assert (
        colon.calls == [] and not (tmp_path / "config:lanes").exists()
    )  # before any herdr call, nothing written
    assert (
        word == "start_unproven"
        and "did not start opencode" in detail
        and "nothing was started" in detail
    )


def test_the_gate_file_names_this_python_this_crewhub_and_the_judged_opencode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path / "h", monkeypatch, "boing", kind="opencode")
    cli: Any = lead.cli
    monkeypatch.setattr(cli, "host_program", lambda _kind: "/opt/o c/opencode")
    conf = tmp_path / "conf2"
    conf.mkdir(mode=0o700)
    folder = Path(lead.real_ensure_gate(conf))  # type: ignore[attr-defined]
    gate = folder / "opencode"
    text = gate.read_text()
    assert (
        f"exec {sys.executable} {os.path.realpath(cli.__file__)} opencode-gate '/opt/o c/opencode' \"$@\""
        in text
    )
    assert (
        stat.S_IMODE(folder.stat().st_mode) == 0o700 and stat.S_IMODE(gate.stat().st_mode) == 0o700
    )
    gate.write_text("#!/bin/sh\nexec something-else\n")  # a changed file is written again
    lead.real_ensure_gate(conf)  # type: ignore[attr-defined]
    assert gate.read_text() == text
    monkeypatch.setattr(
        cli, "host_program", lambda _kind: str(gate)
    )  # the PATH found the gate itself
    with pytest.raises(cli.CliError, match="crewhub's own gate"):
        lead.real_ensure_gate(conf)  # type: ignore[attr-defined]


def test_claude_and_codex_get_no_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder_with(tmp_path, monkeypatch)
    for kind, model in (("claude", "claude-opus-5-5"), ("codex", "gpt-6")):
        lead = Harness(tmp_path / kind, monkeypatch, "boing", kind=kind)
        cli: Any = lead.cli
        monkeypatch.setattr(cli, "ensure_opencode_gate", lambda: pytest.fail("gate"))
        lead.reply = lead.key_moves = True
        args = dict(name="boing", kind=kind, model=model, effort="high", session="s1", pane="w1:p1",
                    where=None, cwd=str(Path.home()), worker=False, message=None, ticket=None,
                    allow_bare_folder=True, claude_config_dir=None, program_dir=None, lead_start=False,
                    proof=None, never_make_key=False, first_message_extra=None, env_in_pane=False,
                    trust_step=None)  # fmt: skip
        word, _detail, _ = cli.agent_start(argparse.Namespace(**args))
        assert word == "ok" and "opencode-gate" not in chain(lead), kind
