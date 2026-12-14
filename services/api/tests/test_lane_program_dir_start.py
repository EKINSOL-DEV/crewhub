"""CL-744 (2 of 4), in memory: a codex lane's own home reaches its pane, and only a safe one. The judge refuses an unsafe folder BEFORE any herdr
call; a start with the saved home types `export CODEX_HOME=<home>` in its one chain (the caller's own CODEX_HOME never counts) and keeps the question
switch; a start without one types nothing for it and unsets nothing (decision 1); a restart carries the SAVED home; the host's lead-start item names
it only when the lane has one (an older runner refuses a key it does not know). No herdr, no codex: a fake herdr records every call."""

import argparse
import os
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.contracts.lead_starts import HostLeadLane
from test_lane_program_dir import restore
from test_start_proof import Harness


def home_with(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp / "home"
    codex_home = home / ".codex-two"
    codex_home.mkdir(mode=0o700, parents=True)
    home.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    return home, codex_home


def test_the_judge_refuses_every_unsafe_codex_home_and_takes_a_safe_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path / "h", monkeypatch, "boing", kind="codex")
    judge = lead.cli.refuse_program_dir
    home, good = home_with(tmp_path, monkeypatch)
    assert judge("codex", str(good)) is None and judge("codex", None) is None
    (home / "loose").mkdir(mode=0o700)
    (home / "loose").chmod(0o770)  # group-writable
    (home / "loose" / "codex").mkdir(mode=0o700)
    (home / "real").mkdir(mode=0o700)
    (home / "link").symlink_to(home / "real")
    (home / "afile").write_text("x")
    outside = tmp_path / "elsewhere"
    outside.mkdir(mode=0o700)
    for folder in (
        "relative/codex",
        f"{home}/../h/x",
        f"{home}/a\nb",
        str(outside),
        str(home),
        f"{home}/missing",
        f"{home}/link",
        f"{home}/link/sub",
        f"{home}/afile",
        f"{home}/loose",
        f"{home}/loose/codex",
    ):
        refusal = judge("codex", folder)
        assert refusal is not None and "nothing was started" in refusal, folder
    assert "only a codex or opencode lane" in (judge("claude", str(good)) or "")
    # Sol r1 P1 3: a link is refused ANYWHERE on the path, HOME itself and above it included (never resolved first)
    (tmp_path / "homelink").symlink_to(home)
    (tmp_path / "up").symlink_to(tmp_path)
    for linked_home in (tmp_path / "homelink", tmp_path / "up" / "home"):
        monkeypatch.setenv("HOME", str(linked_home))
        assert "a link" in (judge("codex", f"{linked_home}/.codex-two") or ""), linked_home
    monkeypatch.setenv("HOME", str(home))
    # Sol r1 P1 4: the restore helper asks THIS judge (an owned loose folder, a file: refused)
    monkeypatch.setattr(restore, "client", lambda: vars(lead.cli))
    (home / "wide").mkdir(mode=0o700)
    (home / "wide").chmod(0o777)
    for value, fine in (
        (str(good), True),
        (f"{home}/wide", False),
        (f"{home}/afile", False),
        (
            "relative/codex",
            False,
        ),  # CL-744 piece 4: a relative CODEX_HOME in a restored row, as any path key
    ):
        assert restore.environment_value("CODEX_HOME", value, set()) is fine, value


def start(lead: Harness, program_dir: str | None, cwd: str | None = None) -> tuple[str, str]:
    args = argparse.Namespace(
        name=lead.name, kind="codex", model="gpt-6", effort="medium", session="s1", pane="w1:p1",
        where=None, cwd=cwd or str(Path.home()), worker=False, message=None, ticket=None,
        allow_bare_folder=True, claude_config_dir=None, program_dir=program_dir, lead_start=False,
        proof=None, never_make_key=False, first_message_extra=None, env_in_pane=False,
        trust_step=None,
    )  # fmt: skip
    try:
        word, detail, _ = lead.cli.agent_start(args)
    except lead.cli.Answer as stopped:
        word, detail = stopped.word, stopped.detail
    return word, detail


