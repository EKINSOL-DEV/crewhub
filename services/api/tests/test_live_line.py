"""CL-238: the live line of a start. On a REAL terminal (here a pseudo-terminal) one line says what is waited for and for how long; anywhere else nothing at all runs and the output is
byte for byte what it was. The frames are checked as the bytes the terminal gets."""

import contextlib
import os
import select
import sys
import threading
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

CLEAR, HIDE, SHOW = "\r\x1b[2K", "\x1b[?25l", "\x1b[?25h"


class Terminal:
    """A pseudo-terminal: the CLI writes to the slave side as it would to a person's terminal, the test reads what arrives on the master side."""

    def __init__(self) -> None:
        self.master, slave = pty.openpty()
        self.stream = os.fdopen(slave, "w", buffering=1)

    def read(self) -> str:
        out = b""
        while select.select([self.master], [], [], 0)[0]:
            out += os.read(self.master, 4096)
        return out.decode()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.stream.close()
        os.close(self.master)


@pytest.fixture
def terminal() -> Any:
    term = Terminal()
    yield term
    term.close()


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_frames_on_a_terminal_and_a_clean_end(terminal: Terminal) -> None:
    clock = Clock()
    with crewhub.LiveLine(
        "starting atlas (claude opus)... waiting for it to answer",
        terminal.stream,
        clock=clock,
        columns=lambda: 80,
        thread=False,
    ) as live:
        clock.now = 12.4
        live.draw()
    seen = terminal.read()
    assert seen == (
        HIDE
        + CLEAR + "| starting atlas (claude opus)... waiting for it to answer  0 s"
        + CLEAR + "/ starting atlas (claude opus)... waiting for it to answer  12 s"
        + CLEAR + SHOW
    )  # fmt: skip
    # the paste for the PR: what the terminal got, escapes shown
    print(repr(seen))


def test_the_thread_draws_and_is_gone_after_the_block(
    terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    joins: list[float | None] = []
    real_thread = threading.Thread

    class Spy(real_thread):  # type: ignore[valid-type, misc]
        def join(self, timeout: float | None = None) -> None:
            joins.append(timeout)
            super().join(timeout)

    monkeypatch.setattr(crewhub.threading, "Thread", Spy)
    before = threading.active_count()
    with crewhub.LiveLine("waiting", terminal.stream, interval=0.001, columns=lambda: 80) as live:
        for _ in range(500):  # until the thread has drawn at least twice (at most a few ms)
            if terminal.stream.closed or live.frame >= 2:
                break
            threading.Event().wait(0.001)
        worker = live.worker
    assert worker is not None and not worker.is_alive() and threading.active_count() == before
    assert joins == [2.0]  # the thread was JOINED by the block, not left to end by itself
    seen = terminal.read()
    assert (
        seen.startswith(HIDE)
        and seen.endswith(CLEAR + SHOW)
        and "| waiting" in seen
        and "/ waiting" in seen
    )


def test_an_exception_and_ctrl_c_leave_the_terminal_clean(terminal: Terminal) -> None:
    for failure in (RuntimeError("boom"), KeyboardInterrupt()):
        with pytest.raises(type(failure)):
            with crewhub.LiveLine("waiting", terminal.stream, columns=lambda: 80, thread=False):
                raise failure
        seen = terminal.read()
        assert seen.startswith(HIDE) and seen.endswith(
            CLEAR + SHOW
        )  # the line cleared, the cursor back
    assert crewhub._live_active is None


def test_a_failure_of_the_drawing_never_ends_the_command() -> None:
    class Broken:
        def write(self, text: str) -> int:
            raise BrokenPipeError("closed")

        def flush(self) -> None:
            raise BrokenPipeError("closed")

    with crewhub.LiveLine("waiting", Broken(), columns=lambda: 80, thread=False) as live:
        live.draw()
        result = "the command's own result"
    assert result == "the command's own result" and live.alive is False
    narrow = Terminal()
    try:
        with crewhub.LiveLine("waiting", narrow.stream, columns=lambda: 10, thread=False):
            pass
        assert "|" not in narrow.read()  # a terminal narrower than 16 columns gets no frame
    finally:
        narrow.close()


def test_a_stderr_line_never_glues_to_the_live_line(
    terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stderr", terminal.stream)
    with crewhub.LiveLine("waiting", terminal.stream, columns=lambda: 80, thread=False) as live:
        live.draw()
        terminal.read()
        crewhub.err_line("crewhub: a warning")
    assert terminal.read().startswith(
        CLEAR + "crewhub: a warning\r\n"
    )  # cleared first, then the line on its own
    crewhub.err_line("crewhub: no live line")
    assert terminal.read() == "crewhub: no live line\r\n"  # exactly a print to stderr


def test_without_a_real_terminal_nothing_runs_and_the_output_is_byte_for_byte_the_same(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, terminal: Terminal
) -> None:
    ran: list[str] = []

    def fake_start(args: Any) -> tuple[str, str, dict[str, Any]]:
        ran.append("start")
        return "ok", "atlas answered `crewhub me` as atlas", {"pane": "w1:p2"}

    monkeypatch.setattr(crewhub, "agent_start", fake_start)
    args = type("Args", (), {"name": "atlas", "kind": "claude", "model": "opus", "json": False})()
    # a pipe (capsys): stderr is not a tty
    assert crewhub.cmd_agent_start(None, args) == 0
    piped = capsys.readouterr()
    assert (piped.out, piped.err) == (
        "ok\n",
        "crewhub: atlas answered `crewhub me` as atlas\n",
    )  # what it printed before this change
    assert isinstance(crewhub.live_line("x"), contextlib.nullcontext)
    # a terminal with TERM=dumb, and --json on a real terminal: the same
    monkeypatch.setattr(sys, "stderr", terminal.stream)
    monkeypatch.setenv("TERM", "dumb")
    assert isinstance(crewhub.live_line("x"), contextlib.nullcontext)
    monkeypatch.setenv("TERM", "xterm")
    assert isinstance(crewhub.live_line("x"), crewhub.LiveLine)  # a real terminal gets one
    monkeypatch.setattr(crewhub, "_live_enabled", False)  # `main` does this for --json
    assert isinstance(crewhub.live_line("x"), contextlib.nullcontext)
    assert ran == ["start"]
