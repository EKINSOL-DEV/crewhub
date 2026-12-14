"""CL-491 (the owner step of the bootstrap card): `scripts/pty_feed.py`, the pty driver, IN MEMORY: a fake terminal, a fake clock and a fake
system (fork, exec, kill, wait); no pty, no process, no real time. The answer comes from a file or a descriptor, never argv or the environment,
and is in no output (also when it arrives split over two reads); a prompt that never comes is a deadline; a command that ignores SIGTERM is
killed by its own pid and reaped, every wait with an end; answers the command never asked for are a failure."""

import errno
import importlib.util
import os
import signal
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "pty_feed", Path(__file__).resolve().parents[3] / "scripts" / "pty_feed.py"
)
assert SPEC is not None and SPEC.loader is not None
pty_feed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pty_feed)

SECRET = b"a-run-time-password-9c1e"
PROMPT = b"password of the admin: "
NOT_PROVED = b"\r\nthat id and password do not name an enabled admin of this install: nothing was changed\r\n"


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        self.t += 0.001  # every call advances: a wait the test did not expect ends instead of hanging the suite
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class FakeTerminal:
    """A command on the other side: `script` is what it shows, one chunk per read; a chunk `None` waits for the driver's next write (the answer),
    which the command records (and shows again when `echo`). When the script is done, the terminal is closed."""

    def __init__(
        self, script: list[bytes | None], *, echo: bool = False, clock: Clock | None = None
    ) -> None:
        self.script, self.echo, self.got, self.clock = list(script), echo, [], clock
        self.echoed: list[bytes] = []

    def wait(self, s: float) -> bool:
        if self.clock is not None:
            self.clock.sleep(s)
        if self.echoed:
            return True
        return not self.script or self.script[0] is not None

    def read(self) -> bytes:
        if self.echoed:
            return self.echoed.pop(0)
        if not self.script:
            raise pty_feed.Closed
        return self.script.pop(0)  # type: ignore[return-value]

    def write(self, data: bytes) -> int:
        self.got.append(data.rstrip(b"\n"))
        assert self.script and self.script[0] is None, "an answer the command did not ask for"
        self.script.pop(0)
        if self.echo:
            self.echoed.append(data)
        return len(data)

    def writable(self, s: float) -> bool:
        if self.clock is not None:
            self.clock.sleep(s)
        return True

    def terminal(self) -> object:
        return pty_feed.Terminal(
            wait=self.wait, read=self.read, writable=self.writable, write=self.write
        )


def _converse(term: FakeTerminal, answers: list):  # noqa: ANN202
    clock = Clock()
    return pty_feed.converse(term.terminal(), answers, clock.now() + 60, clock.now)


def test_the_answer_reaches_the_command_and_is_in_no_output() -> None:
    term = FakeTerminal([PROMPT, None, NOT_PROVED])
    answers = [pty_feed.Answer(PROMPT, SECRET, True)]
    result = _converse(term, answers)
    assert term.got == [SECRET] and SECRET not in result.shown and result.unanswered == []
    printed: list[str] = []
    assert pty_feed.finish(result, answers, 6, printed.append) == 6
    assert SECRET.decode() not in "\n".join(printed) and "nothing was changed" in printed[0]


def test_three_prompts_get_three_answers_in_order() -> None:
    term = FakeTerminal([PROMPT, None, NOT_PROVED] * 3)
    answers = [pty_feed.Answer(PROMPT, SECRET + bytes([48 + i]), True) for i in range(3)]
    result = _converse(term, answers)
    assert term.got == [a.value for a in answers] and not pty_feed.leaked(result.shown, answers)


