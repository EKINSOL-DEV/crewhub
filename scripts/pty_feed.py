#!/usr/bin/env python3
"""Run ONE command on a pseudo-terminal and answer its prompts, for the acceptance scripts (CL-491: the owner step of the bootstrap card).

    pty_feed.py [--deadline S] [--answer PROMPT=SOURCE]... -- COMMAND [ARG]...

Each `--answer` is one prompt, in order: when the command's terminal output ends with PROMPT (bytes as typed, a literal string), the driver writes
the answer and a newline to the terminal. SOURCE names where the answer comes from, never the answer itself:
    file:<path>   the first line of a file that is a plain file of this user, mode 0600 or stricter (a password made at run time);
    fd:<n>        the first line read from an inherited file descriptor;
    manifest-id:<path>   the `install_id` of a crewhub service manifest (`service.json`): a CONFIRMATION, not a secret (the command prints it in its
                  own prompt and it stands in the manifest), so it may stand in the output.
So an answer never reaches this program's argv, its environment or its output. The command's own output (what the terminal showed, with the
answers NOT echoed by a program that turned echo off, as `getpass` does) is printed once the command ended, and only after a check that no
answer from `file:` or `fd:` is in it (also when it arrived split over several reads): if one is, NOTHING of the output is printed, one fixed
line says so, and the exit code is 98.

The command's PROGRAM is an absolute path to an executable file (no lookup through PATH); it and its arguments are passed as a list to
`execv`, never through a shell.

Exit code, ONE meaning each:
    the command's own exit code (128 + n when a signal n ended it): it ended by itself, answered as asked, nothing leaked;
    97  the deadline passed (a prompt did not come, the command did not end, an answer descriptor gave nothing, a write could not be made),
        and the driver ended the command and reaped it;
    94  the command closed its terminal but did not end by itself: the driver ended it and reaped it, WHATEVER the command's own status then was;
    93  the command could NOT be ended and reaped (after the deadline, or after its terminal closed);
    95  the command ended before it asked for every answer given;
    96  a usage error (nothing was run);
    98  as above (an answer appeared in the output). Whenever the driver stops the command (a deadline, an error of its own), it ends it by ITS OWN pid (the one
`pty.fork` returned): SIGTERM, a short wait, then SIGKILL, and it reaps it, every wait with an end. Every read of an answer descriptor and every
write to the terminal waits for readiness with a time limit, under the same deadline. Standard library only.

THREAT MODEL: an honest mistake in an acceptance script (a value printed, a wait without an end), not hostile code; whoever controls the
operator's environment is out of scope.
"""

import errno
import json
import os
import pty
import select
import signal
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

TIMEOUT, LEAKED, USAGE, UNCONSUMED, FORCED, UNREAPED = 97, 98, 96, 95, 94, 93
LEAK_LINE = "pty_feed: an answer appeared in the command's output: nothing of the output is shown"
GRACE_S = 3.0  # after SIGTERM, then again after SIGKILL


@dataclass
class Answer:
    prompt: bytes
    value: bytes
    secret: bool


class Timeout(Exception):
    pass


class Closed(Exception):
    """The terminal's other side is closed: the command ended (EIO on a pty, or an end of file)."""


@dataclass
class Terminal:
    """What `converse` needs of the terminal; the real one is `os` on the pty's descriptor, a test brings fakes."""

    wait: Callable[[float], bool]  # True when there is something to read within the given seconds
    read: Callable[
        [], bytes | None
    ]  # raises Closed at the expected end; None when a read would block
    writable: Callable[[float], bool]  # True when a write can be made within the given seconds
    write: Callable[[bytes], int]  # the number of bytes written (0 when a write would block)


@dataclass
class Result:
    shown: bytes = b""
    unanswered: list[Answer] = field(default_factory=list)


def _first_line(data: bytes) -> bytes:
    return data.split(b"\n", 1)[0].rstrip(b"\r")


def _readable(fd: int, seconds: float) -> bool:
    return bool(select.select([fd], [], [], max(seconds, 0))[0])


