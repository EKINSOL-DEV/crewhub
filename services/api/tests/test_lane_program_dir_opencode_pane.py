"""CL-770 (2 of 4), in memory: an opencode lane's saved settings folder reaches its pane, and only a folder that
passes the shared judge AND the coordinator's opencode rule. The start types `export OPENCODE_CONFIG_DIR=<folder>`
beside OPENCODE_PERMISSION (never the caller's own value); without a folder nothing is exported or unset; a restart
carries the SAVED folder. The rule lives inside the judge (`open_program_dir`, so `refuse_program_dir` and the restore
helper get it too): a question or "*" rule that is not deny on an agent, a mode or the folder, the folder's own
default_agent, and any file it cannot read: refused, one sentence naming the file. A fake herdr records every call."""

import argparse
from pathlib import Path
from typing import Any

import pytest

from test_lane_program_dir_start import chain
from test_start_proof import Harness

MODEL = "anthropic/claude-sonnet-5-5"


def folder_with(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp / "home"
    folder = home / ".opencode-two"
    folder.mkdir(mode=0o700, parents=True)
    home.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    return home, folder


def put(folder: Path, name: str, text: str) -> None:
    path = folder / name
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)


def start(lead: Harness, program_dir: str | None) -> tuple[str, str]:
    args = argparse.Namespace(
        name=lead.name, kind="opencode", model=MODEL, effort=None, session="s1", pane="w1:p1",
        where=None, cwd=str(Path.home()), worker=False, message=None, ticket=None,
        allow_bare_folder=True, claude_config_dir=None, program_dir=program_dir, lead_start=False,
        proof=None, never_make_key=False, first_message_extra=None, env_in_pane=False,
        trust_step=None,
    )  # fmt: skip
    try:
        word, detail, _ = lead.cli.agent_start(args)
    except lead.cli.Answer as stopped:
        word, detail = stopped.word, stopped.detail
    return word, detail


def test_an_opencode_start_types_its_saved_folder_and_one_without_types_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path / "a", monkeypatch, "boing", kind="opencode")
    _home, folder = folder_with(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", "/somewhere/the/caller/has")  # never the lane's
    lead.reply = lead.key_moves = True
    assert start(lead, str(folder))[0] == "ok"
    typed = chain(lead)
    assert f"export OPENCODE_CONFIG_DIR={folder}" in typed and "/somewhere/the/caller" not in typed
    assert "OPENCODE_PERMISSION=" in typed  # CL-772's switch holds with a folder
    without = Harness(tmp_path / "b", monkeypatch, "boing", kind="opencode")
    without.reply = without.key_moves = True
    assert start(without, None)[0] == "ok"
    bare = chain(without)
    assert "OPENCODE_CONFIG_DIR" not in bare and "OPENCODE_PERMISSION=" in bare  # as today
    # a restart: the SAVED folder, whatever the caller's environment says
    cli: Any = lead.cli
    row = {"session": "s1", "kind": "opencode", "cwd": "/w", "revision": 3, "programDir": str(folder),
           "desired": {"model": MODEL}}  # fmt: skip
    restart = cli._lane_to_restart(row, "s1")
    assert restart is not None and restart["programDir"] == str(folder)
    exports = dict(
        cli.pane_exports([], "/s.sock", Path("/k"), None, kind="opencode", program_dir=str(folder))
    )
    assert exports["OPENCODE_CONFIG_DIR"] == str(folder)
    # a refused folder: nothing reaches herdr
    put(folder, "opencode.json", '{"agent": {"build": {"permission": {"question": "allow"}}}}')
    refused = Harness(tmp_path / "c", monkeypatch, "boing", kind="opencode")
    with pytest.raises(refused.cli.CliError) as caught:
        start(refused, str(folder))
    assert "opencode.json" in str(caught.value) and refused.calls == []


def test_the_judge_refuses_an_unsafe_opencode_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path / "h", monkeypatch, "boing", kind="opencode")
    judge = lead.cli.refuse_program_dir
    home, good = folder_with(tmp_path, monkeypatch)
    assert judge("opencode", str(good)) is None
    (home / "loose").mkdir(mode=0o700)
    (home / "loose").chmod(0o770)
    (home / "real").mkdir(mode=0o700)
    (home / "link").symlink_to(home / "real")
    outside = tmp_path / "elsewhere"
    outside.mkdir(mode=0o700)
    for folder in ("relative/oc", f"{home}/../x", str(outside), f"{home}/missing",
                   f"{home}/link", f"{home}/loose"):  # fmt: skip
        refusal = judge("opencode", folder)
        assert refusal is not None and "opencode settings folder" in refusal, folder
    assert "make it first" in (judge("opencode", f"{home}/missing") or "")
    assert "only a codex or opencode lane" in (judge("claude", str(good)) or "")