def test_an_echoed_answer_is_never_printed_also_split_over_two_reads() -> None:
    """A command that does NOT turn echo off shows the answer; here it arrives in two reads. Nothing of the output is printed."""
    term = FakeTerminal([PROMPT, None, NOT_PROVED])
    answers = [pty_feed.Answer(PROMPT, SECRET, True)]
    real_write = term.write

    def split_echo(data: bytes) -> int:
        written = real_write(data)
        term.echoed += [data[:7], data[7:]]  # the echo, split in the middle of the secret
        return written

    term.write = split_echo  # type: ignore[method-assign]
    result = _converse(term, answers)
    printed: list[str] = []
    assert pty_feed.finish(result, answers, 0, printed.append) == pty_feed.LEAKED
    assert printed == [pty_feed.LEAK_LINE]


def test_answers_the_command_never_asked_for_are_a_failure() -> None:
    term = FakeTerminal([PROMPT, None, NOT_PROVED])
    answers = [pty_feed.Answer(PROMPT, SECRET, True), pty_feed.Answer(PROMPT, SECRET, True)]
    result = _converse(term, answers)
    printed: list[str] = []
    assert pty_feed.finish(result, answers, 0, printed.append) == pty_feed.UNCONSUMED
    assert printed[-1] == "pty_feed: the command ended before it asked for 1 of the answers given"


def test_an_install_id_is_typed_and_may_be_shown() -> None:
    prompt = b"type the full install id (abc123) to delete exactly the list above: "
    term = FakeTerminal(
        [prompt, None, b"\r\ncrewhub is removed: 9 entries deleted.\r\n"], echo=True
    )
    answers = [pty_feed.Answer(b"to delete exactly the list above: ", b"abc123", False)]
    result = _converse(term, answers)
    assert term.got == [b"abc123"] and pty_feed.finish(result, answers, 0, lambda _s: None) == 0


def test_a_prompt_that_never_comes_is_a_deadline() -> None:
    clock = Clock()
    term = FakeTerminal([None], clock=clock)  # it waits for an answer it never asks for
    with pytest.raises(pty_feed.Timeout):
        pty_feed.converse(
            term.terminal(), [pty_feed.Answer(PROMPT, SECRET, True)], clock.now() + 5, clock.now
        )
    assert clock.t >= 5


def test_only_the_expected_closure_ends_the_terminal() -> None:
    """An end of file (or EIO, a closed pty) is the end; any other read error is a failure, never taken for the end."""
    r, w = os.pipe()
    os.close(w)
    term = pty_feed._pty_terminal(r)
    with pytest.raises(pty_feed.Closed):
        term.read()  # an end of file
    os.close(r)
    with pytest.raises(OSError) as raised:
        term.read()  # EBADF: not the end
    assert raised.value.errno == errno.EBADF


def test_a_command_that_ignores_sigterm_is_killed_by_its_own_pid_and_reaped() -> None:
    clock, sent = Clock(), []

    def waitpid(_pid: int, _flags: int) -> tuple[int, int]:  # running until SIGKILL was sent
        return (123, signal.SIGKILL) if (123, signal.SIGKILL) in sent else (0, 0)

    status, signalled = pty_feed.reap(
        123,
        kill=lambda pid, sig: sent.append((pid, sig)),
        waitpid=waitpid,
        now=clock.now,
        sleep=clock.sleep,
    )
    assert (
        sent == [(123, signal.SIGTERM), (123, signal.SIGKILL)] and status is not None and signalled
    )
    assert (
        pty_feed.exit_code(status) == 128 + signal.SIGKILL
    )  # never the shell's 241 of sys.exit(-15)


def test_a_command_that_cannot_be_reaped_ends_the_wait_anyway() -> None:
    clock = Clock()
    assert pty_feed.reap(
        123, kill=lambda *_a: None, waitpid=lambda *_a: (0, 0), now=clock.now, sleep=clock.sleep
    ) == (None, True)
    assert clock.t <= 2 * pty_feed.GRACE_S + 1  # bounded