def _small_regular(path: str, limit: int) -> bytes:
    """A plain file of at most `limit` bytes, opened without following a link and without blocking (a FIFO in its place is refused, never waited on)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("an answer source must be a small plain file")
        return os.read(fd, limit)
    finally:
        os.close(fd)


def read_source(
    source: str,
    *,
    until: float | None = None,
    now: Callable[[], float] = time.monotonic,
    ready: Callable[[int, float], bool] = _readable,
) -> tuple[bytes, bool]:
    """The answer of one SOURCE, and whether it is a secret. A descriptor is read only once it is readable before `until` (`Timeout` else)."""
    kind, _, where = source.partition(":")
    if kind == "file":
        info = os.lstat(where)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError(
                "an answer file must be a plain file of this user, mode 0600 or stricter"
            )
        return _first_line(_small_regular(where, 4096)), True
    if kind == "fd":
        fd = int(where)
        # An INHERITED descriptor shares its open file, and so its blocking flag, with whoever passed it in (a dup would share it too). The flag
        # is saved, set non-blocking for the read (a readiness that turns out empty is then "not yet", never a wait), and PUT BACK on every
        # exit of this function: a value, a Timeout or an error. (Only a SIGKILL of the driver itself could leave it non-blocking.)
        was_blocking = os.get_blocking(fd)
        os.set_blocking(fd, False)
        try:
            while True:
                if until is not None and now() >= until:
                    raise Timeout
                if until is not None and not ready(fd, until - now()):
                    raise Timeout
                try:
                    return _first_line(os.read(fd, 4096)), True
                except BlockingIOError:
                    if until is None:
                        raise Timeout from None
        finally:
            os.set_blocking(fd, was_blocking)
    if kind == "manifest-id":
        if not stat.S_ISREG(os.lstat(where).st_mode):
            raise ValueError("the manifest must be a plain file")
        value = json.loads(_small_regular(where, 65536).decode("utf-8")).get("install_id")
        if not isinstance(value, str) or not value:
            raise ValueError("the manifest has no install id")
        return value.encode(), False
    raise ValueError("an answer source is file:<path>, fd:<n> or manifest-id:<path>")


def converse(
    term: Terminal, answers: list[Answer], deadline: float, now: Callable[[], float]
) -> Result:
    """Read the terminal until it closes, answering each prompt in order. `Timeout` when the deadline passes first; any read error other than the
    expected closure propagates (it is a failure, never taken for the end)."""
    result = Result(unanswered=list(answers))
    while True:
        left = deadline - now()
        if left <= 0:
            raise Timeout
        if not term.wait(min(left, 0.2)):
            continue
        try:
            chunk = term.read()
        except Closed:
            return result
        if chunk is None:  # the terminal would block: nothing yet, the deadline still counts
            continue
        result.shown += chunk
        pending = result.unanswered
        if pending and result.shown.rstrip(b" ").endswith(pending[0].prompt.rstrip(b" ")):
            data = pending.pop(0).value + b"\n"
            while data:  # every write waits for readiness, under the same deadline
                left = deadline - now()
                if left <= 0:
                    raise Timeout
                if term.writable(min(left, 0.2)):
                    data = data[term.write(data) :]


def leaked(shown: bytes, answers: list[Answer]) -> bool:
    return any(a.secret and a.value and a.value in shown for a in answers)


def exit_code(status: int) -> int:
    """A wait status as a shell gives it: the exit code, or 128 + n for a signal n."""
    code = os.waitstatus_to_exitcode(status)
    return 128 - code if code < 0 else code


def reap(
    pid: int,
    *,
    kill: Callable[[int, int], None],
    waitpid: Callable[[int, int], tuple[int, int]],
    now: Callable[[], float],
    sleep: Callable[[float], None],
    deadline: float | None = None,
) -> tuple[int | None, bool]:
    """(the wait status, whether the driver signalled) of the command `pid` (the driver's own child). Up to `deadline` (when given) it may end by
    itself; then SIGTERM, up to GRACE_S; then SIGKILL, up to GRACE_S. A status of None when even that did not reap it (never a wait without end)."""

    def wait_until(limit: float) -> int | None:
        while True:
            done, status = waitpid(pid, os.WNOHANG)
            if done:
                return status
            if now() >= limit:
                return None
            sleep(0.05)

    if deadline is not None:
        status = wait_until(deadline)
        if status is not None:
            return status, False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            kill(pid, sig)
        except ProcessLookupError:
            pass
        status = wait_until(now() + GRACE_S)
        if status is not None:
            return status, True
    return None, True


def finish(result: Result, answers: list[Answer], code: int, out: Callable[[str], None]) -> int:
    """Print what the terminal showed, only when no secret answer is in it; else one fixed line and LEAKED. Answers left unasked: UNCONSUMED."""
    if leaked(result.shown, answers):
        out(LEAK_LINE)
        return LEAKED
    out(result.shown.decode("utf-8", "replace").replace("\r\n", "\n").rstrip("\n"))
    if result.unanswered:
        out(
            f"pty_feed: the command ended before it asked for {len(result.unanswered)} of the answers given"
        )
        return UNCONSUMED
    return code


def _pty_terminal(fd: int) -> Terminal:
    os.set_blocking(
        fd, False
    )  # the pty's master is the driver's OWN open file (pty.fork made it), shared with nobody: no read or write of it can wait

    def read() -> bytes | None:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            return None
        except OSError as exc:
            if exc.errno == errno.EIO:  # the expected end: the command closed its side of the pty
                raise Closed from None
            raise
        if not chunk:
            raise Closed
        return chunk

    def write(data: bytes) -> int:
        try:
            return os.write(fd, data)
        except BlockingIOError:
            return 0

    return Terminal(
        wait=lambda s: _readable(fd, s),
        read=read,
        writable=lambda s: bool(select.select([], [fd], [], max(s, 0))[1]),
        write=write,
    )


@dataclass
class System:
    """What `run` needs of the operating system; the real one is `pty`, `os` and `time`, a test brings fakes (no process is started)."""

    fork: Callable[[], tuple[int, int]] = pty.fork
    execv: Callable[[str, list[str]], None] = os.execv
    terminal: Callable[[int], Terminal] = field(default=lambda fd: _pty_terminal(fd))
    close: Callable[[int], None] = os.close
    kill: Callable[[int, int], None] = os.kill
    waitpid: Callable[[int, int], tuple[int, int]] = os.waitpid
    now: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    exit: Callable[[int], None] = os._exit


def program_problem(path: str) -> str | None:
    """The command's program must be an ABSOLUTE path to a regular, executable file: no lookup through PATH, no shell."""
    if not os.path.isabs(path):
        return "the command must be an absolute path"
    try:
        info = os.stat(path)
    except OSError:
        return "the command's program does not exist"
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        return "the command's program is not an executable file"
    return None


def run(
    argv: list[str],
    answers: list[Answer],
    deadline_s: float,
    out: Callable[[str], None],
    system: System | None = None,
) -> int:
    sysc = system or System()
    pid, fd = sysc.fork()
    if (
        pid == 0
    ):  # the child: the program by its absolute path, its arguments as a list (never a shell), the pty as its terminal
        try:
            sysc.execv(argv[0], argv)
        finally:
            sysc.exit(127)
    deadline = sysc.now() + deadline_s
    ends = {"kill": sysc.kill, "waitpid": sysc.waitpid, "now": sysc.now, "sleep": sysc.sleep}
    try:
        result = converse(sysc.terminal(fd), answers, deadline, sysc.now)
    except Timeout:
        status, _signalled = reap(pid, **ends)  # type: ignore[arg-type]
        if status is None:
            out(
                f"pty_feed: the deadline of {deadline_s:g} s passed and the command could NOT be ended and reaped"
            )
            return UNREAPED
        out(f"pty_feed: the deadline of {deadline_s:g} s passed: the driver ended the command")
        return TIMEOUT
    except BaseException:
        reap(pid, **ends)  # type: ignore[arg-type]
        raise
    finally:
        sysc.close(fd)
    status, signalled = reap(pid, deadline=max(deadline, sysc.now() + GRACE_S), **ends)  # type: ignore[arg-type]
    if status is None:
        out(
            "pty_feed: the command did not end by itself after its terminal closed and could NOT be ended and reaped"
        )
        return UNREAPED
    if (
        signalled
    ):  # a forced shutdown is never a success, whatever the command's own status then was
        finish(result, answers, 0, out)
        out(
            "pty_feed: the command did not end by itself after its terminal closed: the driver ended it"
        )
        return FORCED
    return finish(result, answers, exit_code(status), out)


def parse(args: list[str]) -> tuple[float, list[tuple[str, str]], list[str]]:
    if "--" not in args:
        raise ValueError(
            "usage: pty_feed.py [--deadline S] [--answer PROMPT=SOURCE]... -- COMMAND [ARG]..."
        )
    split = args.index("--")
    head, command = args[:split], args[split + 1 :]
    deadline, pairs = 120.0, []
    i = 0
    while i < len(head):
        if head[i] == "--deadline" and i + 1 < len(head):
            deadline = float(head[i + 1])
        elif head[i] == "--answer" and i + 1 < len(head) and "=" in head[i + 1]:
            prompt, _, source = head[i + 1].rpartition("=")
            pairs.append((prompt, source))
        else:
            raise ValueError(f"unknown option {head[i]!r}")
        i += 2
    if not command or not 0 < deadline <= 3600:
        raise ValueError("a command and a deadline of 1 to 3600 s are needed")
    return deadline, pairs, command


def main(args: list[str], out: Callable[[str], None] = print) -> int:
    try:
        deadline, pairs, command = parse(args)
        until = (
            time.monotonic() + deadline
        )  # an answer descriptor without data is waited for under the same deadline
        answers = []
        for prompt, source in pairs:
            value, secret = read_source(source, until=until)
            answers.append(Answer(prompt.encode(), value, secret))
    except Timeout:
        out("pty_feed: an answer descriptor gave nothing before the deadline")
        return TIMEOUT
    except (ValueError, OSError) as exc:
        out(
            f"pty_feed: {exc}"
            if not isinstance(exc, OSError)
            else f"pty_feed: an answer source cannot be read ({type(exc).__name__})"
        )
        return USAGE
    problem = program_problem(command[0])
    if problem is not None:
        out(f"pty_feed: {problem}")
        return USAGE
    return run(command, answers, deadline, out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
