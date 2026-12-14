#!/usr/bin/env python3
"""CL-162: the verify-export watch. Run by `infra/user/crewhub-verify-export.timer` (a USER unit, every 30 minutes) on a host that has exported its agent inventory.

What it does, and nothing else:

1. No marker (`<cfg-dir>/crewhub-export.json`, looked at with an lstat, nothing followed): there is nothing to check. Exit 0, quiet. (`verify-export --require-marker` itself
   would call a missing marker a refusal, which is right for the restore scripts and wrong here.)
2. A marker: `crewhub agents verify-export --require-marker --cfg-dir D --ops-dir O` as a child (the `crewhub.py` beside this file, `python3 -I -B`, a fixed argv, its output
   captured and DISCARDED). The check is offline: no API, no key, no socket.
3. Exit 0: quiet; when an alert is open, ONE "ok again" line. Any other exit (or a timeout): ONE fixed line, built here from the host name, the time and the exit code,
   `herdr --session S agent prompt NAME LINE` for each `--notify NAME`. The CLI's own problem lines can name rows and values of the inventory, so they are never read, logged or
   forwarded: the line says "run by hand" and the person does.
4. No spam: `<state dir>/state.json` (0600, atomic) remembers the open alert; the same failure is sent again after `--repeat-hours` (default 4), a different exit code at once, and
   a recovery once. A failed prompt leaves the alert unsent, so the next run tries again.

Exit codes: 0 nothing to say or all said; 1 an alert or the recovery notice could not be delivered (the unit shows failed); 2 the arguments are wrong.
The installed unit can override the session and state directory derived from CHL_INSTANCE.
"""

import argparse
import contextlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
import types
from collections.abc import Callable
from pathlib import Path


def ancestor_writable_ok(path: str, mode: int, uid: int, gid: int, platform: str) -> bool:
    """Apply the same ancestor exceptions as crewhub_host._load_sibling."""
    permissions = stat.S_IMODE(mode)
    if not permissions & 0o022 or permissions & 0o1000:
        return True
    return platform == "darwin" and path == "/Applications" and uid == 0 and gid == 80 and not permissions & 0o002


def _load_instance() -> types.ModuleType:
    """Like crewhub_host._load_sibling, run only the bytes read from the checked file beside this script."""
    filename = "instance.py"
    real = os.path.realpath(__file__)
    namespace, unmapped = False, 65534
    try:
        with open(os.path.join(os.sep + "proc", "self", "uid_map")) as handle:
            namespace = [" ".join(line.split()) for line in handle.read().splitlines() if line.strip()] != ["0 0 4294967295"]
        with open("/proc/sys/kernel/overflowuid") as handle:
            unmapped = int(handle.read().strip())
    except (OSError, ValueError):
        pass
    system = ("/", "/home", "/var", "/var/home")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd, here = -1, ""
    try:
        for part in ["", *[each for each in real.split("/") if each][:-1]]:
            opened = os.open(part or "/", flags, dir_fd=fd if part else None)
            if fd >= 0:
                os.close(fd)
            fd = opened
            here = os.path.join(here or "/", part)
            info = os.fstat(fd)
            owned = here in system if namespace and info.st_uid == unmapped else info.st_uid in (0, os.getuid())  # the overflow uid is root's ONLY there
            if not owned:
                raise SystemExit(f"{here} belongs to somebody else: {filename} is not loaded from there: refused")
            if not ancestor_writable_ok(here, info.st_mode, info.st_uid, info.st_gid, sys.platform):  # CL-384: sticky, or /Applications on macOS; the folder that holds it is judged below
                raise SystemExit(f"{here} is writable by group or others: {filename} is not loaded from there: refused")
        if stat.S_IMODE(info.st_mode) & 0o022:  # the folder that holds it: not even a sticky one others can write (they could put a file there first)
            raise SystemExit(f"{here} is writable by group or others: {filename} is not loaded from there: refused")
        leaf = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)  # NONBLOCK: a FIFO there must not hang us
    except OSError as exc:  # a missing directory or file, or a link where a directory or the file should be
        raise SystemExit(f"{filename} cannot be loaded from {real} ({exc.strerror}): refused") from None
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        info = os.fstat(leaf)
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or stat.S_IMODE(info.st_mode) & 0o022 or info.st_nlink != 1:
            raise SystemExit(f"{here}/{filename} is not a plain file of ours (or root's), with one name, that others cannot write: refused")
        chunks = []
        while chunk := os.read(leaf, 1 << 16):
            chunks.append(chunk)
    except OSError as exc:
        raise SystemExit(f"{here}/{filename} cannot be read ({exc.strerror}): refused") from None
    finally:
        os.close(leaf)
    module = types.ModuleType("instance")
    module.__file__ = os.path.join(here, filename)
    try:
        exec(compile(b"".join(chunks), module.__file__, "exec"), module.__dict__)  # noqa: S102
        if not callable(module.instance_name) or not callable(module.state_root):
            raise ImportError
    except (Exception, SystemExit):
        raise SystemExit(f"export-watch: {module.__file__} is not usable: the program cannot start") from None
    return module