class FakeSystem:
    def __init__(
        self, term: FakeTerminal, clock: Clock, *, status: int = 0, ignores_term: bool = False
    ) -> None:
        self.calls: list[tuple] = []
        self.signals: list[int] = []
        self.term, self.clock, self.status, self.ignores_term = term, clock, status, ignores_term

    def system(self, *, child: bool = False) -> object:
        return pty_feed.System(
            fork=lambda: (0, 5) if child else (123, 5), execv=lambda path, argv: self.calls.append(("execv", path, list(argv))),
            terminal=lambda fd: self.term.terminal(), close=lambda fd: self.calls.append(("close", fd)),
            kill=lambda pid, sig: self.signals.append(sig), waitpid=self.waitpid, now=self.clock.now, sleep=self.clock.sleep,
            exit=self.exit,
        )  # fmt: skip

    def exit(
        self, code: int
    ) -> None:  # os._exit never returns: the fake ends the "child" the same way
        self.calls.append(("exit", code))
        raise SystemExit(code)

    def waitpid(self, _pid: int, _flags: int) -> tuple[int, int]:
        if self.ignores_term:
            return (123, signal.SIGKILL) if signal.SIGKILL in self.signals else (0, 0)
        return 123, self.status


def test_run_answers_and_reaps_its_child_with_fakes() -> None:
    fake = FakeSystem(FakeTerminal([PROMPT, None, NOT_PROVED]), Clock(), status=6 << 8)
    printed: list[str] = []
    code = pty_feed.run(
        ["/abs/crewhub", "service", "owner", "pat"],
        [pty_feed.Answer(PROMPT, SECRET, True)],
        60,
        printed.append,
        fake.system(),
    )
    assert (
        code == 6
        and ("close", 5) in fake.calls
        and fake.signals == []
        and SECRET.decode() not in "\n".join(printed)
    )


def test_run_on_a_deadline_ends_a_child_that_ignores_sigterm_and_says_so() -> None:
    clock = Clock()
    fake = FakeSystem(FakeTerminal([None], clock=clock), clock, ignores_term=True)
    printed: list[str] = []
    code = pty_feed.run(
        ["/abs/crewhub"], [pty_feed.Answer(PROMPT, SECRET, True)], 5, printed.append, fake.system()
    )
    assert (
        code == pty_feed.TIMEOUT
        and fake.signals == [signal.SIGTERM, signal.SIGKILL]
        and ("close", 5) in fake.calls
    )
    assert printed == ["pty_feed: the deadline of 5 s passed: the driver ended the command"]


def test_run_on_an_unexpected_error_ends_and_reaps_the_child() -> None:
    clock = Clock()
    term = FakeTerminal([PROMPT])

    def broken() -> bytes:
        raise RuntimeError("boom")

    term.read = broken  # type: ignore[method-assign]
    fake = FakeSystem(term, clock, ignores_term=True)
    with pytest.raises(RuntimeError):
        pty_feed.run(["/abs/crewhub"], [], 5, lambda _s: None, fake.system())
    assert fake.signals == [signal.SIGTERM, signal.SIGKILL] and ("close", 5) in fake.calls


def test_the_child_runs_the_program_by_its_absolute_path_as_a_list() -> None:
    """In the child (fork returned 0): `execv` of the program's absolute path with the argument list, then the exit, and nothing else."""
    fake = FakeSystem(FakeTerminal([]), Clock())
    with pytest.raises(SystemExit):
        pty_feed.run(
            ["/abs/crewhub", "service", "owner", "pat"],
            [],
            5,
            lambda _s: None,
            fake.system(child=True),
        )
    assert fake.calls == [
        ("execv", "/abs/crewhub", ["/abs/crewhub", "service", "owner", "pat"]),
        ("exit", 127),
    ]