def chain(lead: Harness) -> str:
    runs = [c for c in lead.calls if c[:2] == ["pane", "run"]]
    assert len(runs) == 1
    return runs[0][-1]


def test_a_codex_start_types_its_saved_home_and_one_without_types_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_home = Harness(tmp_path / "a", monkeypatch, "boing", kind="codex")
    _home, codex_home = home_with(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_HOME", "/somewhere/the/caller/has")  # never the lane's
    with_home.reply = with_home.key_moves = True
    assert start(with_home, str(codex_home))[0] == "ok"
    typed = chain(with_home)
    assert f"export CODEX_HOME={codex_home}" in typed and "/somewhere/the/caller" not in typed
    (started,) = [c for c in with_home.calls if c[:2] == ["agent", "start"]]
    assert started[-2:] == with_home.cli.CODEX_NO_QUESTION  # CL-772 holds with a home
    without = Harness(tmp_path / "b", monkeypatch, "boing", kind="codex")
    without.reply = without.key_moves = True
    assert start(without, None)[0] == "ok"
    assert "CODEX_HOME" not in chain(without)  # nothing exported, nothing unset (decision 1)
    # Sol r1 P1 1: a road that was not handed the saved lane (lead new, agent start of a lead that has one) reads it and exports it
    saved = Harness(tmp_path / "d", monkeypatch, "boing", kind="codex")
    saved.program_dir_reply = {
        "name": "boing",
        "lane": True,
        "kind": "codex",
        "programDir": str(codex_home),
    }
    saved.reply = saved.key_moves = True
    assert start(saved, None)[0] == "ok" and f"export CODEX_HOME={codex_home}" in chain(saved)
    for n, how in enumerate(
        ("refused", "broken")
    ):  # the read itself fails: a refusal, a server error
        failed = Harness(tmp_path / f"e{n}", monkeypatch, "boing", kind="codex")
        cli: Any = failed.cli
        failed.program_dir_reply = (
            cli.Answer("not_your_team", "refused")
            if how == "refused"
            else cli.CliError("internal", status=500)
        )
        with pytest.raises(cli.CliError) as unread:
            start(failed, None)
        assert "could not be read" in str(unread.value) and failed.calls == [], how
    refused = Harness(tmp_path / "c", monkeypatch, "boing", kind="codex")
    with pytest.raises(refused.cli.CliError) as caught:
        start(refused, f"{Path.home()}/missing")
    assert (
        "does not exist" in str(caught.value) and refused.calls == []
    )  # judged before any herdr call


def test_a_restart_carries_the_saved_home_and_the_host_item_names_it_only_when_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path, monkeypatch, "boing", kind="codex")
    cli: Any = lead.cli
    row = {"session": "s1", "kind": "codex", "cwd": "/w", "revision": 3, "programDir": "/h/.codex-two",
           "desired": {"model": "gpt-6", "effort": "high"}}  # fmt: skip
    lane = cli._lane_to_restart(row, "s1")
    assert lane is not None and lane["programDir"] == "/h/.codex-two"
    exports = dict(
        cli.pane_exports(
            [], "/s.sock", Path("/k"), None, kind="codex", program_dir=lane["programDir"]
        )
    )
    assert exports["CODEX_HOME"] == "/h/.codex-two"
    assert "CODEX_HOME" not in dict(cli.pane_exports([], "/s.sock", Path("/k"), None, kind="codex"))
    # the host's lead-start item: the key only for a lane that has a folder; the runner's reader knows it (never an unknown key)
    claude = HostLeadLane(session="s1", kind="claude", claude_config_dir=None).dump()
    codex = HostLeadLane(session="s1", kind="codex", program_dir="/h/.codex-two").dump()
    assert "programDir" not in claude and codex["programDir"] == "/h/.codex-two"
    spec = cli.lane_spec_of("boing", {**codex, "cwd": "/w", "model": "gpt-6"})
    assert "programDir" not in spec and "program_dir" not in spec


