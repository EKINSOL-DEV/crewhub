"""Every job of the service runs on the Python of the release, never on the first python3 of the PATH: on a Mac that is
another one, with another SQLite."""

import json
import os
import plistlib
import re
import sys
from pathlib import Path

import crewhub_backup
import pytest

SERVICE = Path(__file__).resolve().parents[3] / "infra" / "service"
PYTHON = "@XD@/current/.venv/bin/python"
WRAPPED = ["@XD@/bin/service_jobs.py", "scrub-run", "--"]  # it starts what comes after it
# These start by their own first line, `env python3`. Each with why.
KNOWN = {
    # the update compares the arguments of the server's agent letter for letter (service_update.py);
    # it opens no database itself (test_the_launcher_opens_no_database.py)
    ("crewhub.service", "@XD@/bin/crewhub-launch"),
    ("dev.crewhub.service.plist", "@XD@/bin/crewhub-launch"),
    # it looks whether one file is there, and opens no database
    ("crewhub-host-watch.service", "@XD@/bin/crewhub-wait-ready"),
    ("crewhub-postman-watch.service", "@XD@/bin/crewhub-wait-ready"),
    ("crewhub-lane-watch.service", "@XD@/bin/crewhub-wait-ready"),
}


def programs(words: list[str]) -> list[str]:
    """What a command starts: its program, and behind the scrubber the job's own."""
    at = next((i for i in range(len(words)) if words[i : i + 3] == WRAPPED), None)
    return [words[0], *(programs(words[at + 3 :]) if at is not None else [])]


def test_every_job_ends_on_crewhubs_own_python() -> None:
    commands = [
        (path.name, line.lstrip("-:+!").split())
        for path in SERVICE.glob("*.service")
        for line in re.findall(r"^Exec\w+=(.+)$", path.read_text(), re.M)
    ] + [
        (path.name, plistlib.loads(path.read_bytes())["ProgramArguments"])
        for path in SERVICE.glob("launchd/*.plist")
    ]
    assert {name.rsplit(".", 1)[1] for name, _words in commands} == {"service", "plist"}
    other = {(name, p) for name, words in commands for p in programs(words) if p != PYTHON}
    assert other == KNOWN


def test_the_backup_starts_once_more_on_crewhubs_own_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(os, "execve", lambda *given: started.append(given))
    program = tmp_path / "bin" / "crewhub-backup"
    python = str(tmp_path / "current/.venv/bin/python")
    assert crewhub_backup.own_python(program, []) is None and not started  # no installation

    (tmp_path / "releases/v1/.venv").mkdir(parents=True)
    (tmp_path / "current").symlink_to("releases/v1")
    for name in ("HOME", "PATH", "VIRTUAL_ENV", "PYTHONHOME"):  # none of these says where it is
        monkeypatch.setenv(name, "/somewhere/else")
    crewhub_backup.own_python(program, ["--by-hand", "--uploads-once"])
    [(path, words, env)] = started
    assert path == python
    assert words == [python, "-B", str(program), "--by-hand", "--uploads-once"]
    with monkeypatch.context() as second:  # it came out on another Python again
        second.setattr(os, "environ", env)
        why = crewhub_backup.own_python(program, [])
        assert why is not None
        assert "not there or does not start" in why
        second.delitem(env, crewhub_backup.PYTHON_MARK)
        for one in ("current/.venv", "releases/v1/.venv"):  # the same folder, written in two ways
            second.setattr(sys, "prefix", str(tmp_path / one))
            assert crewhub_backup.own_python(program, []) is None
    assert len(started) == 1

    def gone(*_given: object) -> None:
        raise FileNotFoundError(python)

    monkeypatch.setattr(os, "execve", gone)
    assert crewhub_backup.own_python(program, []) == why
    (tmp_path / ".local/state/crewhub-loops").mkdir(parents=True)
    assert crewhub_backup.run(str(tmp_path), refused=why) == 1
    last = json.loads((tmp_path / ".local/state/crewhub-loops/backup/last-daily.json").read_text())
    assert last["ok"] is False and last["error"] == why and "/" not in why
    assert why in capsys.readouterr().err