def test_the_program_must_be_an_absolute_executable_file(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.write_text("x")
    assert pty_feed.program_problem("crewhub") == "the command must be an absolute path"
    assert (
        pty_feed.program_problem(str(tmp_path / "none")) == "the command's program does not exist"
    )
    assert pty_feed.program_problem(str(plain)) == "the command's program is not an executable file"
    printed: list[str] = []
    assert pty_feed.main(["--", "crewhub", "service"], printed.append) == pty_feed.USAGE
    assert printed == ["pty_feed: the command must be an absolute path"]


def test_the_sources_name_where_an_answer_is_never_the_answer(tmp_path: Path) -> None:
    secret_file = tmp_path / "pw"
    secret_file.write_bytes(SECRET + b"\n")
    os.chmod(secret_file, 0o600)
    assert pty_feed.read_source(f"file:{secret_file}") == (SECRET, True)
    os.chmod(secret_file, 0o644)
    with pytest.raises(ValueError):
        pty_feed.read_source(f"file:{secret_file}")  # readable by others: refused
    r, w = os.pipe()
    os.write(w, SECRET + b"\n")
    os.close(w)
    assert os.get_blocking(r) is True
    assert pty_feed.read_source(f"fd:{r}") == (SECRET, True)
    assert (
        os.get_blocking(r) is True
    )  # the inherited descriptor's flag is put back: it is shared with whoever passed it in
    os.close(r)
    manifest = tmp_path / "service.json"
    manifest.write_text('{"install_id": "abc123"}')
    assert pty_feed.read_source(f"manifest-id:{manifest}") == (b"abc123", False)
    with pytest.raises(ValueError):
        pty_feed.read_source("text:" + SECRET.decode())  # no road takes an answer as a value


def test_usage_errors_print_no_answer(tmp_path: Path) -> None:
    secret_file = tmp_path / "pw"
    secret_file.write_bytes(SECRET)
    os.chmod(secret_file, 0o600)
    printed: list[str] = []
    assert (
        pty_feed.main([f"--answer=x=file:{secret_file}"], printed.append) == pty_feed.USAGE
    )  # no `--`
    assert (
        pty_feed.main(["--answer", f"x=file:{secret_file}", "--"], printed.append) == pty_feed.USAGE
    )  # no command
    os.chmod(secret_file, 0o644)
    assert (
        pty_feed.main(["--answer", f"x=file:{secret_file}", "--", "/bin/true"], printed.append)
        == pty_feed.USAGE
    )
    assert SECRET.decode() not in "\n".join(printed)


def test_a_forced_shutdown_is_never_a_success_even_when_the_command_then_exits_0() -> None:
    """The command closed its terminal but stayed alive past the deadline, then exits 0 on SIGTERM: the driver signalled it, so the result is 94."""
    clock = Clock()
    fake = FakeSystem(FakeTerminal([PROMPT, None, NOT_PROVED]), clock)
    sent: list[int] = []

    def waitpid(_pid: int, _flags: int) -> tuple[int, int]:
        return (
            (123, 0) if signal.SIGTERM in sent else (0, 0)
        )  # alive until SIGTERM, then a clean exit 0

    system = fake.system()
    system.kill, system.waitpid = (lambda _pid, sig: sent.append(sig)), waitpid  # type: ignore[attr-defined]
    printed: list[str] = []
    assert (
        pty_feed.run(
            ["/abs/crewhub"], [pty_feed.Answer(PROMPT, SECRET, True)], 5, printed.append, system
        )
        == pty_feed.FORCED
    )
    assert (
        sent == [signal.SIGTERM]
        and printed[-1]
        == "pty_feed: the command did not end by itself after its terminal closed: the driver ended it"
    )


def test_an_answer_descriptor_without_data_is_a_deadline_not_a_wait() -> None:
    clock = Clock()
    with pytest.raises(pty_feed.Timeout):
        pty_feed.read_source(
            "fd:9", until=clock.now() + 5, now=clock.now, ready=lambda _fd, _s: False
        )


def test_a_terminal_that_never_takes_a_write_is_a_deadline() -> None:
    clock = Clock()
    term = FakeTerminal([PROMPT, None], clock=clock)
    term.writable = lambda s: clock.sleep(s) or False  # type: ignore[method-assign]
    with pytest.raises(pty_feed.Timeout):
        pty_feed.converse(
            term.terminal(), [pty_feed.Answer(PROMPT, SECRET, True)], clock.now() + 5, clock.now
        )


def test_a_partial_write_goes_on_until_the_whole_answer_is_written() -> None:
    term = FakeTerminal([PROMPT, None, NOT_PROVED])
    pieces: list[bytes] = []

    def one_byte(data: bytes) -> int:
        pieces.append(data[:1])
        if data[:1] == b"\n":
            term.script.pop(0)  # the whole answer is in: the command goes on
        return 1

    term.write = one_byte  # type: ignore[method-assign]
    _converse(term, [pty_feed.Answer(PROMPT, SECRET, True)])
    assert b"".join(pieces) == SECRET + b"\n"


def test_a_read_or_a_write_that_would_block_is_not_yet_never_a_wait() -> None:
    term = FakeTerminal([PROMPT, None, NOT_PROVED])
    real_read, real_write = term.read, term.write
    blocked = {"reads": 2, "writes": 2}

    def read() -> bytes | None:
        if blocked["reads"]:
            blocked["reads"] -= 1
            return None  # the terminal would block
        return real_read()

    def write(data: bytes) -> int:
        if blocked["writes"]:
            blocked["writes"] -= 1
            return 0  # the terminal would block
        return real_write(data)

    term.read, term.write = read, write  # type: ignore[method-assign]
    result = _converse(term, [pty_feed.Answer(PROMPT, SECRET, True)])
    assert (
        term.got == [SECRET] and SECRET not in result.shown and blocked == {"reads": 0, "writes": 0}
    )


class _HangError(Exception):
    pass


def _no_hang() -> None:
    """A real pipe is read below: if the code under test blocks, a 0.5 s alarm FAILS the test instead of hanging the suite."""

    def ring(_signum: int, _frame: object) -> None:
        raise _HangError("a read blocked: the descriptor was not set non-blocking")

    signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, 0.5)


