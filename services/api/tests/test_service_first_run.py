"""CL-536 slice 6 (design note 6b step 1): `crewhub service install` and `crewhub service setup-code` print the URL and the ONE-TIME setup code on the TERMINAL only.
In memory: `Deps` carries fakes for the terminal, the output, the health answer and the service's answer over its unix socket; the home folder is a throwaway one.
What is proven: with a terminal the code reaches `Deps.terminal` and nothing else; without one the code is not even asked for; the code is in no file under the home
folder, no argument of any program that was run, no line of `out`; a service that does not answer is red, not silent; the server's own `SetupCodeOut` JSON is what
the command's parser reads (a renamed key fails it)."""

import json
from pathlib import Path

import pytest

from crewhub_loops.contracts.service import SetupCodeOut
from test_service_commands import (  # noqa: F401  (fake_tools below is an autouse fixture of that module)
    Recorder,
    deps_for,
    fake_tools,  # noqa: F401
    release_dir,
    service_cmd,
)

CODE = "chs_" + "A1b2C3d4E5" * 4 + "xyz"
EXPIRES = "2026-10-26T12:10:00Z"


class Screen:
    """What the person would see: the terminal lines (where a code may go) and the other output lines."""

    def __init__(self) -> None:
        self.terminal: list[str] = []
        self.out: list[str] = []
        self.asked: list[Path] = []
        self.probes: list[int] = []


def installed(
    tmp_path: Path,
    screen: Screen,
    *,
    tty: bool,
    answer: object = (CODE, EXPIRES),
    healthy: bool = True,
    system: str = "linux",
    delay: int = 0,
    override: dict | None = None,
    foreign_wrapper: bool = False,
):  # noqa: ANN201
    home = tmp_path / "home"
    home.mkdir()
    if foreign_wrapper:
        wrapper = home / ".local/bin/crewhub"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("someone else's command")
    run = Recorder()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    if system == "darwin":
        names = service_cmd.Names(True)
        for unit in names.units:
            run.when("print", f"gui/1000/{names.label(unit)}", code=113)  # not yet loaded

    def health(port: int) -> dict | None:
        if system == "darwin":
            assert not any("installed and started" in line for line in screen.out)
        screen.probes.append(port)
        if not healthy or len(screen.probes) <= delay:
            return None
        manifest = json.loads((home / ".config/crewhub-loops/service.json").read_text())
        return {
            "ok": True,
            "installId": manifest["install_id"],
            "releaseId": manifest["release"],
            **(override or {}),
        }

    def setup_code(sock: Path):  # noqa: ANN202
        screen.asked.append(sock)
        return answer

    deps = deps_for(
        home,
        run,
        platform=system,
        label_suffix="",
        health=health,
        isatty=lambda: tty,
        setup_code=setup_code,
        terminal=screen.terminal.append,
        out=screen.out.append,
    )
    code = service_cmd.main(
        ["service", "install", "--release-dir", str(release_dir(tmp_path))], deps
    )
    return code, home, run, deps


def everywhere(home: Path, run: Recorder) -> str:
    """Every byte a code could have reached other than the terminal: all files under the home folder and every argument of every program that was run."""
    chunks = [str(call) for call in run.calls]
    for path in home.rglob("*"):
        if path.is_file() and not path.is_symlink():
            chunks.append(path.read_text(errors="replace"))
    return "\n".join(chunks)


def test_the_code_is_written_to_the_terminal_and_nowhere_else(tmp_path: Path) -> None:
    screen = Screen()
    code, home, run, _deps = installed(tmp_path, screen, tty=True)
    assert code == 0 and screen.asked == [home / ".local/state/crewhub-loops/run/api.sock"], (
        "asked over the service's own unix socket"
    )
    assert any(CODE in line for line in screen.terminal) and any(
        "http://127.0.0.1:8420" in line for line in screen.terminal
    )
    assert CODE not in "\n".join(screen.out), "not in the ordinary output (a pipe, a log)"
    assert CODE not in everywhere(home, run), "not in a file, not in an argument of a program"


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_without_a_terminal_the_code_is_not_even_asked_for(tmp_path: Path, system: str) -> None:
    screen = Screen()
    code, home, run, _deps = installed(tmp_path, screen, tty=False, system=system)
    assert code == 0 and screen.asked == [] and screen.terminal == []
    assert screen.probes == [8420] and any("installed and started" in line for line in screen.out)
    assert any("crewhub service setup-code" in line for line in screen.out), (
        "the person is told where the code comes from"
    )
    assert CODE not in "\n".join(screen.out) + everywhere(home, run)


def test_a_service_that_does_not_answer_is_red_and_says_what_to_do(tmp_path: Path) -> None:
    screen = Screen()
    code, home, run, _deps = installed(tmp_path, screen, tty=True, healthy=False)
    assert code == 0, "the install itself is done"
    assert screen.asked == [] and screen.terminal == []
    assert any("does not answer yet" in line for line in screen.out)


@pytest.mark.parametrize("tty", [True, False])
@pytest.mark.parametrize(
    "override", [None, {"ok": False}, {"installId": "other"}, {"releaseId": "old"}]
)
def test_mac_bootstrap_alone_does_not_prove_this_service_started(
    tmp_path: Path, tty: bool, override: dict | None
) -> None:
    screen = Screen()
    code, home, run, deps = installed(
        tmp_path, screen, tty=tty, system="darwin", healthy=override is not None, override=override
    )
    assert code == 6 and screen.probes == [8420] * 95
    assert not screen.asked and not screen.terminal
    shown = "\n".join(screen.out)
    assert "installed and started" not in shown and "does not answer" in shown
    assert CODE not in shown and "http://127.0.0.1" not in shown
    for action in ("status", "logs", "start", "setup-code"):
        assert f"    crewhub service {action}" in screen.out
    lay = service_cmd.layout(deps)
    assert (lay.xc / "service.json").is_file() and (lay.xd / "current" / "RELEASE").is_file()
    assert (lay.xd / "bin" / "crewhub-launch").is_file()
    assert all((lay.units / name).is_file() for name in lay.names.units)
    assert any("bootstrap" in call for call in run.calls)
    assert not any("bootout" in call for call in run.calls)


