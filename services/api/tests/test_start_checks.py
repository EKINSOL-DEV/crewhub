"""CL-592.7 (E): the refusals a start decides before it makes anything, as plain functions: values in, the sentence or the answer out. No fake, no herdr, no disk."""

from pathlib import Path
from types import ModuleType

import pytest

from test_start_proof import load_crewhub


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    return load_crewhub()


def test_a_start_that_cannot_work_says_what_to_fix_before_anything_is_made(cli: ModuleType) -> None:
    spec = cli.StartSpec
    assert cli.refuse_usage(spec(name="boing", kind="claude", model="opus")) is None
    assert (
        cli.refuse_usage(spec(name="Bad Name", kind="claude", model="opus"))
        == "the agent name or the model is not a plain name"
    )
    assert (
        cli.refuse_usage(spec(name="boing", kind="claude", model="opus", where="diagonal"))
        == "--where is one of split, tab, space"
    )
    assert (
        cli.refuse_usage(spec(name="boing", kind="claude", model="opus", effort="hi there"))
        == "--effort is a plain word (what the program accepts)"
    )
    row = {"kind": "claude", "model": "opus", "efforts": ["low", "high"]}
    assert cli.refuse_effort("opus", "medium", row) == "opus takes --effort low, high"
    assert (
        cli.refuse_effort("opus", "low", row) is None
        and cli.refuse_effort("opus", "x", None) is None
    )
    assert cli.refuse_session("-x") == (
        "pass --session <the herdr session> (or set CREWHUB_HERDR_SESSION): a plain name that does not start with a hyphen"
    )
    assert cli.refuse_session("s1") is None
    assert cli.refuse_config_dir("rel/dir") == (
        "--claude-config-dir must be an absolute folder without '..' or control characters"
    )
    assert cli.refuse_config_dir(None) is None and cli.refuse_config_dir("/home/u/.c2") is None
    assert cli.refuse_bare_folder(True, None, False, "/work") == (
        "/work has no AGENTS.md in it or in any folder above it, so the worker would not know the rules of the repository or its lead's instructions. "
        "Start it in a worktree of the repository: `git -C <the repository> worktree add <a new folder> -b <a branch> origin/main`, then pass --cwd <that folder>. "
        "To start it in this folder anyway, pass --allow-bare-folder"
    )
    assert cli.refuse_bare_folder(True, "/work/AGENTS.md", False, "/work") is None
    assert cli.refuse_bare_folder(True, None, True, "/work") is None
    assert cli.refuse_bare_folder(False, None, False, "/work") is None


def test_the_doctor_words_answer_in_order_and_the_two_extra_reads_are_asked_only_when_needed(
    cli: ModuleType,
) -> None:
    asked: list[str] = []

    def herdr() -> bool:
        asked.append("herdr")
        return True

    def refusal() -> str | None:
        asked.append("refusal")
        return "claude is not run: its link is refused"

    ok = ("ok", "ok", "ok")
    assert cli.doctor_answer("claude", "/w", "s1", True, ok, herdr, refusal) is None and asked == []
    run = "`crewhub doctor --kind claude --cwd /w --session s1` says why"
    assert cli.doctor_answer(
        "claude", "/w", "s1", False, ("no_herdr", "ok", "ok"), herdr, refusal
    ) == (
        "no_herdr",
        run,
        {},
    )
    assert asked == []  # not a lead start: herdr is not asked a second time
    no_session = cli.doctor_answer(
        "claude", "/w", "s1", True, ("no_herdr", "ok", "ok"), herdr, refusal
    )
    assert no_session == (
        "no_session",
        "herdr session s1 is not running (host watch never starts a session): run this in your terminal:\n    crewhub setup --session s1",
        {},
    )
    assert asked == ["herdr"]
    assert cli.doctor_answer(
        "claude", "/w", "s1", True, ("ok", "no_program", "ok"), herdr, refusal
    ) == (
        "no_program",
        "claude is not run: its link is refused",
        {},
    )
    assert asked == ["herdr", "refusal"]  # the sentence is read only for `no_program`
    assert cli.doctor_answer(
        "claude", "/w", "s1", True, ("ok", "ok", "no_login"), herdr, refusal
    ) == (
        "no_login",
        run,
        {},
    )
    assert asked == ["herdr", "refusal"]
    assert cli.lead_key_answer("boing", Path("/keys"), True) is None
    assert cli.lead_key_answer("boing", Path("/keys"), False) == (
        "no_key",
        "the key file agent-boing.key is not in /keys: `lead start` never makes or registers a key",
        {},
    )