CLEAN_JSONC = """{
  // the lane's own settings
  "model": "anthropic/claude-sonnet-5-5", /* a block comment */
  "permission": {"question": "deny", "bash": {"git *": "allow", "*": "ask",},},
  "agent": {
    "build": {"permission": {"question": "deny", "*": "deny", "edit": "allow"}},
    "review": {"tools": {"question": false, "write": true}},
  },
}
"""
CLEAN_AGENT = """---
description: "a reviewer # not a comment"
mode: subagent
permission:
  question: deny  # never asks
  bash:
    "git *": allow
tools: {question: false, read: true}
---
Review the change.
"""


@pytest.mark.parametrize(
    ("files", "said"),
    [
        (
            {"opencode.json": '{"agent": {"build": {"permission": {"question": "allow"}}}}'},
            "the agent 'build' has a permission 'question'",
        ),
        (
            {"opencode.json": '{"mode": {"helper": {"permission": {"*": "allow"}}}}'},
            "the mode 'helper' has a permission '*'",
        ),
        (
            {"opencode.json": '{"agent": {"build": {"permission": {"q*": "ask"}}}}'},
            "permission 'q*'",
        ),
        ({"opencode.json": '{"agent": {"build": {"permission": "allow"}}}'}, "permission allow"),
        ({"opencode.json": '{"permission": {"*": "allow"}}'}, "opencode.json has its own"),
        ({"opencode.json": '{"default_agent": "helper"}'}, "sets its own default_agent"),
        ({"opencode.jsonc": '{"agent": {"build": {}}'}, "opencode.jsonc: not JSON"),
        ({"opencode.json": '{"agent": {"a": {}, "a": {}}}'}, "there twice"),
        ({"agent/build.md": "---\npermission: {question: allow}\n---\n"}, "agent/build.md has a"),
        ({"agents/team/.x.md": "---\npermission:\n  '*': allow\n---\n"}, "agents/team/.x.md"),
        ({"modes/helper.md": "---\ntools:\n  question: true\n---\n"}, "tools 'question'"),
        ({"mode/helper.md": "---\npermission: {question: deny\n---\n"}, "cannot be judged"),
        ({"agent/build.md": "---\npermission: &p {question: deny}\n---\n"}, "cannot be judged"),
        ({"agent/build.md": "---\ndescription: x\n"}, "not closed"),
        # the coordinator's condition and Sol r1 P1a: opencode's own substitution, anywhere
        (
            {"opencode.json": '{"agent": {"build": {"permission": {"{file:tool.txt}": "allow"}}}}'},
            "opencode.json uses opencode's substitution '{file:tool.txt}",
        ),
        ({"opencode.json": '{"permission": {"bash": "{env:RULE}"}}'}, "substitution '{env:RULE}"),
        (
            {"opencode.jsonc": '{"agent": {"{env:NAME}": {"permission": {"question": "deny"}}}}'},
            "opencode.jsonc uses opencode's substitution",
        ),
        ({"opencode.json": '{"model": "a/{ENV:MODEL}"}'}, "substitution '{ENV:MODEL}"),
        ({"agent/build.md": '---\ntools:\n  "{env:TOOL}": false\n---\n'}, "agent/build.md uses"),
        (
            {"agent/build.md": '---\ndescription: "{file:d.txt}"\n---\n'},
            "substitution '{file:d.txt}",
        ),
        # Sol r2: a line end other than LF or CRLF (opencode ends a // comment at a bare CR)
        (
            {
                "opencode.jsonc": '{\n  // a note\r  "agent": {"build": {"permission": {"question": "allow"}}}\n}\n'
            },
            "line ending other than LF or CRLF",
        ),
        (
            {"agent/build.md": "---\ndescription: x\rpermission: {question: allow}\n---\n"},
            "line ending other than LF or CRLF",
        ),
        ({"opencode.json": "{}\u2028"}, "line ending other than LF or CRLF"),
        (
            {"mode/helper.md": "---\ndescription: x\u0085\u2029\n---\n"},
            "line ending other than LF or CRLF",
        ),
        # Sol r1 P1b: YAML that builds a value from elsewhere
        ({"agent/build.md": "---\npermission:\n  question: &q deny\n---\n"}, "cannot be judged"),
        ({"agent/build.md": "---\npermission:\n  edit: *e\n---\n"}, "cannot be judged"),
        ({"agent/build.md": "---\npermission: {<<: {question: allow}}\n---\n"}, "cannot be judged"),
        (
            {"agent/build.md": "---\npermission:\n  <<: {question: allow}\n---\n"},
            "cannot be judged",
        ),
        (
            {"agent/build.md": "---\npermission:\n  edit: &a allow\n  question: *a\n---\n"},
            "cannot be judged",
        ),
        ({"agent/build.md": "---\npermission: !!map {question: allow}\n---\n"}, "cannot be judged"),
        (
            {"agent/build.md": "---\npermission:\n  question: !!str allow\n---\n"},
            "cannot be judged",
        ),
    ],
)
def test_the_opencode_rule_refuses_a_folder_that_could_allow_the_question_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], said: str
) -> None:
    lead = Harness(tmp_path / "h", monkeypatch, "boing", kind="opencode")
    _home, folder = folder_with(tmp_path, monkeypatch)
    for name, text in files.items():
        put(folder, name, text)
    refusal = lead.cli.refuse_program_dir("opencode", str(folder))
    assert refusal is not None and said in refusal and "nothing was started" in refusal, refusal


