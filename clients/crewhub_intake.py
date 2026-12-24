"""`crewhub intake advise`: the first look at requests by the project's lead, through a program the host names. Standard library only.

A requester's text comes from outside, so it never enters the lead's own session. This command fetches ONE brief, gives it as JSON on the standard input of the
program, and sends the program's JSON answer back. Nothing is chosen here (without `--program` the command refuses).
It prints only a number and "done" or "failed", also when something goes wrong: an agent may read this output, and neither the request nor the answer may reach it.

The program runs in a closed box (bubblewrap): no network, no home folder, no other process, no key store of the system, no file of this computer except the programs of the system (/usr, without
/usr/local and /usr/etc: programs a person installed there keep their settings beside them) and its own file, and one small empty folder to write in, with limits on time, memory, processes and output. It stops when this command stops. So an instruction in the text can reach nothing outside. Without a working box the command refuses before it fetches
a request, on every system, and there is no switch to skip it. An agent program that calls a model over the network therefore does NOT work here yet.

Do not let an agent read the list of processes or the system's log as if they were yours: words of a request can stand there.

The program answers with one JSON object:
  {"result": "classes", "evidence": [{"name": <a class>, "quote": <literal words of the request>}]}
  {"result": "ask", "question": <one short line for the requester>}
  {"result": "escalate"}
Anything else, a failure or no answer in time sends the request to a person. There is no second attempt.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import platform
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator
from typing import Any

SECONDS = 600
MAX_ANSWER = 64 * 1024
LIMITS = ("/usr/bin/prlimit", "--as=536870912", "--nproc=16", f"--fsize={MAX_ANSWER + 1}", "--core=1", "--")  # memory of each process, how many, the size of a file; a core of 1 byte is none, also where a program of the system takes crashes
CEILING = ("/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect", "--description=crewhub intake box", "-p", "MemoryMax=512M", "-p", "MemorySwapMax=0", "-p", "TasksMax=32", "--")  # all of the box together
# machine -> (its number, the calls add_key, request_key, keyctl and io_uring_setup, the call socket)
SYSCALLS = {"x86_64": (0xC000003E, (248, 249, 250, 425), 41), "aarch64": (0xC00000B7, (217, 218, 219, 425), 198)}
NOT_STARTED = "the program does not start in the closed box, so nothing more was fetched: it sees only the programs of the system and its own file. A person takes the request"
BOX = "/usr/bin/bwrap"  # a fixed place: a name found on PATH could be anything
NO_BOX = "the program that reads a request runs only in a closed box, and this computer cannot make one: it needs Linux with bubblewrap 0.8 or newer and systemd for this user. No request was fetched"
FORMAT = __doc__.split("The program answers with one JSON object:\n")[1].split("Anything else")[0].strip()
Request = Callable[[str, str, Any], Any]


def key_filter() -> bytes:
    """A seccomp program: the calls of the kernel's own key store, which no namespace closes, io_uring and VSOCK sockets answer EPERM. Any other computer type: no box."""
    arch, denied, socket_call = SYSCALLS[platform.machine()]
    allow, refuse = 0x7FFF0000, 0x00050001
    code: list[tuple[int, int, int, int]] = [(0x20, 0, 0, 4), (0x15, 1, 0, arch), (0x06, 0, 0, refuse), (0x20, 0, 0, 0), (0x35, 0, 1, 0x40000000), (0x06, 0, 0, refuse)]
    for number in denied:
        code += [(0x15, 0, 1, number), (0x06, 0, 0, refuse)]
    code += [(0x15, 0, 3, socket_call), (0x20, 0, 0, 16), (0x15, 0, 1, 40), (0x06, 0, 0, refuse), (0x06, 0, 0, allow)]
    return b"".join(struct.pack("=HBBI", *step) for step in code)


def empty_keyring() -> Callable[[], None]:
    """For the child just before it starts: a session keyring of its own, so it holds no key of this login. Together with `key_filter`: either is enough."""
    call, number = ctypes.CDLL(None, use_errno=True).syscall, SYSCALLS[platform.machine()][1][2]

    def join() -> None:
        if call(number, 1, None) < 0:  # KEYCTL_JOIN_SESSION_KEYRING
            raise OSError("no keyring of its own")

    return join


