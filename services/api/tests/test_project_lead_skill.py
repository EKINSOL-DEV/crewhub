"""CL-370: a PROJECT lead is taught the ticket workflow. `crewhub lead new` and every start of an existing lead (`lead start`, the host watcher) install the reviewed `crewhub-project-lead`
skill by the same verified road as `crewhub-lead`, into the lead's OWN work folder, never into HOME. In memory: `agent_start` is replaced by a stub that runs the start's `before_start` hook."""

import argparse
import os
from pathlib import Path

from test_start_proof import load_crewhub

ROOT = Path(__file__).resolve().parents[3]


def test_a_new_lead_and_a_lead_that_starts_again_have_the_project_lead_skill_in_their_own_folder(
    tmp_path, monkeypatch
) -> None:
    cli = load_crewhub()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ran: list[str] = []

    hooks: list[bool] = []

    def fake_agent_start(
        args,
    ):  # the real start runs `before_start` after every approval and the folder
        hook = getattr(args, "before_start", None)
        hooks.append(callable(hook))
        if callable(hook):
            hook()
        ran.append(args.name)
        return "ok", "started", {"pane": "p1"}

    monkeypatch.setattr(cli, "agent_start", fake_agent_start)
    monkeypatch.setattr(cli, "fill_start_options", lambda args: None)
    monkeypatch.setattr(cli, "python_ok", lambda: True)
    monkeypatch.setattr(
        cli, "root_holds_skill_back", lambda cwd: None
    )  # CL-528: the server says no project has this folder as its root (this test has no login)
    source = (ROOT / "skills" / "crewhub-project-lead" / "SKILL.md").read_bytes()

    # 1. `crewhub lead new` (a person): the skill lands in <the lead's folder>/.claude/skills/crewhub-project-lead
    work = home / "loop-lead"
    work.mkdir()
    args = argparse.Namespace(
        name="loop-lead",
        kind="claude",
        model="sonnet",
        effort=None,
        session="default",
        cwd=str(work),
        pane=None,
        where=None,
        claude_config_dir=None,
        json=True,
        message=None,
        ticket=None,
    )
    cli.cmd_lead_new(None, args)
    installed = work / ".claude" / "skills" / "crewhub-project-lead"
    assert (installed / "SKILL.md").read_bytes() == source  # the verified, reviewed text
    assert ran == ["loop-lead"]

    # 2. a lead started BY A PERSON (lead start) gets a fresh verified copy over a hand edit (a hand edit is not trusted: CL-284b); the HOST WATCHER's start installs nothing at all
    (installed / "SKILL.md").write_text("edited by hand")
    lane = {
        "session": "default",
        "kind": "claude",
        "model": "sonnet",
        "effort": "medium",
        "cwd": str(work),
    }
    assert cli.start_lead("loop-lead", lane, by_person=True)[0] == "ok"
    assert (installed / "SKILL.md").read_bytes() == source
    (installed / "SKILL.md").write_text("edited by hand")
    fresh = home / "watched-lead"
    fresh.mkdir()
    assert (
        cli.start_lead("loop-lead", lane)[0] == "ok"
        and cli.start_lead("w", {**lane, "cwd": str(fresh)})[0] == "ok"
    )  # the watcher road
    assert (installed / "SKILL.md").read_text() == "edited by hand" and not (
        fresh / ".claude"
    ).exists()

    # 3. never into HOME, and only strictly under it: a codex lead gets none (its skills folder is in HOME)
    other = home / "other-lead"
    other.mkdir()
    assert (
        cli.start_lead("other-lead", {**lane, "kind": "codex", "cwd": str(other)}, by_person=True)[
            0
        ]
        == "ok"
    )
    assert not (home / ".codex").exists() and not (other / ".claude").exists()

    # 4. a folder outside HOME, HOME itself, a folder above HOME, "/", a part that is a link, a part others can write into: refused (no_skill, the start stops) and NOTHING is created anywhere
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    real = home / "real"
    real.mkdir()
    (home / "link").symlink_to(real)
    loose = home / "loose"
    (loose / "inner").mkdir(parents=True)
    loose.chmod(0o775)

    def everything() -> list[str]:
        return sorted(str(p) for p in tmp_path.rglob("*"))

    before = everything()
    for refused in (
        str(outside),
        str(home),
        str(tmp_path),
        "/",
        str(home / "link" / "x"),
        str(loose / "inner"),
        str(home / "missing" / "deeper"),
    ):
        word, said = cli.install_project_lead_skill("claude", refused)
        assert word == "no_skill" and "nothing was created" in said, (refused, word, said)
        assert cli.start_lead("loop-lead", {**lane, "cwd": refused}, by_person=True)[0] != "ok", (
            refused
        )  # the person's start stops, fail closed
    assert everything() == before

    # 5. CL-372, the swap: between the check and the install the lead's folder is replaced by a LINK to a folder outside HOME (a same-user race). The checked descriptor is carried through, so the install goes
    # where the check looked (the moved original, under HOME) and NOTHING is written behind the link
    victim = tmp_path / "outside-victim"
    victim.mkdir()
    target = home / "swap-lead"
    target.mkdir()
    moved = home / "swap-lead-moved"

    def swap() -> None:
        os.rename(target, moved)
        os.symlink(victim, target)

    word, said = cli.install_project_lead_skill("claude", str(target), _after_check=swap)
    assert list(victim.rglob("*")) == [], "the install followed the swapped link out of HOME"
    assert (
        word == "ok"
        and (moved / ".claude" / "skills" / "crewhub-project-lead" / "SKILL.md").read_bytes()
        == source
    )


def test_the_delivery_line_says_where_to_report_and_stays_within_the_clients_limit() -> None:
    """The fallback sentence of the postman's line for a ticket (CL-370); the client drops a line over 400 characters, so a long one is left as it was."""
    from crewhub_loops.domain.deliveries import WORKFLOW_SENTENCE, _with_workflow

    short = 'postman: [ev 7] ticket DEMO-1 "Make it" from owner in demo: http://x/t/DEMO-1'
    said = _with_workflow(short)
    assert (
        said == f"{short}. {WORKFLOW_SENTENCE}"
        and said.endswith("then move it to review (never done).")
        and len(said) <= 400
    )
    long = short + "x" * (400 - len(short) - 10)
    assert (
        _with_workflow(long) == long
    )  # it would not fit: the line is not made longer than the client takes


def test_both_lead_skills_hold_the_automations_line_word_for_word_from_the_briefing_snippet() -> (
    None
):
    """CL-381 (S6): the one sentence every lead reads lives in the snippet AND in both skills, so no lead misses it."""
    snippet = (
        (ROOT / "docs" / "agents-briefing-snippet.md").read_text(encoding="utf-8").splitlines()
    )
    lines = [line for line in snippet if line.startswith("- Leads: you may propose an automation")]
    assert len(lines) == 1
    for skill in ("crewhub-project-lead", "crewhub-lead"):
        text = (ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
        assert text.splitlines().count(lines[0]) == 1, skill
