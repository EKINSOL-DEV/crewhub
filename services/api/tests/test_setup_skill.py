"""CL-284b: `crewhub setup` installs the crewhub-lead skill for the assistant BEFORE it starts it (against the fake herdr and the stub API of test_setup_space: nothing real is started, no network)."""

import os
import stat
from pathlib import Path

import pytest

from test_setup_space import World

SKILL = Path(__file__).resolve().parents[3] / "skills" / "crewhub-lead"


def _mk(path: Path) -> Path:
    path.mkdir(parents=True)
    return path


def skill_step(steps: list[dict[str, str]]) -> dict[str, str]:
    return next(s for s in steps if s["step"].startswith("skill ("))


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_skill_is_installed_into_the_leads_folder_before_the_lead_is_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    steps = world.setup()
    names = [s["step"] for s in steps]
    assert names.index(skill_step(steps)["step"]) < next(
        i for i, n in enumerate(names) if n.startswith("crewhub lead")
    )
    assert (
        skill_step(steps)["answer"] == "ok"
        and "a hand edit of it is overwritten" in skill_step(steps)["detail"]
    )
    target = world.work / ".claude" / "skills" / "crewhub-lead"
    assert (target / "SKILL.md").read_bytes() == (
        SKILL / "SKILL.md"
    ).read_bytes()  # the checkout's own text, verified
    assert (target / ".crewhub-skill.json").is_file()
    assert (
        stat.S_IMODE((world.work / ".claude").stat().st_mode) == 0o700
    )  # the folders setup made are 0700 and ours
    assert not [
        c for m, c in world.api.calls if "skill" in c
    ]  # no API call for it: from disk, no key


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_second_run_puts_a_verified_copy_back_over_a_hand_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    world.setup()
    installed = world.work / ".claude" / "skills" / "crewhub-lead" / "SKILL.md"
    installed.write_text("my own edit\n")
    again = world.setup()
    assert (
        skill_step(again)["answer"] == "ok"
        and installed.read_bytes() == (SKILL / "SKILL.md").read_bytes()
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_folder_that_is_a_link_or_open_to_others_stops_setup_before_anything_is_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = World(_mk(tmp_path / "a"), monkeypatch, sessions={"s1": {}})
    (linked.work / ".claude").symlink_to(tmp_path)
    steps = linked.setup()
    assert steps[-1]["answer"] == "no_skill" and "not a plain folder" in steps[-1]["detail"]
    assert not any(c[:2] == ["agent", "start"] for c in linked.calls())
    open_ = World(_mk(tmp_path / "b"), monkeypatch, sessions={"s1": {}})
    skills = open_.work / ".claude" / "skills"
    skills.mkdir(parents=True)
    skills.chmod(0o777)
    steps = open_.setup()
    assert (
        steps[-1]["answer"] == "no_skill" and "writable by group or others" in steps[-1]["detail"]
    )
    assert not any(c[:2] == ["agent", "start"] for c in open_.calls())


def test_a_folder_that_does_not_exist_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv(
        "HOME", str(home)
    )  # CL-349: a missing folder UNDER home is made by setup; this one is outside it, so it stays missing whatever folder the temp files are in
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    steps = world.setup(cwd=tmp_path / "nowhere")
    assert steps[-1]["answer"] == "no_skill" and "does not exist" in steps[-1]["detail"]


@pytest.mark.parametrize(
    ("kind", "where"), [("codex", ".codex/skills"), ("opencode", ".config/opencode/skills")]
)
def test_codex_and_opencode_get_the_user_folders_the_docs_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, where: str
) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    world = World(_mk(tmp_path / "w"), monkeypatch, sessions={"s1": {}})
    steps = world.setup(kind=kind, model="gpt-6")
    assert skill_step(steps)["answer"] == "ok"
    assert (home / where / "crewhub-lead" / "SKILL.md").read_bytes() == (
        SKILL / "SKILL.md"
    ).read_bytes()
    assert not (world.work / ".claude").exists()  # nothing in the lead's folder for them
    assert (
        stat.S_IMODE((home / where).stat().st_mode) == 0o700
        and os.path.islink(home / where) is False
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_an_update_without_kind_takes_the_leads_program_from_its_lane_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"s1": {}})
    world.setup()
    installed = world.work / ".claude" / "skills" / "crewhub-lead" / "SKILL.md"
    installed.write_text("an old skill\n")

    def update() -> list[
        dict[str, str]
    ]:  # what the installer's closing line runs: `crewhub setup --session S`, no --kind
        args = world.crewhub.build_parser().parse_args(
            ["setup", "--session", "s1", "--cwd", str(world.work)]
        )
        steps: list[dict[str, str]] = world.crewhub.run_setup(args)
        return steps

    steps = update()
    assert skill_step(steps)["answer"] == "ok" and "installed at" in skill_step(steps)["detail"]
    assert (
        installed.read_bytes() == (SKILL / "SKILL.md").read_bytes()
    )  # refreshed from the lane row's program
    world.api.lanes = []  # no lane row names the lead's program: one honest line, nothing written
    installed.write_text("an old skill\n")
    assert (
        "not refreshed" in skill_step(update())["detail"]
        and installed.read_text() == "an old skill\n"
    )