@contextlib.contextmanager
def boxed(program: list[str]) -> Iterator[dict[str, Any]]:
    """What starts the program inside the box (`args`, `pass_fds`, `env` of a new process). It sees the system's programs, a copy of its own file and an empty folder;
    nothing else of this computer exists there. The box's own arguments go through a file, so their paths are not in the list of processes."""
    path = os.path.realpath(shutil.which(program[0]) or program[0])
    hidden = [d for d in ("/usr/local", "/usr/etc") if os.path.isdir(d) and not os.path.islink(d)]  # not from the system: a setting there can hold a key
    inside = path if path.startswith("/usr/") and not path.startswith(("/usr/local/", "/usr/etc/")) else "/program/run"
    with tempfile.TemporaryFile() as arguments, tempfile.TemporaryFile() as rules, open(path, "rb") as own:
        rules.write(key_filter())
        rules.seek(0)
        box = ["--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session", "--cap-drop", "ALL", "--clearenv", "--hostname", "box"]
        box += ["--seccomp", str(rules.fileno()), "--ro-bind", "/usr", "/usr"]
        for folder in hidden:
            box += ["--tmpfs", folder, "--remount-ro", folder]
        for name in ("bin", "sbin", "lib", "lib64"):
            if os.path.lexists(f"/{name}"):  # a link into /usr, or on an older system a folder of its own
                box += ["--symlink", f"usr/{name}", f"/{name}"] if os.path.islink(f"/{name}") else ["--ro-bind", f"/{name}", f"/{name}"]
        if inside != path:
            box += ["--perms", "0555", "--ro-bind-data", str(own.fileno()), inside]
        box += ["--proc", "/proc", "--ro-bind", "/dev/null", "/proc/keys", "--dev", "/dev", "--remount-ro", "/dev", "--size", "16777216", "--tmpfs", "/work", "--remount-ro", "/", "--chdir", "/work"]
        for name, value in (("PATH", "/usr/bin:/bin"), ("HOME", "/work"), ("TMPDIR", "/work"), ("LANG", "C.UTF-8")):
            box += ["--setenv", name, value]
        arguments.write(b"".join(a.encode() + b"\0" for a in box))
        arguments.seek(0)
        command = [*CEILING, BOX, "--args", str(arguments.fileno()), "--", *LIMITS, inside, *program[1:]]
        fds = [arguments.fileno(), rules.fileno(), *([own.fileno()] if inside != path else [])]
        yield {"args": command, "pass_fds": fds, "env": {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}, "cwd": "/", "preexec_fn": empty_keyring()}


def require_box() -> None:
    """Refuse where the box cannot be made: another system, no bubblewrap or systemd, or one that may not make a box here."""
    works = False
    if sys.platform == "linux" and platform.machine() in SYSCALLS:
        with contextlib.suppress(OSError, subprocess.SubprocessError), boxed(["/usr/bin/sh", "-c", "/usr/bin/true && exit 0"]) as start:
            works = subprocess.run(**start, stdin=subprocess.DEVNULL, capture_output=True, timeout=20).returncode == 0  # noqa: S603
    if not works:
        raise ValueError(NO_BOX)


def plain(text: str, limit: int) -> bool:
    """Short text on one line, with nothing invisible in it."""
    return 0 < len(text) <= limit and all(unicodedata.category(c)[0] != "C" and unicodedata.category(c) not in ("Zl", "Zp") for c in text)