def test_setup_judges_a_saved_home_before_its_first_herdr_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sol r1 P1 2: a saved home the judge refuses stops setup before herdr is asked anything (the session, the agent list)."""
    lead = Harness(tmp_path, monkeypatch, "boing", kind="codex")
    cli: Any = lead.cli
    home_with(tmp_path, monkeypatch)
    lead.lanes = [
        {"agentId": "boing", "kind": "codex", "cwd": "/w", "programDir": f"{Path.home()}/missing"}
    ]
    monkeypatch.setattr(cli, "setup_admin", lambda _args: object())
    monkeypatch.setattr(cli, "_find_crewhub_lead", lambda _api: "boing")

    def herdr_asked(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("herdr was asked before the saved home was judged")

    for name in ("herdr_session_rows", "run_doctor", "herdr_agents", "herdr_agent_entry"):
        monkeypatch.setattr(cli, name, herdr_asked)
    steps = cli.run_setup(argparse.Namespace(session="s1", expect_lead=None, expect_session=None))
    assert steps[-1]["answer"] == "no_lane" and "does not exist" in steps[-1]["detail"]
    assert lead.calls == []


class LoginServer:
    """The owner login's context reads, as the server answers them (any lane's folder; the crewhub
    lead's lane is hidden in the agent view: not a plain lead)."""

    def __init__(self, folder: str | None) -> None:
        self.folder = folder
        self.asked: list[str] = []

    def request(self, method: str, path: str, body: Any = None, **_k: Any) -> Any:
        self.asked.append(path)
        what, _, query = path.removeprefix("/api/owner-requests/context/").partition("?name=")
        if what == "crewhub-lead":
            return {"name": "boing"}
        if what == "agent":
            return {"exists": query == "boing", "laneExists": query == "boing", "lane": None}
        if what == "lane-program-dir" and query == "boing":
            return {"name": "boing", "lane": True, "kind": "codex", "programDir": self.folder}
        raise AssertionError(f"unexpected {method} {path}")


