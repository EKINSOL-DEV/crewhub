"""CL-770 (3 of 4), in memory: an opencode lead's crewhub-lead skill goes into its JUDGED settings folder
(`<folder>/skills`), written only through the descriptor the judge opened; without a folder it goes where it
went before (`~/.config/opencode/skills`). The doctor's --program-dir judges an opencode folder with the
opencode rule; the login line and the start's doctor line say the lane uses your own opencode login. No
opencode, no herdr: a fake probe answers."""

import argparse
from pathlib import Path
from typing import Any

import pytest

from test_lane_program_dir_opencode_pane import folder_with, put
from test_start_proof import Harness


def test_an_opencode_leads_skill_goes_into_its_judged_folder_even_when_the_path_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The REAL install: the folder is swapped for a link to another folder between the judge and
    the write; the skill still lands in the judged folder and nothing is made in the other one. A
    folder the opencode rule refuses installs nothing; no folder keeps today's place."""
    lead = Harness(tmp_path, monkeypatch, "boing", kind="opencode")
    cli: Any = lead.cli
    home, folder = folder_with(tmp_path, monkeypatch)
    other = home / "other"
    other.mkdir(mode=0o700)
    judged = home / ".opencode-judged"
    real_open = cli.open_program_dir

    def judge_then_swap(*a: Any, **k: Any) -> Any:
        opened = real_open(*a, **k)
        folder.rename(judged)
        folder.symlink_to(other)
        return opened

    monkeypatch.setattr(cli, "open_program_dir", judge_then_swap)
    monkeypatch.setattr(cli, "saved_program_dir", lambda _n, _k: str(folder))
    steps: list[dict[str, str]] = []
    cli._skill_step(steps, "opencode", str(home), "boing")
    assert steps[-1]["answer"] == "ok", steps[-1]
    assert f"installed at {folder}/skills/crewhub-lead" in steps[-1]["detail"], steps[-1]
    assert (judged / "skills" / "crewhub-lead").is_dir()
    assert list(other.iterdir()) == []  # nothing followed the swapped path
    # the opencode rule holds here too: nothing installed
    monkeypatch.setattr(cli, "open_program_dir", real_open)
    put(judged, "opencode.json", '{"default_agent": "helper"}')
    monkeypatch.setattr(cli, "saved_program_dir", lambda _n, _k: str(judged))
    cli._skill_step(steps, "opencode", str(home), "boing")
    assert steps[-1]["answer"] == "no_skill" and "default_agent" in steps[-1]["detail"]
    # no folder: today's place
    monkeypatch.setattr(cli, "saved_program_dir", lambda _n, _k: None)
    cli._skill_step(steps, "opencode", str(home), "boing")
    assert steps[-1]["answer"] == "ok"
    assert (home / ".config" / "opencode" / "skills" / "crewhub-lead").is_dir()


def test_the_doctor_and_the_start_say_the_lane_uses_your_own_opencode_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path, monkeypatch, "boing", kind="opencode")
    cli: Any = lead.cli
    home, folder = folder_with(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-two"))  # never named for opencode
    monkeypatch.setattr(cli, "host_program", lambda _kind: "/fake/opencode")
    credentials = ["1 credential"]
    monkeypatch.setattr(cli, "_probe", lambda *_a, **_k: (0, credentials[0], ""))
    own = f"(the lane uses your own opencode login: its folder {folder} holds settings only)"
    assert cli._look_login("opencode", str(folder), True).detail == f"logged in {own}"
    credentials[0] = "0 credentials"
    assert own in cli._look_login("opencode", str(folder)).detail
    assert cli._look_login("opencode", None).detail.startswith("opencode has no credentials:")
    assert ".claude-two" not in cli._look_login("opencode").detail  # as before: no folder named
    assert str(folder) in cli._look_folder("opencode", home, str(folder)).detail
    assert cli._look_folder("opencode", home, None).detail == "opencode asks for no folder trust"
    hint = cli.doctor_hint("opencode", "/w", "s1", str(folder))
    assert f"--program-dir {folder}" in hint and "your own opencode login" in hint
    assert cli.doctor_hint("opencode", "/w", "s1") == (
        "`crewhub doctor --kind opencode --cwd /w --session s1` says why"
    )  # no folder: as before
    # the doctor: --program-dir reaches only the kind it was given for (without --kind: a codex home)
    ok = cli.Check("x", "ok", "")
    for look in ("_look_python", "_look_command", "_look_api"):
        monkeypatch.setattr(cli, look, lambda *_a, **_k: ok)
    monkeypatch.setattr(cli, "_look_herdr", lambda *_a, **_k: ok)
    monkeypatch.setattr(cli, "_look_program", lambda kind: cli.Check(f"{kind}", "ok", kind))
    credentials[0] = "1 credential"
    for kind, named in (("codex", False), ("opencode", True)):
        checks = cli.run_doctor(
            ("opencode",), "/w", None, key=False, program_dir=str(folder), program_kind=kind
        )
        assert (str(folder) in " ".join(c.detail for c in checks)) is named, kind
    # the doctor's --program-dir: an opencode folder is judged with the opencode rule, for opencode only
    given: list[Any] = []
    monkeypatch.setattr(cli, "run_doctor", lambda *a, **k: given.append(k) or [])
    for note in ("_look_homebrew", "_look_program_dirs", "_look_tailscale"):
        monkeypatch.setattr(cli, note, lambda: None)
    monkeypatch.setattr(cli, "_look_herdr_integrations", lambda _kinds: [])
    monkeypatch.setattr(cli, "print", lambda *_a, **_k: None, raising=False)

    def doctor(**flags: Any) -> int:
        base = dict(kind="opencode", cwd=None, session=None, report=False, json=False,
                    claude_config_dir=None, program_dir=str(folder))  # fmt: skip
        return int(cli.cmd_doctor(None, argparse.Namespace(**{**base, **flags})))

    doctor()
    assert given[-1]["program_dir"] == str(folder) and given[-1]["program_kind"] == "opencode"
    put(folder, "agent/build.md", "---\npermission: {question: allow}\n---\n")
    with pytest.raises(cli.CliError) as refused:
        doctor()
    assert "agent/build.md" in str(refused.value) and "nothing was judged" in str(refused.value)
    assert len(given) == 1
