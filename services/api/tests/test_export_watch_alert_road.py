"""CL-764: the verify-export watch never runs quietly without its alert road.

The unit opens the terminal tool's session folder with ReadWritePaths= WITHOUT the `-` prefix, so a missing folder stops the unit at its start
(226/NAMESPACE, then OnFailure= writes WATCH-FAILED). When the folder is there but the tool still cannot reach its session, the watch's own
road holds: an alert that is not delivered is exit 1 (the unit fails), and nothing is recorded as sent. No real unit, no real terminal tool.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from public_copy import REPO, private_path


def load_watch() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "crewhub_export_watch", REPO / "clients/crewhub_export_watch.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["crewhub_export_watch"] = module
    spec.loader.exec_module(module)
    return module


def test_the_session_folder_is_required_so_a_missing_one_stops_the_unit_at_its_start() -> None:
    text = private_path("infra/user/crewhub-verify-export.service").read_text()
    directives = [line for line in text.splitlines() if line.startswith("ReadWritePaths=")]
    assert directives == [
        "ReadWritePaths=%h/.config/herdr/sessions/<herdr-session>"
    ]  # no `-`: systemd refuses to start without the folder
    assert "--session <herdr-session>" in next(
        line for line in text.splitlines() if line.startswith("ExecStart=")
    )  # the folder of the session it alerts through
    assert (
        "-p ReadWritePaths=%h/.config/herdr/sessions/<herdr-session> " in text
    )  # the operator's install check proves the same unit
    assert "ReadWritePaths=-" not in text


def test_an_alert_the_terminal_tool_cannot_deliver_fails_the_run_and_is_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = load_watch()
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / watch.MARKER).write_text("{}")
    state = tmp_path / "state"
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        if (
            argv[0] == "fake-terminal-tool"
        ):  # its session folder cannot be reached: it says so and exits non-zero
            return subprocess.CompletedProcess(argv, 1, b"", b"cannot reach the session")
        return subprocess.CompletedProcess(argv, 3, b"", b"")  # the verifier refuses the export

    monkeypatch.setattr(watch.subprocess, "run", fake_run)
    argv = [
        "--cfg-dir",
        str(cfg),
        "--ops-dir",
        str(tmp_path),
        "--notify",
        "loop-lead",
        "--session",
        "s1",
        "--state-dir",
        str(state),
    ]
    argv += ["--herdr", "fake-terminal-tool", "--host", "h"]
    state.mkdir(mode=0o700)
    (state / watch.FAILED_FILE).write_text("an earlier failure\n")
    assert (
        watch.main(argv, clock=lambda: 1_800_000_000.0) == 1
    )  # the unit fails: OnFailure= writes WATCH-FAILED
    assert [c[:5] for c in calls if c[0] == "fake-terminal-tool"] == [
        ["fake-terminal-tool", "--session", "s1", "agent", "prompt"]
    ]
    assert not (state / "state.json").exists()  # not recorded as sent: the next run tries again
    assert (
        state / watch.FAILED_FILE
    ).exists()  # a failed run does not clear the morning check's note