def test_the_owner_login_reads_the_home_of_a_lane_its_agent_view_hides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sol r2 P1 1 and 2: with the owner's login, the crewhub lead's codex lane (hidden in the
    login's agent view) starts as on main when it has no folder and with its folder when it has
    one; setup judges that folder before its first herdr call."""
    lead = Harness(tmp_path, monkeypatch, "boing", kind="codex")
    cli: Any = lead.cli
    _home, codex_home = home_with(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "login_active", lambda: True)
    # the real reader maps only errors; the harness's fake answers the admin key's road
    monkeypatch.setattr(
        cli, "admin_request", lambda api, method, path, body=None: api.request(method, path, body)
    )
    for folder in (None, str(codex_home)):
        monkeypatch.setattr(cli, "login_api", lambda folder=folder: (LoginServer(folder), {}))
        assert cli.saved_program_dir("boing", "codex") == folder
    server = LoginServer(f"{Path.home()}/missing")
    monkeypatch.setattr(cli, "validate_login_first", lambda: None)
    monkeypatch.setattr(cli, "setup_admin", lambda _args: cli.LoginAdmin(server))

    def herdr_asked(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("herdr was asked before the saved home was judged")

    for name in ("herdr_session_rows", "run_doctor", "herdr_agents", "herdr_agent_entry"):
        monkeypatch.setattr(cli, name, herdr_asked)
    steps = cli.run_setup(argparse.Namespace(session="s1", expect_lead=None, expect_session=None))
    assert steps[-1]["answer"] == "no_lane" and "does not exist" in steps[-1]["detail"]
    assert lead.calls == [] and any("lane-program-dir" in path for path in server.asked)


def trusting(home: Path, folder: Path) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    (home / "config.toml").write_text(f'[projects."{folder}"]\ntrust_level = "trusted"\n')


def test_trust_and_login_read_the_lanes_own_home_in_both_directions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR 3: the start judges the folder's trust and the login for the home the pane is told, never
    the caller's: an untrusting lane home refuses (the sentence names it, nothing is typed) although
    the caller's home trusts the folder; the reverse starts, with the login asked of that home."""
    home, codex_home = home_with(tmp_path, monkeypatch)
    work = home / "work"
    work.mkdir(mode=0o700)
    caller = tmp_path / "caller-home"
    trusting(caller, work)
    monkeypatch.setenv("CODEX_HOME", str(caller))
    asked: list[Any] = []

    def wire(lead: Harness) -> None:
        cli: Any = lead.cli
        monkeypatch.setattr(
            cli, "check_folder_trust", lambda k, c, d: cli._look_folder(k, c, d).answer
        )
        monkeypatch.setattr(cli, "check_login", lambda k, d: cli._look_login(k, d).answer)
        monkeypatch.setattr(cli, "host_program", lambda _kind: "/fake/codex")
        monkeypatch.setattr(
            cli,
            "_probe",
            lambda argv, *a, env=None, **k: asked.append(env) or (0, "Logged in using ChatGPT", ""),
        )

    refused = Harness(tmp_path / "r", monkeypatch, "boing", kind="codex")
    wire(refused)
    word, detail = start(refused, str(codex_home), str(work))
    assert word == "folder_untrusted" and f"codex home {codex_home}" in detail, detail
    assert f"CODEX_HOME={codex_home} codex" in detail
    assert not any(c[:2] in (["pane", "run"], ["agent", "start"]) for c in refused.calls)
    trusting(codex_home, work)
    (caller / "config.toml").write_text("")
    asked.clear()
    started = Harness(tmp_path / "s", monkeypatch, "boing", kind="codex")
    wire(started)
    started.reply = started.key_moves = True
    assert start(started, str(codex_home), str(work))[0] == "ok"
    assert f"export CODEX_HOME={codex_home}" in chain(started)
    assert asked and all(env is not None and env["CODEX_HOME"] == str(codex_home) for env in asked)
    cli: Any = started.cli
    asked.clear()  # no home: your own, as before (no environment of its own), and named
    assert (
        cli._look_login("codex", None, True).detail
        == f"logged in (codex home {caller}, your CODEX_HOME)"
    )
    assert asked == [None]


def test_the_doctor_judges_the_program_dir_it_is_given_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = Harness(tmp_path, monkeypatch, "boing", kind="codex")
    cli: Any = lead.cli
    home, codex_home = home_with(tmp_path, monkeypatch)
    given: list[Any] = []
    monkeypatch.setattr(cli, "run_doctor", lambda *a, **k: given.append(k) or [])
    for note in ("_look_homebrew", "_look_program_dirs", "_look_tailscale"):
        monkeypatch.setattr(cli, note, lambda: None)
    monkeypatch.setattr(cli, "_look_herdr_integrations", lambda _kinds: [])
    monkeypatch.setattr(cli, "print", lambda *_a, **_k: None, raising=False)

    def doctor(**flags: Any) -> int:
        base = dict(
            kind="codex", cwd=None, session=None, report=False, json=False, claude_config_dir=None
        )
        return int(cli.cmd_doctor(None, argparse.Namespace(**{**base, **flags})))

    doctor(program_dir=str(codex_home))
    assert given[-1]["program_dir"] == str(codex_home)
    for flags in (
        {"program_dir": f"{home}/missing"},
        {"program_dir": str(codex_home), "kind": "claude"},
    ):
        with pytest.raises(cli.CliError):
            doctor(**flags)
    assert len(given) == 1  # refused before anything was judged
    trusting(codex_home, home)
    assert cli._look_folder("codex", home, str(codex_home)) == (
        "codex folder",
        "ok",
        f"trusted (codex home {codex_home})",
    )


def test_a_codex_leads_skill_goes_into_its_judged_home_even_when_the_path_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The REAL install (Sol r1 on #1731): the skill is written through the descriptor the judge
    opened. The home is swapped for a link to another folder between the judge and the write: the
    skill still lands in the judged folder and nothing is made in the other one. A refused home
    installs nothing; no home keeps the default folder."""
    lead = Harness(tmp_path, monkeypatch, "boing", kind="codex")
    cli: Any = lead.cli
    home, codex_home = home_with(tmp_path, monkeypatch)
    other = home / "other"
    other.mkdir(mode=0o700)
    judged = home / ".codex-judged"
    real_open = cli.open_program_dir

    def judge_then_swap(*a: Any, **k: Any) -> Any:
        opened = real_open(*a, **k)
        codex_home.rename(judged)
        codex_home.symlink_to(other)
        return opened

    monkeypatch.setattr(cli, "open_program_dir", judge_then_swap)
    for saved, answer in ((str(codex_home), "ok"), (f"{home}/missing", "no_skill"), (None, "ok")):
        monkeypatch.setattr(cli, "saved_program_dir", lambda _n, _k, saved=saved: saved)
        if saved == f"{home}/missing":
            monkeypatch.setattr(cli, "open_program_dir", real_open)
        steps: list[dict[str, str]] = []
        cli._skill_step(steps, "codex", str(home), "boing")
        assert steps[-1]["answer"] == answer, (saved, steps[-1])
        if saved == str(codex_home):  # the line names the home's skills folder
            assert f"installed at {codex_home}/skills/crewhub-lead" in steps[-1]["detail"], steps[
                -1
            ]
    assert (judged / "skills" / "crewhub-lead").is_dir()
    assert list(other.iterdir()) == []  # nothing followed the swapped path
    assert (home / ".codex" / "skills" / "crewhub-lead").is_dir()  # no home: the default folder
    assert not (home / "missing").exists()


def test_setups_program_question_asks_codex_about_its_own_home_never_the_claude_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sol r2 P2 on #1731: with CLAUDE_CONFIG_DIR set, the program question judged codex's
    login in the claude folder (codex reads that argument as its home). Now claude is asked
    about the caller's account folder as before, codex about its own CODEX_HOME."""
    lead = Harness(tmp_path, monkeypatch, "boing", kind="codex")
    cli: Any = lead.cli
    home, codex_home = home_with(tmp_path, monkeypatch)
    claude_folder = home / ".claude-two"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_folder))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setattr(cli, "_look_program", lambda kind: cli.Check(kind, "ok", f"{kind} 1.0"))
    monkeypatch.setattr(cli, "host_program", lambda kind: f"/fake/{kind}")
    probed: dict[str, dict[str, str]] = {}

    def probe(argv: list[str], *a: Any, env: Any = None, **k: Any) -> Any:
        probed[Path(argv[0]).name] = dict(env if env is not None else os.environ)
        if argv[0].endswith("claude"):
            return 0, '{"loggedIn": true}', ""
        if argv[0].endswith("codex"):
            return 0, "Logged in using ChatGPT", ""
        return 0, "1 credentials", ""

    monkeypatch.setattr(cli, "_probe", probe)
    real_login, asked = cli._look_login, []
    monkeypatch.setattr(
        cli,
        "_look_login",
        lambda kind, d=None, **k: asked.append((kind, d)) or real_login(kind, d, **k),
    )
    monkeypatch.setattr(cli, "_ask", lambda _q, default: "codex")
    assert cli._ask_program() == "codex"
    assert ("claude", str(claude_folder)) in asked and ("codex", None) in asked
    assert probed["claude"]["CLAUDE_CONFIG_DIR"] == str(claude_folder)  # claude unchanged
    assert probed["codex"]["CODEX_HOME"] == str(codex_home)  # its own home, not the claude folder
