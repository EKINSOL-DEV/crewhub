"""CL-349: `agent start`, `lead new` and `setup` make the agent's missing folder, only where that is safe. No process is started; a temporary folder stands in for HOME."""

import os
import stat

import pytest

from test_start_proof import Harness, load_crewhub


def test_a_missing_folder_is_made_under_home_only_without_links_and_never_home_itself(
    tmp_path, monkeypatch
) -> None:
    cli = load_crewhub()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    made = home / "crewhub-assistant"
    assert cli.make_folder_under_home(str(made)) is True
    assert stat.S_IMODE(made.stat().st_mode) == 0o700 and made.is_dir()
    assert cli.make_folder_under_home(str(made)) is False  # there already: nothing made
    deep = home / "a" / "b" / "c"
    assert (
        cli.make_folder_under_home(str(deep)) is True
        and stat.S_IMODE((home / "a").stat().st_mode) == 0o700
    )
    # never HOME itself, "/", outside HOME, a path with `..` or `.`, a relative one
    outside = tmp_path / "elsewhere" / "x"
    for refused in (
        str(home),
        "/",
        str(outside),
        f"{home}/a/../z",
        f"{home}/./z",
        "crewhub-assistant",
        f"{home}//z",
        f"{home}/{'d/' * 9}z",
    ):
        assert cli.make_folder_under_home(refused) is False, refused
    assert not outside.exists() and not (home / "z").exists()
    # never through a link: a link to a folder elsewhere is not walked, and nothing is made behind it
    target = tmp_path / "target"
    target.mkdir()
    os.symlink(target, home / "link")
    assert (
        cli.make_folder_under_home(str(home / "link" / "inner")) is False
        and not (target / "inner").exists()
    )
    os.symlink(
        tmp_path / "nowhere", home / "dangling"
    )  # a dangling link where the folder should be
    assert cli.make_folder_under_home(str(home / "dangling")) is False
    (home / "file").write_text("x")  # a file in the way
    assert cli.make_folder_under_home(str(home / "file" / "inner")) is False
    # a part that group or others can write into is not gone through (judged on the opened folder), and nothing is made inside it; a control character is refused
    loose = home / "loose"
    loose.mkdir()
    loose.chmod(0o775)
    assert (
        cli.make_folder_under_home(str(loose / "inner")) is False and not (loose / "inner").exists()
    )
    assert cli.can_make_folder(str(home / "ok")) and not cli.can_make_folder(str(home / "a\nb"))
    # a hidden part (a program's settings: ~/.claude.json, ~/.ssh) is never made as a folder; the pane stands in the nearest folder that exists meanwhile
    for hidden in (".claude.json", ".ssh/x", "work/.config"):
        assert cli.make_folder_under_home(str(home / hidden)) is False, hidden
    assert not (home / "work").exists()
    assert not (home / ".claude.json").exists() and not (home / ".ssh").exists()
    assert cli.existing_ancestor(str(home / "q" / "r" / "s")) == str(home)
    # HOME itself is judged on its opened folder: group-writable (or not ours) means no folder and ONE sentence
    home.chmod(0o775)
    said_loose: list[str] = []
    monkeypatch.setattr(cli, "err_line", said_loose.append)
    cli.ensure_agent_folder(str(home / "late"))
    assert not (home / "late").exists() and len(said_loose) == 1 and "home folder" in said_loose[0]
    assert cli.make_folder_under_home(str(home / "late")) is False
    home.chmod(0o700)
    # `ensure_agent_folder` says ONE sentence when it made it, and nothing otherwise
    said: list[str] = []
    monkeypatch.setattr(cli, "err_line", said.append)
    cli.ensure_agent_folder(str(home / "fresh"))
    cli.ensure_agent_folder(str(home / "fresh"))
    assert len(said) == 1 and "made the folder" in said[0] and "your trust" in said[0]


def test_the_start_waits_for_the_marker_of_the_cd_and_a_failed_cd_never_starts_the_agent(
    monkeypatch,
) -> None:
    cli = load_crewhub()
    typed_text = "cd '/h/a b' && export X=1 && echo cdok-ab12-$((1+1))"
    screens = iter(
        [None, "$ " + typed_text, "$ " + typed_text + "\ncd o k-ab12-2\n"]
    )  # a failed read, the echo of the typed line only (no marker), then the real output (blanks do not matter)
    monkeypatch.setattr(cli, "pane_screen", lambda *_a: next(screens))
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    assert cli._in_folder("s", "p", "cdok-ab12-2") is True
    clock = iter(range(0, 1000, 4))  # a cd that failed: the marker never comes; the wait ends
    monkeypatch.setattr(cli.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(
        cli, "pane_screen", lambda *_a: "$ " + typed_text + "\ncd: no such file or directory"
    )
    assert cli._in_folder("s", "p", "cdok-ab12-2") is False


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_pane_passed_in_is_taken_into_the_folder_by_the_same_chain_and_marker_or_nothing_starts(
    tmp_path, monkeypatch
) -> None:
    """CL-355: the first start made the folder and said folder_untrusted; the person trusted it and retries with `--pane <that pane>`: the pane stands in the parent, so the agent is started only after `cd` + the marker."""
    lead = Harness(tmp_path / "a", monkeypatch, "postman")
    lead.reply = True
    word, detail, _ = lead.start()
    lines = [c[-1] for c in lead.calls if "run" in c and c[-1].startswith("cd ")]
    assert word == "ok", detail
    assert (
        len(lines) == 1
        and " && " in lines[0]
        and "echo cdok-" in lines[0]
        and lines[0].rstrip().endswith("$((1+1))")
    )
    assert any(
        "start" in c and "agent" in c for c in lead.calls
    )  # the agent did start, after the marker
    # a cd that failed: no marker on the screen, nothing is started, one sentence
    stuck = Harness(tmp_path / "b", monkeypatch, "postman")
    stuck.reply = True
    monkeypatch.setattr(stuck.cli, "pane_screen", lambda *_a: "$ cd: no such file or directory")
    monkeypatch.setattr(stuck.cli, "IN_FOLDER_WAIT_S", 0.002)
    monkeypatch.setattr(stuck.cli.time, "sleep", lambda _s: None)
    word, detail, _ = stuck.start()
    assert word == "start_unproven" and "did not go into" in detail
    assert not any("agent" in c and "start" in c for c in stuck.calls)


def test_a_marker_that_comes_after_the_deadline_is_not_accepted(monkeypatch) -> None:
    cli = load_crewhub()
    clock = iter(
        [0.0, 1.0, 11.5, 11.6, 30.0]
    )  # start, the first look, the read returns AFTER the 10 s, ...
    monkeypatch.setattr(cli.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    limits: list[float | None] = []

    def slow_read(_session: str, _pane: str) -> str:
        limits.append(cli._PANE_READ_LIMIT.get())
        return "cdok-ab12-2"  # the marker IS there, but the read ended after the deadline

    monkeypatch.setattr(cli, "pane_screen", slow_read)
    assert cli._in_folder("s", "p", "cdok-ab12-2") is False
    assert (
        limits and limits[0] is not None and limits[0] <= 10.0
    )  # the read was given only the time that was left
