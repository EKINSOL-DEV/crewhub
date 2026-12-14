"""CL-672 step 4, road C: the Mac docker road is retired. A person's `crewhub` command on a Mac that still has the old install's record says ONE
sentence, once per call, the doctor too, and starts nothing; everywhere else nothing is said. `--no-autostart` and `CREWHUB_NO_AUTOSTART` are still
accepted and do nothing. In memory: the real CLI module, macOS and a terminal stood in for, no program started.

THREAT MODEL: an honest person with an old Mac docker install, or a script that still passes the old flag. THE INVARIANT: the Mac service road, Linux and
production behave exactly as before, and an old road-C install is told in one sentence what to do."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"


def load_crewhub() -> ModuleType:
    spec = importlib.util.spec_from_file_location("crewhub", CLIENTS / "crewhub.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["crewhub"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def crewhub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = load_crewhub()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CREWHUB_AGENT", raising=False)
    monkeypatch.delenv("CREWHUB_INSTALL_RECORD", raising=False)
    monkeypatch.setattr(module.hostpath, "is_macos", lambda platform=None: True)
    monkeypatch.setattr(module, "_person_at_terminal", lambda: True)
    return module


def old_install(home: Path) -> Path:
    """The record the old installer wrote with its default `--conf` (~/.config/crewhub-loops)."""
    (home / ".config" / "crewhub-loops").mkdir(parents=True)
    record = home / ".config" / "crewhub-loops" / "install.json"
    record.write_text("{}")
    return record


@pytest.mark.parametrize("way", ["the default record", "CREWHUB_INSTALL_RECORD (a custom --conf)"])
def test_a_person_on_a_mac_with_the_old_install_is_told_once_and_nothing_starts(
    crewhub: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    way: str,
) -> None:
    """Each way the removed autostart found the install (`CREWHUB_INSTALL_RECORD`, else the default) reaches the sentence, which names that record."""
    if way == "the default record":
        record = old_install(tmp_path)
    else:
        (tmp_path / "elsewhere" / "conf").mkdir(parents=True)
        record = tmp_path / "elsewhere" / "conf" / "install.json"
        record.write_text("{}")
        monkeypatch.setenv("CREWHUB_INSTALL_RECORD", str(record))
    ran: list[str] = []
    monkeypatch.setattr(crewhub, "cmd_doctor", lambda api, args: ran.append("doctor") or 0)
    assert crewhub.main(["doctor"]) == 0  # the doctor too: the command runs, its own code
    out, err = capsys.readouterr()
    assert ran == ["doctor"] and out == ""
    assert (
        err == f"crewhub: {crewhub.mac_docker_retired(record)}\n"
    )  # ONE sentence, once per call, no traceback
    assert f"({record})" in err and "git checkout d1df722b300ebd55282550cd8900ea2c0ed2e5b6" in err
    assert "`crewhub service install`" in err and "`crewhub service restore <that copy>`" in err


@pytest.mark.parametrize(
    "where",
    [
        "linux",
        "an agent's shell",
        "no terminal",
        "no old install",
        "a service install",
        "a relative CREWHUB_INSTALL_RECORD",
    ],
)
def test_nothing_is_said_anywhere_else(
    crewhub: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    if where not in ("no old install", "a service install"):
        old_install(tmp_path)
    if (
        where == "a service install"
    ):  # the service's own folder holds service.json, never an install.json
        (tmp_path / ".config" / "crewhub-loops").mkdir(parents=True)
        (tmp_path / ".config" / "crewhub-loops" / "service.json").write_text("{}")
    if (
        where == "a relative CREWHUB_INSTALL_RECORD"
    ):  # the removed autostart refused a relative path too
        monkeypatch.chdir(tmp_path / ".config" / "crewhub-loops")
        monkeypatch.setenv("CREWHUB_INSTALL_RECORD", "install.json")
    if where == "linux":
        monkeypatch.setattr(crewhub.hostpath, "is_macos", lambda platform=None: False)
    elif where == "an agent's shell":
        monkeypatch.setenv("CREWHUB_AGENT", "builder")
    elif where == "no terminal":
        monkeypatch.setattr(crewhub, "_person_at_terminal", lambda: False)
    crewhub.say_mac_docker_retired()
    assert capsys.readouterr() == ("", "")


def test_the_old_flag_and_variable_are_accepted_and_do_nothing(
    crewhub: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CREWHUB_NO_AUTOSTART", "1")
    ran: list[bool] = []
    monkeypatch.setattr(
        crewhub,
        "cmd_doctor",
        lambda api, args: ran.append(getattr(args, "no_autostart", False)) or 0,
    )
    assert crewhub.main(["doctor", "--no-autostart"]) == 0  # a script that passes it keeps working
    assert ran == [True]
    help_text = crewhub.build_parser().format_help()
    assert "--no-autostart" in help_text and "accepted and ignored" in help_text
