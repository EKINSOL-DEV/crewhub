"""CL-788. The installation pin selects lane sessions and only the gate and export folders."""

import os
import stat
import sys
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import crewhub as cli
import crewhub_export_watch as export
import crewhub_host as host
import crewhub_input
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
INSTANCE_FILE = str(Path(cli.__file__).resolve().parent / "instance.py")
# Read once at collection, beside the scripts loaded above: the test itself only judges this text.
PROBE_SH = (Path(__file__).resolve().parents[3] / "scripts/team-probe.sh").read_text()


class LockDisk:
    """Just enough of `os` for `open_lock_folder`: a descriptor stands for a path; nothing touches the disk."""

    O_RDONLY, O_DIRECTORY, O_NOFOLLOW, O_CLOEXEC = (
        os.O_RDONLY,
        os.O_DIRECTORY,
        os.O_NOFOLLOW,
        os.O_CLOEXEC,
    )

    def __init__(self) -> None:
        self.paths: dict[int, Path] = {}

    def walk(self, directory: Path) -> int:
        fd = len(self.paths) + 3
        self.paths[fd] = directory
        return fd

    def mkdir(self, part: str, mode: int, dir_fd: int) -> None:
        pass

    def open(self, part: str, flags: int, dir_fd: int) -> int:
        return self.walk(self.paths[dir_fd] / part)

    def close(self, fd: int) -> None:
        pass

    def fstat(self, fd: int) -> SimpleNamespace:
        return SimpleNamespace(st_uid=os.getuid(), st_mode=stat.S_IFDIR | 0o700)

    def getuid(self) -> int:
        return os.getuid()


def clone_lock_folder(monkeypatch: pytest.MonkeyPatch) -> Path:
    disk = LockDisk()
    with monkeypatch.context() as patch:
        patch.setattr(cli.hostpath, "check_ancestry", lambda path: None)
        patch.setattr(cli, "walk_to_directory", disk.walk)
        patch.setattr(cli, "os", disk)
        return disk.paths[cli.open_lock_folder()]


def memo_path(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Resolve the default memo in a home with no symlinks or existing memo directory."""

    class MemoPath(Path):
        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return False

    paths = SimpleNamespace(abspath=os.path.abspath, realpath=os.fspath)
    with monkeypatch.context() as patch:
        patch.setattr(DONE, "os", SimpleNamespace(path=paths))
        patch.setattr(DONE, "Path", MemoPath)
        return DONE.memo_path(None)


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
    # No cached module: the host's and the CLI's own sibling loaders read instance.py in every test.
    monkeypatch.delitem(sys.modules, "instance", raising=False)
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
    loaded_by_cli = sys.modules.pop("instance")
    assert host.gate_state_root() == STATE / name
    loaded_by_host = sys.modules["instance"]
    assert loaded_by_cli is not loaded_by_host
    assert loaded_by_cli.__file__ == loaded_by_host.__file__ == INSTANCE_FILE
    assert POSTMAN.main(["--once"]) == 0
    assert POSTMAN.Nudger.call_args.args[2] == name
    assert POSTMAN.state_path() == HOME / "Work/crewhub-loops-data/postman/watch-state.json"
    assert LANE.configuration(CLIENT) == ([name], "example", STATE / "crewhub/lane-spool.jsonl")
    args = export.parse(EXPORT_ARGS)
    assert args.session == name
    assert Path(args.state_dir) == STATE / name / "verify-export-watch"
    assert clone_lock_folder(monkeypatch) == STATE / "crewhub/locks"
    assert crewhub_input.key_path() == STATE / "crewhub/probe-input.key"
    assert memo_path(monkeypatch) == STATE / "crewhub/done-lanes.json"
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
    instance = cli.sibling_module("instance")
    assert instance.__file__ == INSTANCE_FILE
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
    assert '[ -n "${CHL_TEAM_SESSIONS:-}" ]' in PROBE_SH
    assert "[ ${#sessions[@]} -gt 0 ] || sessions=(default)" in PROBE_SH
    assert "/../clients/crewhub_input.py" in PROBE_SH
    assert "CHL_INSTANCE" not in PROBE_SH