def test_an_untrusted_folder_says_what_the_person_does_and_any_other_word_sends_them_to_the_doctor(
    cli: ModuleType,
) -> None:
    asked: list[str] = []

    def text() -> str:
        asked.append("text")
        return "trust the folder like this"

    assert (
        cli.api_trust_answer("claude", "/w", "s1", False, ("ok", "ok"), text) is None
        and asked == []
    )
    assert cli.api_trust_answer("claude", "/w", "s1", False, ("ok", "folder_untrusted"), text) == (
        "folder_untrusted",
        "trust the folder like this",
        {},
    )
    assert asked == ["text"]
    lead = cli.api_trust_answer("claude", "/w", "s1", True, ("ok", "folder_untrusted"), text)
    assert lead == (
        "folder_untrusted",
        "claude has not been told to trust the folder /w: trust it once by hand (start claude there and choose Yes), then start the lead again. Nothing was started.",
        {},
    )
    assert asked == ["text"]  # the lead road has its own sentence and never asks for the other
    assert cli.api_trust_answer("claude", "/w", "s1", True, ("no_api", "ok"), text) == (
        "no_api",
        "`crewhub doctor --kind claude --cwd /w --session s1` says why",
        {},
    )


def test_a_lead_start_by_hand_prints_its_whole_sentence_and_herdrs_own_text_keeps_its_bound(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-740 (2): the lead road's sentence reached a person cut at 100 characters. `start_lead` has no `io` of its own: its one call into the road (`agent_start`) is the fake."""
    lane = {"session": "s1", "kind": "claude", "model": "opus", "cwd": "/home/alice/Work/acme-site"}
    trust = cli.lead_untrusted_sentence("claude", lane["cwd"])
    answers: list[object] = [("folder_untrusted", trust, {})]

    def road(spec: object) -> object:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(cli, "agent_start", road)

    assert cli.start_lead("cw-lead", lane) == ("folder_untrusted", None)
    assert len(trust) > 100 and capsys.readouterr().err == f"crewhub: {trust}\n"

    _, herdr_text = cli.herdr_refusal(
        '{"error": {"code": "weird", "message": "' + "x" * 500 + '"}}'
    )
    answers.append(
        cli.Answer("no_herdr", "herdr refused: agent start (weird)", code="weird", text=herdr_text)
    )
    assert cli.start_lead("cw-lead", lane) == ("no_herdr", None)
    assert (
        capsys.readouterr().err
        == "crewhub: herdr refused: agent start (weird) (herdr: " + "x" * 300 + ")\n"
    )

    answers.append(("start_unproven", "y" * 1200, {}))
    cli.start_lead("cw-lead", lane)
    assert capsys.readouterr().err == "crewhub: " + "y" * 999 + "…\n"
    assert cli._detail("z" * 200) == "z" * 100  # every other caller keeps its 100


def test_a_refused_lead_start_names_the_pane_it_left_open_once_whole_and_only_as_ids(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-740 (3): the skill step refused after the pane existed; the pane stayed and nobody was told. Nothing closes it (CL-553): the line names it, after the sentence, never cut."""
    lane = {"session": "s1", "kind": "claude", "model": "opus", "cwd": "/home/alice/Work/acme-site"}
    runs: list[tuple[object, object]] = []

    def road(spec: object) -> tuple[str, str, dict[str, object]]:
        pane, answer = runs.pop(0)
        spec.start_result.pane = spec.pane if pane is None else pane  # type: ignore[attr-defined]  # the start's pane: made by it, or the one a person gave
        if isinstance(answer, Exception):
            raise answer
        return answer  # type: ignore[return-value]

    monkeypatch.setattr(cli, "agent_start", road)
    left = "; the pane w1:p1 (herdr session s1) is left open"
    skill = "crewhub-project-lead was NOT installed: /home/alice/Work/acme-site/.claude/skills could not be looked at"
    runs.append(("w1:p1", cli.Answer("no_skill", skill)))
    assert cli.start_lead("cw-lead", lane) == ("start_unproven", None)
    assert capsys.readouterr().err == f"crewhub: {skill}{left}\n"

    runs.append(
        ("w1:p1", ("start_unproven", "y" * 1200, {}))
    )  # a sentence over the limit: the sentence is cut, the notice is whole
    cli.start_lead("cw-lead", lane)
    assert capsys.readouterr().err == "crewhub: " + "y" * 999 + "…" + left + "\n"

    runs.append(
        (None, cli.Answer("no_skill", skill))
    )  # a pane the person GAVE: not called made by this start
    cli.start_lead("cw-lead", lane, pane="w4:p2")
    assert (
        capsys.readouterr().err
        == f"crewhub: {skill}; the pane w4:p2 (herdr session s1) is left open\n"
    )

    named = "the agent in pane w1:p1 could not be confirmed as cw-lead just before the proof line, so nothing was typed into it; it stays where it is"
    near = "herdr does not list cw-lead after its start, so nothing was typed into pane w1:p10"
    for pane, session, answer, err in (
        (
            "w1:p1",
            "s1",
            ("start_unproven", named, {"pane": "w1:p1"}),
            f"crewhub: {named}\n",
        ),  # already named: not twice
        (
            "w1:p1",
            "s1",
            ("start_unproven", near, {}),
            f"crewhub: {near}{left}\n",
        ),  # w1:p10 is not w1:p1
        (
            "w1:p1",
            "-x",
            ("start_unproven", near, {}),
            f"crewhub: {near}; the pane w1:p1 is left open\n",
        ),  # a session name that is not plain: left out
        (
            "w1:p1 x",
            "s1",
            ("start_unproven", near, {}),
            f"crewhub: {near}\n",
        ),  # not of herdr's shape: nothing added
        (
            "w1:p1",
            "s1",
            ("ok", "cw-lead answered `crewhub me` as cw-lead", {"pane": "w1:p1"}),
            "crewhub: cw-lead answered `crewhub me` as cw-lead\n",
        ),
    ):
        runs.append((pane, answer))
        cli.start_lead("cw-lead", {**lane, "session": session})
        assert capsys.readouterr().err == err


class _PastTheTrustCheckError(Exception):
    """The start asked for an effect that comes AFTER the folder's trust check: the check let it through."""


class _TrustIO:
    """A `StartIO` for a lead start up to its folder-trust check: every check before it answers `ok`, the trust check and its sentence are the REAL ones (over the test's own account folders), and the
    first effect after it stops the start."""

    BEFORE = {
        "listed_models": [],
        "new_nonce": "0badc0de",
        "claude_settings_path": Path("/nonexistent/settings.json"),
        "login_active": False,
        "socket_path": "/run/x.sock",
        "find_agents_md": None,
        "key_file_there": True,
        "check_herdr": "ok",
        "check_program": "ok",
        "check_login": "ok",
        "agent_path_prefix": [],
        "folder_exists": True,
        "can_make_folder": False,
        "check_api": "ok",
        "monotonic": 0.0,
    }  # every verb `_agent_start` asks before the trust check, in its order (`look_command` below)

    def __init__(self, cli: ModuleType, cwd: str) -> None:
        self.cli, self.cwd = cli, cwd

    def default_agent_cwd(self, spec: object) -> str:
        return self.cwd

    def look_command(self) -> object:
        return self.cli.Check("crewhub command", "ok", "")

    def check_folder_trust(self, kind: str, cwd: str, config_dir: str | None) -> str:
        return self.cli.check_folder_trust(kind, cwd, config_dir)

    def untrusted_folder_text(
        self, kind: str, cwd: str, config_dir: str | None, clear_caller: bool
    ) -> str:
        return self.cli.untrusted_folder_text(kind, cwd, config_dir, clear_caller)

    def __getattr__(self, verb: str) -> object:
        if verb in self.BEFORE:
            return lambda *a, **k: self.BEFORE[verb]
        raise _PastTheTrustCheckError(verb)


class _MadeFolderIO(_TrustIO):
    """The same start, for a lead folder that is NOT there yet and is made (the lane runner's `make_folder`): the pre-check is skipped, the pane is placed, the folder made, and the SECOND trust check judges
    it; the first effect after that check stops the start."""

    def __init__(self, cli: ModuleType, cwd: str) -> None:
        super().__init__(cli, cwd)
        self.made = False

    def folder_exists(self, cwd: str) -> bool:
        return self.made

    def can_make_folder(self, cwd: str) -> bool:
        return True

    def herdr_agents(self, session: str) -> list[object]:
        return []

    def running_elsewhere(self, name: str, session: str) -> None:
        return None

    def existing_ancestor(self, cwd: str) -> str:
        return str(Path(cwd).parent)

    def place_pane(self, *a: object) -> str:
        return "w1:p1"

    def ensure_agent_folder(self, cwd: str) -> None:
        Path(cwd).mkdir()
        self.made = True


def test_a_folder_is_judged_for_the_account_its_pane_runs_on_never_the_callers_in_both_directions(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CL-740 (1): `--claude-config-dir` names the lane's account; the trust check read the CALLER's (CLAUDE_CONFIG_DIR, else HOME). Made-up accounts under the test's own folder: never a real config
    folder. Each case makes the WRONG account trust the folder, so reading it would fail the test."""
    work, caller, lane, odd = (
        tmp_path / "work",
        tmp_path / "caller-account",
        tmp_path / "lane-account",
        tmp_path / "acc:=sh",
    )
    for folder in (work, caller, lane, odd):
        folder.mkdir()
    monkeypatch.setenv(
        "HOME", str(tmp_path)
    )  # the standard account's record: tmp_path/.claude.json
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(caller))
    spec = cli.StartSpec(
        name="cw-lead",
        kind="claude",
        model="opus",
        session="s1",
        cwd=str(work),
        lead_start=True,
        claude_config_dir=str(lane),
    )

    def trust(account: Path, trusted: bool, folder: Path = work) -> None:
        (account / ".claude.json").write_text(
            cli.json.dumps({"projects": {str(folder): {"hasTrustDialogAccepted": trusted}}})
        )

    def goes_past(start: object, io: object, next_verb: str) -> None:
        with pytest.raises(_PastTheTrustCheckError) as went_on:
            cli.agent_start(start, io)
        assert went_on.value.args == (
            next_verb,
        )  # the ONE effect that comes right after the trust check

    trust(
        caller, True
    )  # the caller's account trusts the folder, the lane's does not: today's false ok
    trust(lane, False)
    assert cli.agent_start(spec, _TrustIO(cli, str(work))) == (
        "folder_untrusted",
        f"claude (account folder {lane}) has not been told to trust the folder {work}: trust it once by hand (start claude there with `CLAUDE_CONFIG_DIR={lane} claude` and choose Yes), then start the lead again. Nothing was started.",
        {},
    )
    trust(
        caller, False
    )  # the lane's account trusts it, the caller's does not: today's false folder_untrusted
    trust(lane, True)
    with pytest.raises(_PastTheTrustCheckError) as went_on:
        cli.agent_start(spec, _TrustIO(cli, str(work)))
    assert went_on.value.args == (
        "herdr_agents",
    )  # the first effect after the trust check: the pane step

    standard = cli.dataclasses.replace(
        spec, claude_config_dir=None, account_pinned=True
    )  # a saved lane on the standard account (HOME); the caller's shell names another account
    trust(caller, True)
    trust(tmp_path, False)
    assert cli.agent_start(standard, _TrustIO(cli, str(work))) == (
        "folder_untrusted",
        f"claude (the standard account) has not been told to trust the folder {work}: trust it once by hand (start claude there with `env -u CLAUDE_CONFIG_DIR claude` and choose Yes), then start the lead again. Nothing was started.",
        {},
    )  # the printed command, run in that shell, trusts it for the standard account
    trust(caller, False)
    trust(tmp_path, True)
    goes_past(standard, _TrustIO(cli, str(work)), "herdr_agents")
    assert (
        cli.doctor_hint("claude", str(work), "s1", None, True)
        == f"`env -u CLAUDE_CONFIG_DIR crewhub doctor --kind claude --cwd {work} --session s1` says why"
    )
    assert cli.lead_untrusted_sentence("claude", str(work)) == cli.lead_untrusted_sentence(
        "claude", str(work), None, False
    )  # no variable in the shell: the words of before
    assert "env -u" not in cli.doctor_hint("claude", str(work), "s1")

    made = tmp_path / "made"  # the SECOND trust call: a lead folder made by this start
    runner = cli.dataclasses.replace(spec, cwd=str(made), make_folder=True, where="space")
    trust(caller, True, made)
    trust(lane, False, made)
    assert cli.agent_start(runner, _MadeFolderIO(cli, str(made)))[:2] == (
        "folder_untrusted",
        f"claude (account folder {lane}) has not been told to trust the folder {made}: trust it once by hand (start claude there with `CLAUDE_CONFIG_DIR={lane} claude` and choose Yes), then start the lead again. Nothing was started.",
    )
    made.rmdir()
    trust(caller, False, made)
    trust(lane, True, made)
    goes_past(runner, _MadeFolderIO(cli, str(made)), "record_pane")

    assert (
        cli.lead_untrusted_sentence("claude", str(work), str(odd)).count(
            f"`CLAUDE_CONFIG_DIR='{odd}' claude`"
        )
        == 1
    )  # one shell word: zsh would expand `=sh` after the `:`
    assert cli.doctor_hint("claude", str(work), "s1", str(odd)).endswith(
        f"--claude-config-dir '{odd}'` says why"
    )
    trust(lane, True)
    trust(tmp_path, True)
    folder = cli._look_folder(
        "claude", str(work), str(lane)
    )  # the doctor names the account it judged
    assert folder == cli.Check("claude folder", "ok", f"trusted (account folder {lane})")
    assert cli._look_folder("claude", str(work), str(odd)).detail.endswith(
        f"start `CLAUDE_CONFIG_DIR='{odd}' claude` once in it and choose Yes (the first choice)"
    )
    (tmp_path / ".claude.json").write_text(
        cli.json.dumps({"projects": {}})
    )  # the doctor, for the standard account, of a folder it does not trust: the command that is right in ANY shell
    assert cli._look_folder("claude", str(work), None) == cli.Check(
        "claude folder",
        "folder_untrusted",
        "claude has not been told to trust this folder (the standard account, ~/.claude.json): start `env -u CLAUDE_CONFIG_DIR claude` once in it and choose Yes (the first choice)",
    )
    trust(tmp_path, True)
    assert cli._look_folder("claude", str(work), None).detail.startswith(
        "trusted (the standard account, ~/.claude.json)"
    )

    monkeypatch.setenv(
        "CLAUDE_CONFIG_DIR", "/home/x\nnot a folder"
    )  # the doctor's account from the environment: the start's rule, the start's sentence
    doctor = cli.argparse.Namespace(
        kind="claude", report=False, cwd=str(work), session=None, json=False, claude_config_dir=None
    )
    monkeypatch.setattr(
        cli, "run_doctor", lambda *a, **k: pytest.fail("the doctor ran its checks")
    )  # refused BEFORE any check (and never a real tool)
    with pytest.raises(
        cli.CliError,
        match="--claude-config-dir must be an absolute folder without '..' or control characters",
    ):
        cli.cmd_doctor(None, doctor)


def test_the_lane_runners_printed_commands_are_right_for_the_callers_shell_not_the_lanes_environment(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CL-740 (1), review round 2: `LaneRealIO.start` sets (or REMOVES) CLAUDE_CONFIG_DIR for the duration of the start; the commands the start prints are typed in the CALLER's shell, which it puts back.
    Through the real wrapper (`lane start` → `LaneRealIO.start` → `start_lead` → `agent_start`); only the start's effects are a fake `io`."""
    work, other = tmp_path / "work", tmp_path / "other-account"
    work.mkdir()
    other.mkdir()
    monkeypatch.setenv(
        "HOME", str(tmp_path)
    )  # the standard account's record (the lane's account 1)
    config = cli.lane_module().LaneConfig(accounts={1: None})
    lane = {
        "account": 1,
        "session": "s1",
        "lead": "cw-lead",
        "cwd": str(work),
        "model": "opus",
        "effort": None,
        "where": None,
        "request": None,
        "project_root": None,
    }
    doctor = f"crewhub doctor --kind claude --cwd {work} --session s1` says why"

    def run(api: str, shell: str | None) -> str:
        if shell is None:
            monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", shell)
        io = _TrustIO(cli, str(work))
        io.BEFORE = {**_TrustIO.BEFORE, "check_api": api}
        monkeypatch.setattr(cli, "RealStartIO", lambda: io)
        word, detail, _ = cli.LaneRealIO(None, 60.0).start(lane, config)
        assert (
            cli.os.environ.get("CLAUDE_CONFIG_DIR") == shell
        )  # the caller's environment is put back
        assert capsys.readouterr().err == f"crewhub: {detail}\n"
        return f"{word}: {detail}"

    (tmp_path / ".claude.json").write_text(
        cli.json.dumps({"projects": {}})
    )  # the standard account does not trust the folder
    assert run("no_api", str(other)) == f"no_api: `env -u CLAUDE_CONFIG_DIR {doctor}"
    assert run("ok", str(other)) == (
        f"folder_untrusted: claude (the standard account) has not been told to trust the folder {work}: trust it once by hand (start claude there with `env -u CLAUDE_CONFIG_DIR claude` and choose Yes), then start the lead again. Nothing was started."
    )
    assert (
        run("no_api", None) == f"no_api: `{doctor}"
    )  # no variable in the caller's shell: main's bytes
    assert (
        run("ok", None) == f"folder_untrusted: {cli.lead_untrusted_sentence('claude', str(work))}"
    )
    assert cli.lead_untrusted_sentence("claude", str(work)) == (
        f"claude has not been told to trust the folder {work}: trust it once by hand (start claude there and choose Yes), then start the lead again. Nothing was started."
    )


def test_a_doctor_of_codex_or_opencode_runs_as_before_whatever_claudes_variable_says(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CL-740 (1), review round 2: the caller's CLAUDE_CONFIG_DIR is held to the start's rule only when the doctor judges claude; codex and opencode never use a claude account."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "relative/not-a-folder")
    ran: list[object] = []
    monkeypatch.setattr(cli, "run_doctor", lambda *a, **k: ran.append(a) or [])
    for note in (
        "_look_homebrew",
        "_look_program_dirs",
        "_look_tailscale",
    ):  # the notes of the machine: no real tool in a test
        monkeypatch.setattr(cli, note, lambda: None)
    monkeypatch.setattr(
        cli, "_look_herdr_integrations", lambda kinds: []
    )  # CL-578.1: no real herdr
    for kind in ("codex", "opencode"):
        assert (
            cli.cmd_doctor(
                None,
                cli.argparse.Namespace(
                    kind=kind,
                    report=False,
                    cwd=str(tmp_path),
                    session=None,
                    json=True,
                    claude_config_dir=None,
                ),
            )
            == cli.EXIT_OK
        )
    assert [a[0] for a in ran] == [("codex",), ("opencode",)]
    with pytest.raises(cli.CliError, match="--claude-config-dir must be an absolute folder"):
        cli.cmd_doctor(
            None,
            cli.argparse.Namespace(
                kind="claude",
                report=False,
                cwd=str(tmp_path),
                session=None,
                json=True,
                claude_config_dir=None,
            ),
        )


def test_the_login_is_asked_of_exactly_the_account_the_pane_is_told_and_only_its_yes_or_no_is_read(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CL-740 (5): `claude auth status` ran with the CALLER's environment, so a lane on another account was judged by the caller's login. No real claude: `subprocess.run` is a fake that answers per
    the CLAUDE_CONFIG_DIR of the environment it is handed; the two accounts are made-up folder names under the test's own folder."""
    caller, lane, work = (
        str(tmp_path / "caller-account"),
        str(tmp_path / "lane-account"),
        tmp_path / "work",
    )
    work.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", caller)
    monkeypatch.setenv("SOME_OTHER_SETTING", "kept as it is")
    logged_in: dict[str | None, bool] = {}
    handed: list[dict[str, str] | None] = []

    def run(argv: list[str], **kw: object) -> object:
        env = kw.get("env")
        handed.append(dict(env) if isinstance(env, dict) else None)
        account = (env if isinstance(env, dict) else cli.os.environ).get("CLAUDE_CONFIG_DIR")
        answer = {
            "loggedIn": logged_in[account],
            "email": "someone@example.invalid",
            "orgName": "Some Org",
        }  # what else claude may say: never read
        return cli.subprocess.CompletedProcess(argv, 0, cli.json.dumps(answer).encode(), b"")

    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli, "host_program", lambda kind: "/fake/bin/claude")
    before = dict(cli.os.environ)
    others = {key: value for key, value in before.items() if key != "CLAUDE_CONFIG_DIR"}

    logged_in.update(
        {caller: True, lane: False}
    )  # the caller is logged in, the pane's account is not: today's false ok
    assert cli.check_login("claude", lane) == "not_logged_in"
    assert handed.pop() == {
        **others,
        "CLAUDE_CONFIG_DIR": lane,
    }  # the whole environment: only that one variable differs
    logged_in.update({caller: False, lane: True})  # the other way round: today's false refusal
    assert cli.check_login("claude", lane) == "ok"
    assert handed.pop() == {**others, "CLAUDE_CONFIG_DIR": lane}
    logged_in[None] = (
        True  # the standard account: the variable is REMOVED, as `unset` does in the pane
    )
    assert cli.check_login("claude", None) == "ok" and handed.pop() == others
    assert (
        cli.check_login("claude", caller) == "not_logged_in" and handed.pop() is None
    )  # the caller's own account: the probe is made as before
    assert dict(cli.os.environ) == before  # the caller's environment is never changed

    logged_in[lane] = False
    doctor = cli._look_login("claude", lane, say_account=True)
    assert doctor == cli.Check(
        "claude login",
        "not_logged_in",
        f"claude (account folder {lane}) is not logged in: run this in a terminal:\n    CLAUDE_CONFIG_DIR={lane} claude auth login",
    )
    logged_in[lane] = True
    assert (
        cli._look_login("claude", lane, say_account=True).detail
        == f"logged in (account folder {lane})"
    )  # nothing else of the account (no email, no organisation)

    assert (
        cli._look_login("claude", lane).detail == "logged in"
    )  # setup's own doctor keeps its words (and prints no account from the environment)
    monkeypatch.setattr(cli, "run_doctor", lambda *a, **k: pytest.fail("the doctor ran its checks"))
    monkeypatch.setenv(
        "CLAUDE_CONFIG_DIR", "/home/x\nnot a folder"
    )  # the doctor now PRINTS the account of its login line too: held to the start's rule also without --cwd
    with pytest.raises(cli.CliError, match="--claude-config-dir must be an absolute folder"):
        cli.cmd_doctor(
            None,
            cli.argparse.Namespace(
                kind="claude",
                report=False,
                cwd=None,
                session=None,
                json=True,
                claude_config_dir=None,
            ),
        )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", caller)

    class LoginIO(_TrustIO):
        def check_login(self, kind: str, config_dir: str | None) -> str:
            return self.cli.check_login(kind, config_dir)

    (tmp_path / "lane-account").mkdir()
    (tmp_path / "lane-account" / ".claude.json").write_text(
        cli.json.dumps({"projects": {str(work): {"hasTrustDialogAccepted": True}}})
    )
    spec = cli.StartSpec(
        name="cw-lead",
        kind="claude",
        model="opus",
        session="s1",
        cwd=str(work),
        lead_start=True,
        claude_config_dir=lane,
    )
    logged_in.update({caller: True, lane: False})
    assert cli.agent_start(spec, LoginIO(cli, str(work))) == (
        "not_logged_in",
        f"`crewhub doctor --kind claude --cwd {work} --session s1 --claude-config-dir {lane}` says why",
        {},
    )
    logged_in.update({caller: False, lane: True})
    with pytest.raises(_PastTheTrustCheckError) as went_on:
        cli.agent_start(spec, LoginIO(cli, str(work)))
    assert went_on.value.args == (
        "herdr_agents",
    )  # past the login AND the trust check: the pane step


def test_the_doctors_login_command_is_right_in_any_shell_and_an_empty_variable_is_not_the_standard_accounts(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CL-740 (5), review round 1: the logged-out account's command, run as printed in the person's shell, logs in THAT account; the probe of the standard account never inherits the variable, not even
    empty; the caller's environment is unchanged also when the probe cannot run. A fake `subprocess.run`, no real claude."""
    odd = str(
        tmp_path / "acc:=sh"
    )  # zsh would expand `=sh` after the `:` in an assignment that shlex.quote leaves bare
    handed: list[dict[str, str] | None] = []
    logged_in: dict[str | None, bool] = {odd: False, None: False, "": False}
    raises = [False]

    def run(argv: list[str], **kw: object) -> object:
        if raises[0]:
            raise OSError("claude could not be started")
        env = kw.get("env")
        handed.append(dict(env) if isinstance(env, dict) else None)
        account = (env if isinstance(env, dict) else cli.os.environ).get("CLAUDE_CONFIG_DIR")
        return cli.subprocess.CompletedProcess(
            argv, 0, cli.json.dumps({"loggedIn": logged_in[account]}).encode(), b""
        )

    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli, "host_program", lambda kind: "/fake/bin/claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "caller-account"))
    assert cli._look_login("claude", odd, say_account=True).detail == (
        f"claude (account folder {odd}) is not logged in: run this in a terminal:\n    CLAUDE_CONFIG_DIR='{odd}' claude auth login"
    )
    assert (
        cli._look_login("claude", None, say_account=True).detail
        == (
            "claude (the standard account) is not logged in: run this in a terminal:\n    env -u CLAUDE_CONFIG_DIR claude auth login"
        )
    )  # the doctor may run with the variable cleared (the start's own hint says so): the command is right in any shell

    monkeypatch.setenv(
        "CLAUDE_CONFIG_DIR", ""
    )  # set, but EMPTY: the pane of the standard account is told `unset`, so the probe must not see it either
    before = dict(cli.os.environ)
    assert cli.check_login("claude", None) == "not_logged_in"
    assert handed.pop() == {
        key: value for key, value in before.items() if key != "CLAUDE_CONFIG_DIR"
    }

    raises[0] = (
        True  # the probe cannot run: as on main, the login is "not checked" (ok), and the caller's environment is unchanged
    )
    assert cli._look_login("claude", odd) == cli.Check(
        "claude login", "ok", "login not checked: the program's answer was not readable"
    )
    assert dict(cli.os.environ) == before