instance = _load_instance()

MARKER = "crewhub-export.json"  # the name `crewhub.EXPORT_MARKER` has (kept the same by hand: no test compares them)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
HINT = "run by hand: crewhub agents verify-export --require-marker"
VERIFY_TIMEOUT = 60
PROMPT_TIMEOUT = 20
EXIT_TIMEOUT = 124


class Usage(Exception):
    """A wrong argument: said once on stderr, exit 2."""


def parse(argv: list[str] | None) -> argparse.Namespace:
    try:
        session = instance.instance_name(os.environ)
        state = instance.state_root(os.environ) / "verify-export-watch"
    except ValueError as exc:
        raise Usage(str(exc)) from None
    parser = argparse.ArgumentParser(prog="crewhub_export_watch", description="verify-export, on a timer, with an alert to the named agents")
    parser.add_argument("--cfg-dir", required=True, help="where agents.tsv, the bundles and the export marker are")
    parser.add_argument("--ops-dir", required=True, help="where MODELS.md and nameplates.toml are")
    parser.add_argument("--notify", action="append", default=[], metavar="NAME", help="an agent to tell (herdr agent prompt NAME); repeat for each")
    parser.add_argument("--session", default=session, help="the herdr session the agents live in (default %(default)s)")
    parser.add_argument("--repeat-hours", type=float, default=4.0, help="send the same failure again after this many hours (default 4)")
    parser.add_argument("--state-dir", default=str(state), help="where the open alert is remembered (default %(default)s)")
    parser.add_argument("--crewhub", default=str(Path(__file__).resolve().with_name("crewhub.py")), help="the CLI to run (default: crewhub.py beside this file)")
    parser.add_argument("--herdr", default="herdr", help="the herdr to call (default: herdr on PATH)")
    parser.add_argument("--host", default=socket.gethostname(), help="the name the alert gives this host (default: its hostname)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        raise Usage("") from exc
    if not args.notify:
        raise Usage("--notify NAME is needed at least once")
    for name in args.notify:
        if not NAME_RE.fullmatch(name):
            raise Usage(f"--notify {name[:40]!r} is not an agent name (lower-case letters, digits and hyphens)")
    if not SESSION_RE.fullmatch(args.session):
        raise Usage(f"--session {args.session[:40]!r} is not a session name")
    if not 0 < args.repeat_hours <= 24 * 30:
        raise Usage("--repeat-hours must be more than 0 and at most 720")
    args.host = re.sub(r"[^A-Za-z0-9.-]", "-", args.host)[:64] or "host"
    return args


def marker_present(cfg_dir: str) -> bool:
    """Anything at the marker path counts as a marker (the cutover docs' rule): only a clean "not there" is absent."""
    try:
        os.lstat(Path(os.path.abspath(os.path.expanduser(cfg_dir))) / MARKER)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True  # unreadable is not absent: let the verifier say no
    return True


def run_verify(args: argparse.Namespace) -> int:
    """The verifier's exit code; its output is discarded, never read."""
    argv = [sys.executable, "-I", "-B", args.crewhub, "agents", "verify-export", "--require-marker", "--cfg-dir", args.cfg_dir, "--ops-dir", args.ops_dir]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=VERIFY_TIMEOUT, check=False)  # noqa: S603
    except subprocess.TimeoutExpired:
        return EXIT_TIMEOUT
    except OSError:
        return 127
    return done.returncode


# --- the state of an open alert ---------------------------------------------------------------------------------------------------------------


def state_path(args: argparse.Namespace) -> Path:
    return Path(os.path.abspath(os.path.expanduser(args.state_dir))) / "state.json"