def _alarm_off() -> None:
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, signal.SIG_DFL)


def test_the_terminal_is_set_non_blocking_and_an_empty_read_is_not_yet() -> None:
    r, w = os.pipe()
    _no_hang()
    try:
        terminal = pty_feed._pty_terminal(r)
        assert os.get_blocking(r) is False
        assert terminal.read() is None  # nothing there: "not yet", never a wait
    finally:
        _alarm_off()
        os.close(r)
        os.close(w)


def test_an_answer_descriptor_that_would_block_ends_at_the_deadline() -> None:
    clock = Clock()
    r, w = os.pipe()
    _no_hang()
    try:
        with pytest.raises(
            pty_feed.Timeout
        ):  # ready says yes, the non-blocking read says "not yet", until the deadline
            pty_feed.read_source(
                f"fd:{r}", until=clock.now() + 1, now=clock.now, ready=lambda _fd, _s: True
            )
        assert os.get_blocking(r) is True  # put back on a Timeout too
    finally:
        _alarm_off()
        os.close(r)
        os.close(w)


def test_a_fifo_in_place_of_the_manifest_is_refused_without_a_wait(tmp_path: Path) -> None:
    fifo = tmp_path / "service.json"
    os.mkfifo(fifo)
    with pytest.raises(ValueError):
        pty_feed.read_source(f"manifest-id:{fifo}")


def test_a_command_that_cannot_be_reaped_after_the_deadline_is_93_and_says_so() -> None:
    clock = Clock()
    fake = FakeSystem(FakeTerminal([None], clock=clock), clock)
    system = fake.system()
    system.waitpid = lambda _pid, _flags: (0, 0)  # type: ignore[attr-defined]  # never reaped
    printed: list[str] = []
    assert (
        pty_feed.run(
            ["/abs/crewhub"], [pty_feed.Answer(PROMPT, SECRET, True)], 5, printed.append, system
        )
        == pty_feed.UNREAPED
    )
    assert printed == [
        "pty_feed: the deadline of 5 s passed and the command could NOT be ended and reaped"
    ]