def test_mac_recovery_never_directs_the_user_to_a_foreign_wrapper(tmp_path: Path) -> None:
    screen = Screen()
    code, home, _run, deps = installed(
        tmp_path, screen, tty=False, system="darwin", healthy=False, foreign_wrapper=True
    )
    assert code == 6 and not screen.asked
    assert (home / ".local/bin/crewhub").read_text() == "someone else's command"
    current = service_cmd.layout(deps).xd / "current"
    for action in ("status", "logs", "start", "setup-code"):
        assert f"    crewhub service {action}" not in screen.out
        assert (
            f"    {current}/.venv/bin/python {current}/clients/crewhub.py service {action}"
            in screen.out
        )


@pytest.mark.parametrize("tty", [True, False])
def test_setup_code_hints_leave_an_unrelated_command_alone(tmp_path: Path, tty: bool) -> None:
    screen = Screen()
    code, home, _run, deps = installed(
        tmp_path, screen, tty=tty, system="darwin", foreign_wrapper=True
    )
    assert code == 0
    current = service_cmd.layout(deps).xd / "current"
    direct = f"    {current}/.venv/bin/python {current}/clients/crewhub.py service setup-code"
    assert direct in (screen.terminal if tty else screen.out)
    assert "    crewhub service setup-code" not in screen.terminal + screen.out
    assert (home / ".local/bin/crewhub").read_text() == "someone else's command"


def test_the_setup_code_command_needs_a_terminal_and_says_when_setup_is_done_or_the_service_is_silent(
    tmp_path: Path,
) -> None:
    screen = Screen()
    _code, home, run, deps = installed(tmp_path, screen, tty=True)
    screen.terminal.clear()
    screen.asked.clear()
    deps.isatty = lambda: False
    assert service_cmd.main(["service", "setup-code"], deps) == 6 and screen.asked == [], (
        "a script or a pipe gets no code"
    )
    deps.isatty = lambda: True
    assert service_cmd.main(["service", "setup-code"], deps) == 0
    assert screen.asked and any(CODE in line for line in screen.terminal)
    screen.terminal.clear()
    deps.setup_code = lambda _sock: "closed"
    assert service_cmd.main(["service", "setup-code"], deps) == 0 and screen.terminal == []
    assert any("sign in" in line for line in screen.out)
    deps.setup_code = lambda _sock: None
    assert service_cmd.main(["service", "setup-code"], deps) == 1 and screen.terminal == []


def test_contract_the_servers_setup_code_json_is_what_the_commands_parser_reads() -> None:
    wire = SetupCodeOut(code=CODE, expires_at=EXPIRES).dump()  # the model as the route sends it
    assert wire == {"v": 1, "code": CODE, "expiresAt": EXPIRES}
    assert service_cmd.parse_setup_code(wire) == (CODE, EXPIRES)
    # a renamed key, a changed shape or a code that is not the server's format is refused by the parser
    assert service_cmd.parse_setup_code({**wire, "expiresAt": None}) is None
    assert service_cmd.parse_setup_code({"v": 1, "code": CODE, "expires_at": EXPIRES}) is None
    assert service_cmd.parse_setup_code({**wire, "code": "chs_short"}) is None
    assert service_cmd.parse_setup_code({**wire, "v": 2}) is None
    assert service_cmd.parse_setup_code("chs_" + "a" * 43) is None
    assert service_cmd.SETUP_CODE_PATH == "/api/service/setup-code"


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_the_lines_the_scripts_parse_are_unchanged_and_the_readable_things_stand_alone(
    tmp_path: Path,
    system: str,
) -> None:
    """CL-536 (the roomier output): what scripts/accept-bootstrap*.sh and the tests read stays byte for byte; the address, the code and the commands are each on a line of their own."""
    screen = Screen()
    code, home, run, _deps = installed(tmp_path, screen, tty=True, system=system, delay=2)
    assert code == 0 and screen.probes == [8420] * 3
    assert screen.asked == [home / ".local/state/crewhub-loops/run/api.sock"]
    assert CODE not in "\n".join(screen.out) + everywhere(home, run)
    # the setup code: once, on the terminal, alone on its line, four spaces in, blank lines around it (accept-bootstrap counts `chs_` + 43 characters: exactly one)
    at = screen.terminal.index(f"    {CODE}")
    assert screen.terminal[at - 1] == "" and screen.terminal[at + 1] == ""
    assert "\n".join(screen.terminal).count(CODE) == 1
    assert "    http://127.0.0.1:8420" in screen.terminal
    assert "    crewhub service setup-code" in screen.terminal
    assert (
        "crewhub is installed and started: http://127.0.0.1:8420  (sharing port 8421, set up by you with Tailscale Serve)"
        in screen.out
    )
    assert any(line.startswith("data: ") for line in screen.out)


def test_mac_setup_code_failure_does_not_claim_success(tmp_path: Path) -> None:
    screen = Screen()
    code, home, _run, _deps = installed(tmp_path, screen, tty=True, system="darwin", answer=None)
    assert code == service_cmd.EXIT_RED
    assert (home / ".local/bin/crewhub").is_file()
    assert any("did not give a setup code" in line for line in screen.out)
    assert not screen.terminal
