"""CL-238: a successful `crewhub setup` of a PERSON on a real terminal ends with step 2 of the install again. Anywhere else the output is byte for byte what it was."""

import json
import os
import select
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
try:
    import crewhub
except SystemExit:
    pytest.skip(
        "the CLI refuses to load from this checkout (a directory above it is writable by others)",
        allow_module_level=True,
    )

import pty  # noqa: E402

OK_STEPS = [
    {"step": "doctor", "answer": "ok", "detail": "every check is ok"},
    {
        "step": "crewhub lead atlas",
        "answer": "ok",
        "detail": "atlas answered `crewhub me` as atlas",
    },
]
RESULT = "doctor: ok  every check is ok\ncrewhub lead atlas: ok  atlas answered `crewhub me` as atlas\nok\n"
BLOCK = (
    "\n  NEXT STEP 2 of 2: open the web and sign in.\n\n      http://127.0.0.1:8091\n\n      password   the one you chose during the install\n\n"
    '  There, "Continue setup" shows this machine and your assistant.\n\n'
)


class Terminal:
    def __init__(self) -> None:
        self.master, slave = pty.openpty()
        self.stream = os.fdopen(slave, "w", buffering=1)

    def read(self) -> str:
        out = b""
        while select.select([self.master], [], [], 0)[0]:
            out += os.read(self.master, 4096)
        return out.decode().replace("\r\n", "\n")  # the terminal turns \n into \r\n

    def close(self) -> None:
        self.stream.close()
        os.close(self.master)


@pytest.fixture
def person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A person's shell on a Mac install: CREWHUB_ADMIN, no CREWHUB_AGENT, the loopback port, the install's env file; setup itself is faked (its steps are not the point)."""
    conf = tmp_path / "conf"
    (conf / "secrets").mkdir(parents=True)
    env = conf / "env"
    env.write_text("CHL_HTTP_PORT=8091\nCHL_OWNER_USER_ID=admin\nCHL_LEAD_NAME=atlas\n")
    env.chmod(0o600)
    monkeypatch.setenv("CREWHUB_ADMIN", "atlas")
    monkeypatch.delenv("CREWHUB_AGENT", raising=False)
    monkeypatch.setenv("CREWHUB_LOOPBACK_PORT", "8091")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(conf / "secrets"))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(crewhub.hostpath, "is_macos", lambda platform=None: True)
    monkeypatch.setattr(crewhub, "run_setup", lambda args: list(OK_STEPS))
    return env


def run(args_json: bool = False) -> int:
    return crewhub.cmd_setup(None, type("Args", (), {"json": args_json})())


def on_terminal(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    term = Terminal()
    monkeypatch.setattr(sys, "stderr", term.stream)
    return term


def test_a_person_on_a_terminal_sees_step_2_again_as_the_last_thing(
    person: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    term = on_terminal(monkeypatch)
    try:
        assert run() == 0
        shown = term.read()
        assert shown == BLOCK  # on stderr, after the result lines (which went to stdout)
    finally:
        term.close()
    assert capsys.readouterr().out == RESULT


def test_the_id_and_the_address_are_left_out_when_they_are_not_known_without_asking(
    person: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    term = on_terminal(monkeypatch)
    try:
        monkeypatch.delenv("CREWHUB_LOOPBACK_PORT")  # a socket: no address is guessed
        run()
        seen = term.read()
        assert (
            "the web address of your crewhub" in seen
            and "http://" not in seen
            and "account "
            not in seen  # CL-672: the old installers' env file names an account; it is not read any more
        )
    finally:
        term.close()


def test_everywhere_else_the_output_is_byte_for_byte_what_it_was(
    person: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run() == 0  # a pipe: stderr is not a terminal
    piped = capsys.readouterr()
    assert (piped.out, piped.err) == (RESULT, "")
    assert run(args_json=True) == 0  # --json
    assert json.loads(capsys.readouterr().out) == {"answer": "ok", "steps": OK_STEPS}
    term = on_terminal(monkeypatch)
    try:
        monkeypatch.setenv("TERM", "dumb")
        run()
        assert term.read() == ""
        monkeypatch.setenv("TERM", "xterm")
        monkeypatch.setenv(
            "CREWHUB_AGENT", "atlas"
        )  # an agent's pane, even on a terminal: not a person
        run()
        assert term.read() == ""
        monkeypatch.delenv("CREWHUB_AGENT")
        monkeypatch.setattr(
            crewhub,
            "run_setup",
            lambda args: [
                *OK_STEPS,
                {
                    "step": "postman",
                    "answer": "no_postman",
                    "detail": "none",
                    "again": "crewhub setup",
                },
            ],
        )
        assert (
            run() == 1
        )  # setup did not end ok: no block, and the exit code is the one it always was
        assert term.read() == ""
    finally:
        term.close()
