"""CL-536 slice 6 (design note 6b step 1): `crewhub service install` and `crewhub service setup-code` print the URL and the ONE-TIME setup code on the TERMINAL only.
In memory: `Deps` carries fakes for the terminal, the output, the health answer and the service's answer over its unix socket; the home folder is a throwaway one.
What is proven: with a terminal the code reaches `Deps.terminal` and nothing else; without one the code is not even asked for; the code is in no file under the home
folder, no argument of any program that was run, no line of `out`; a service that does not answer is red, not silent; the server's own `SetupCodeOut` JSON is what
the command's parser reads (a renamed key fails it)."""

import json
from pathlib import Path

from crewhub_loops.contracts.service import SetupCodeOut
from public_copy import private_path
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


def installed(
    tmp_path: Path,
    screen: Screen,
    *,
    tty: bool,
    answer: object = (CODE, EXPIRES),
    healthy: bool = True,
):  # noqa: ANN201
    home = tmp_path / "home"
    home.mkdir()
    run = Recorder()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")

    def health(_port: int) -> dict | None:
        if not healthy:
            return None
        manifest = json.loads((home / ".config/crewhub-loops/service.json").read_text())
        return {"ok": True, "installId": manifest["install_id"], "releaseId": manifest["release"]}

    def setup_code(sock: Path):  # noqa: ANN202
        screen.asked.append(sock)
        return answer

    deps = deps_for(
        home,
        run,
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


def test_without_a_terminal_the_code_is_not_even_asked_for(tmp_path: Path) -> None:
    screen = Screen()
    code, home, run, _deps = installed(tmp_path, screen, tty=False)
    assert code == 0 and screen.asked == [] and screen.terminal == []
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


def test_the_lines_the_scripts_parse_are_unchanged_and_the_readable_things_stand_alone(
    tmp_path: Path,
) -> None:
    """CL-536 (the roomier output): what scripts/accept-bootstrap*.sh and the tests read stays byte for byte; the address, the code and the commands are each on a line of their own."""
    screen = Screen()
    installed(tmp_path, screen, tty=True)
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


def test_the_bootstrap_lines_and_banner() -> None:
    # the bootstrap: the lines the acceptance scripts grep, and a banner of plain ASCII (at most 6 lines, nothing but the word)
    script = private_path("scripts/bootstrap.sh").read_text()
    assert "Nothing was installed." in script and 'say "verified: release $tag' in script
    banner = script.split("banner() {", 1)[1].split("\n}\n", 1)[0]
    shown = banner.split("printf '", 1)[1].split("'\n", 1)[0].encode().decode("unicode_escape")
    assert shown.isascii() and "\x1b" not in shown and shown.count("\n") <= 7
    assert "crewhub" in shown