def read_state(args: argparse.Namespace) -> dict | None:
    """The open alert, or None (also for a file that is not ours, not regular, or not what we wrote: it just means "no alert known")."""
    try:
        fd = os.open(state_path(args), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            return None
        data = json.loads(os.read(fd, 4096).decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    if isinstance(data, dict) and isinstance(data.get("code"), int) and isinstance(data.get("lastAlertAt"), (int, float)):
        return data
    return None


def open_state_dir(args: argparse.Namespace) -> int:
    """The state directory as an fd: made 0700 when missing (its parents must exist), never a link, ours, not writable by others."""
    path = state_path(args).parent
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise OSError(f"{path} is not ours or is writable by others")
    return fd


def write_state(args: argparse.Namespace, state: dict | None) -> None:
    """Atomic: a temp file in the directory (0600, fsynced), then a rename; None removes the file."""
    fd = open_state_dir(args)
    try:
        if state is None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink("state.json", dir_fd=fd)
            return
        tmp = f".state-{os.getpid()}.tmp"
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
        try:
            os.write(out, (json.dumps(state) + "\n").encode())
            os.fsync(out)
        finally:
            os.close(out)
        os.rename(tmp, "state.json", src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


# --- the alert --------------------------------------------------------------------------------------------------------------------------------


def stamp(now: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(now))


def prompt(args: argparse.Namespace, name: str, line: str) -> bool:
    """`herdr --session S agent prompt NAME LINE`; what herdr answers is not echoed (a name it does not know is said as ours, once)."""
    argv = [args.herdr, "--session", args.session, "agent", "prompt", name, line]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROMPT_TIMEOUT, check=False)  # noqa: S603
    except FileNotFoundError:
        print(f"export-watch: herdr ({args.herdr}) was not found: {name} was not told", file=sys.stderr)
        return False
    except (OSError, subprocess.TimeoutExpired):
        print(f"export-watch: herdr did not answer: {name} was not told", file=sys.stderr)
        return False
    if done.returncode == 0:
        return True
    unknown = b"agent_not_found" in done.stderr
    print(f"export-watch: {name} was not told ({'herdr does not know that agent' if unknown else f'herdr exit {done.returncode}'})", file=sys.stderr)
    return False


def tell(args: argparse.Namespace, line: str) -> bool:
    """Every name is tried, whatever the others did; True when all were told."""
    return all([prompt(args, name, line) for name in args.notify])


def watch(args: argparse.Namespace, now: float) -> int:
    if not marker_present(args.cfg_dir):
        with contextlib.suppress(OSError):
            if read_state(args) is not None:
                write_state(args, None)  # the export is gone: an old alert is moot
        return 0
    code = run_verify(args)
    state = read_state(args)
    if code == 0:
        if state is None:
            return 0
        if not tell(args, f"verify-export OK again on {args.host} at {stamp(now)} (was exit {state['code']})."):
            return 1  # the state stays: the next run says it again
        try:
            write_state(args, None)
        except OSError:
            print("export-watch: the alert state could not be cleared: the OK line may come again", file=sys.stderr)
            return 1
        return 0
    due = state is None or state["code"] != code or now - float(state["lastAlertAt"]) >= args.repeat_hours * 3600
    if not due:
        return 0
    line = f"verify-export REFUSED on {args.host} at {stamp(now)}: exit {code}; {HINT}"
    if not tell(args, line):
        return 1  # not recorded: the next run tries again
    try:
        write_state(args, {"code": code, "firstAt": state["firstAt"] if state and state["code"] == code else now, "lastAlertAt": now})
    except OSError:
        print("export-watch: the alert state could not be written: the same line may come again", file=sys.stderr)
        return 1
    return 0


FAILED_FILE = "WATCH-FAILED"  # written by crewhub-verify-export-failed.service when this unit fails; a clean run removes it


def clear_failed(args: argparse.Namespace) -> None:
    """A run that went through (exit 0) removes the failure note, so the morning check sees only a failure that is still true. Best effort: never an error of its own."""
    try:
        fd = os.open(state_path(args).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.unlink(FAILED_FILE, dir_fd=fd)
    finally:
        os.close(fd)


def main(argv: list[str] | None = None, *, clock: Callable[[], float] = time.time) -> int:
    try:
        args = parse(argv)
    except Usage as exc:
        if str(exc):
            print(f"export-watch: {exc}", file=sys.stderr)
        return 2
    code = watch(args, clock())
    if code == 0:
        clear_failed(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