def parsed(raw: bytes) -> dict[str, Any]:
    """The program's answer in the server's words, or `failed`. The server judges the content."""
    failed: dict[str, Any] = {"result": "failed"}
    try:
        found = json.loads(raw)
    except (ValueError, RecursionError):
        return failed
    if not isinstance(found, dict):
        return failed
    result = found.get("result")
    if result == "escalate" and set(found) == {"result"}:
        return {"result": "escalate"}
    if result == "ask" and set(found) == {"result", "question"} and isinstance(found["question"], str) and plain(found["question"], 500):
        return {"result": "ask", "question": found["question"]}
    if result == "classes" and set(found) == {"result", "evidence"} and isinstance(found["evidence"], list):
        rows = found["evidence"]
        if len(rows) <= 32 and all(isinstance(r, dict) and set(r) == {"name", "quote"} and all(isinstance(v, str) and plain(v, 200) for v in r.values()) for r in rows):
            return {"result": "classes", "evidence": rows}
    return failed


class NotStartedError(Exception):
    """The program itself perhaps never ran: a program can also end this way because a request asks it to."""


def ask_program(program: list[str], run: dict[str, Any], seconds: float = SECONDS) -> dict[str, Any]:
    # Named one by one: a field the server adds later does not reach the program by itself
    brief = {k: run[k] for k in ("safety", "prompt", "classes")} | {"request": {k: run["request"][k] for k in ("title", "body", "replies")}, "answerFormat": FORMAT}
    # Files, not pipes: a child of the program that outlives it cannot keep this command waiting.
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as answer:
        given.write(json.dumps(brief).encode())
        given.seek(0)
        try:
            with boxed(program) as start:
                child = subprocess.Popen(**start, stdin=given, stdout=answer, stderr=subprocess.DEVNULL, start_new_session=True)  # noqa: S603
        except (OSError, subprocess.SubprocessError):
            raise NotStartedError from None
        try:
            code = child.wait(seconds)
        except BaseException as exc:  # too late, or this command is stopped: our own child and its group, not yet waited for
            with contextlib.suppress(OSError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                return {"result": "failed"}
            raise
        if code in (126, 127):  # what every starter of programs says when there was nothing to start
            raise NotStartedError
        answer.seek(0)
        raw = answer.read(MAX_ANSWER + 1)
    return parsed(raw) if code == 0 and len(raw) <= MAX_ANSWER else {"result": "failed"}


def one(request: Request, project: str, program: list[str], refused: type[Exception]) -> str | None:
    """Handle one brief. None when nothing waits, else what was sent (`done` or `failed`)."""
    run = request("POST", f"/api/intake/{project}/lead/next", {})["run"]
    if run is None:
        return None
    road = f"/api/intake/{project}/lead/runs/{run['runId']}"
    started = True
    try:
        answer = ask_program(program, run)
    except NotStartedError:
        answer = {"result": "failed"}
        try:  # an empty made-up request: only when that does not start either, it is the program and not this text
            ask_program(program, run | {"request": {"title": "", "body": "", "replies": []}}, 60)
        except NotStartedError:
            started = False
    try:
        try:
            request("POST", road, answer)
        except refused as exc:
            if getattr(exc, "status", None) != 422:
                raise
            answer = {"result": "failed"}  # the server will not take this text: a person looks
            request("POST", road, answer)
    except refused as exc:  # never the sentence of the server: it answers to text from outside
        if getattr(exc, "status", None) != 409:
            raise ValueError(f"the answer was not saved (status {getattr(exc, 'status', None)}): a person takes this request") from None
        answer = {"result": "failed"}  # the request changed meanwhile, for example by a reply: that never stops the look at the others
    if not started:  # one request went to a person, not all that wait
        raise ValueError(NOT_STARTED)
    return "failed" if answer["result"] == "failed" else "done"


def advise(
    request: Request, project: str, program: list[str], refused: type[Exception], *, watch: float | None, say: Callable[[str], None]
) -> int:
    """All that waits now, one after the other; with `watch`, look again every so many seconds until it is stopped."""
    if not program or shutil.which(program[0]) is None:
        raise ValueError("name the program that reads a brief: --program '<command>'. Nothing is chosen for you")
    require_box()
    count = 0
    while True:
        while (sent := one(request, project, program, refused)) is not None:
            count += 1
            say(f"request {count}: {sent}")
        if watch is None:
            return count
        time.sleep(watch)