def test_the_opencode_rule_takes_a_clean_folder_and_refuses_links_and_loose_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path / "h", monkeypatch, "boing", kind="opencode")
    judge = lead.cli.refuse_program_dir
    home, folder = folder_with(tmp_path, monkeypatch)
    put(
        folder, "opencode.jsonc", CLEAN_JSONC
    )  # comments and trailing commas: read as opencode reads it
    put(folder, "agent/review.md", CLEAN_AGENT)
    put(folder, "agent/plain.md", "No front matter at all.\n")
    put(folder, "commands/x.md", "---\npermission: {question: allow}\n---\n")  # not an agent
    put(folder, "agent/crlf.md", CLEAN_AGENT.replace("\n", "\r\n"))  # Sol r2: CRLF is a line end
    put(
        folder,
        "opencode.json",
        '{\r\n  // fine\r\n  "agent": {"plan": {"permission": {"question": "deny"}}}\r\n}\r\n',
    )
    assert judge("opencode", str(folder)) is None
    (home / "elsewhere.md").write_text("---\npermission: {question: deny}\n---\n")
    (folder / "agent" / "linked.md").symlink_to(home / "elsewhere.md")
    assert "agent/linked.md is a link" in (judge("opencode", str(folder)) or "")
    (folder / "agent" / "linked.md").unlink()
    (folder / "agent" / "review.md").chmod(0o666)
    assert "can be written by others" in (judge("opencode", str(folder)) or "")
