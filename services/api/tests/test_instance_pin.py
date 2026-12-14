"""CL-788. The installation pin selects lane sessions and only the gate and export folders."""

from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import crewhub as cli
import crewhub_export_watch as export
import crewhub_host as host
import crewhub_input
import instance
import pytest

from test_herdr_program_rule import load_script

EXPECTED_DEFAULT = "crewhub"
HOME = Path("/home/user")
STATE = HOME / ".local/state"
EXPORT_ARGS = ["--cfg-dir", "cfg", "--ops-dir", "ops", "--notify", "agent"]
LANE = load_script("lane-watch", "pin_lane_watch")
CLIENT = LANE.load_client()
POSTMAN = load_script("postman-watch", "pin_postman_watch")
DONE = load_script("done-lanes", "pin_done_lanes")
PROBE = load_script("team-probe.py", "pin_team_probe")


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CHL_INSTANCE",
        "HERDR_SESSION",
        "POSTMAN_HERDR_SESSION",
        "CHL_LANE_SESSIONS",
        "CHL_GATE_STATE_ROOT",
        "CHL_LANE_SPOOL",
        "XDG_STATE_HOME",
        "CHL_TEAM_SESSIONS",
        "POSTMAN_WATCH_STATE",
        "POSTMAN_RECEIPTS_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(HOME))
    monkeypatch.setenv("CHL_LANE_WATCH_HOST", "example")
    monkeypatch.setenv("POSTMAN_MODE", "lane")
    monkeypatch.setattr(export.socket, "gethostname", lambda: "example")
    monkeypatch.setattr(cli, "input_module", object)
    monkeypatch.setattr(POSTMAN, "load_client", lambda: cli)
    monkeypatch.setattr(cli, "check_herdr_program", lambda: None)
    monkeypatch.setattr(cli, "agent_name", lambda: "postman")
    monkeypatch.setattr(cli, "Api", Mock())
    monkeypatch.setattr(POSTMAN, "Nudger", Mock())
    monkeypatch.setattr(POSTMAN, "check", Mock())


def lane_commands(
    monkeypatch: pytest.MonkeyPatch, flag: str | None, show: str, worker: str
) -> None:
    args = Namespace(session=flag, name="worker", text=["hello"])
    assert cli._lane_args(args)[0] == show
    send = Mock(side_effect=OSError)
    monkeypatch.setattr(cli, "run_herdr", send)
    with pytest.raises(cli.CliError, match="could not send"):
        cli.cmd_lane_prompt(None, args)
    assert send.call_args.args[0][:2] == ["--session", worker]
    target = Mock(side_effect=cli.CliError("stop here"))
    monkeypatch.setattr(cli, "_worker_target", target)
    with pytest.raises(cli.CliError, match="stop here"):
        cli.cmd_worker_close(SimpleNamespace(agent="example-lead"), args)
    assert target.call_args.args[-1] == worker


@pytest.mark.parametrize("pin", [None, "ekinsol", "probe-x"])
def test_installation(monkeypatch: pytest.MonkeyPatch, pin: str | None) -> None:
    if pin is not None:
        monkeypatch.setenv("CHL_INSTANCE", pin)
    name = pin or EXPECTED_DEFAULT
    lane_commands(monkeypatch, None, name, name)
    assert POSTMAN.main(["--once"]) == 0
    assert POSTMAN.Nudger.call_args.args[2] == name
    assert POSTMAN.state_path() == HOME / "Work/crewhub-loops-data/postman/watch-state.json"
    assert LANE.configuration(CLIENT) == ([name], "example", STATE / "crewhub/lane-spool.jsonl")
    args = export.parse(EXPORT_ARGS)
    assert args.session == name
    assert Path(args.state_dir) == STATE / name / "verify-export-watch"
    assert host.gate_state_root() == STATE / name
    assert HOME.joinpath(*cli.CLONE_LOCK_PARTS) == STATE / "crewhub/locks"
    assert crewhub_input.key_path() == STATE / "crewhub/probe-input.key"
    assert Path(DONE.DEFAULT_MEMO).expanduser() == STATE / "crewhub/done-lanes.json"
    assert PROBE.session_names(Mock(herdr_session_rows=Mock(return_value=[])), lambda: 1) == [
        "default"
    ]
    assert PROBE.INPUT_KEY_NAME == "probe-input.key"


def test_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHL_INSTANCE", "probe-x")
    monkeypatch.setenv("POSTMAN_HERDR_SESSION", "mail")
    monkeypatch.setenv("HERDR_SESSION", "work")
    monkeypatch.setenv("CHL_LANE_SESSIONS", "one,two")
    monkeypatch.setenv("CHL_GATE_STATE_ROOT", "/home/user/gate")
    lane_commands(monkeypatch, None, "mail", "work")
    lane_commands(monkeypatch, "chosen", "chosen", "chosen")
    assert POSTMAN.main(["--once"]) == 0
    assert POSTMAN.Nudger.call_args.args[2] == "mail"
    assert LANE.configuration(CLIENT)[0] == ["one", "two"]
    args = export.parse([*EXPORT_ARGS, "--session", "export", "--state-dir", "custom"])
    assert (args.session, args.state_dir) == ("export", "custom")
    assert host.gate_state_root() == HOME / "gate"


@pytest.mark.parametrize("bad", ["", "a/b", "..", "A", "a" * 33, "-x"])
def test_bad_pin_is_never_a_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    monkeypatch.setenv("CHL_INSTANCE", bad)
    with pytest.raises(ValueError, match="CHL_INSTANCE"):
        instance.instance_name({"CHL_INSTANCE": bad})
    with pytest.raises(cli.CliError, match="CHL_INSTANCE"):
        cli.lane_session(None, "HERDR_SESSION")
    with pytest.raises(LANE.ConfigProblem, match="CHL_INSTANCE"):
        LANE.configuration(CLIENT)
    with pytest.raises(host.Usage, match="installation name") as error:
        host.gate_state_root()
    assert "must match" in host.redact(str(error.value))
    assert POSTMAN.main(["--once"]) == 3
    assert "CHL_INSTANCE" in capsys.readouterr().err
    assert export.main(EXPORT_ARGS) == 2
    assert "CHL_INSTANCE" in capsys.readouterr().err


def test_shell_probe_keeps_discovery_and_its_fixed_input_parser() -> None:
    script = (Path(__file__).resolve().parents[3] / "scripts/team-probe.sh").read_text()
    assert '[ -n "${CHL_TEAM_SESSIONS:-}" ]' in script
    assert "[ ${#sessions[@]} -gt 0 ] || sessions=(default)" in script
    assert "/../clients/crewhub_input.py" in script
