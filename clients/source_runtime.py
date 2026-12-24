"""Local source installation: one foreground API serving the built browser app.

This runner is separate from the signed service and desktop launchers. Its
optional macOS LaunchAgent runs this same local app, without external agent jobs.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import importlib.util
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from source_errors import Refused, refuse_half_update, refuse_newer_plugins, way_out
from source_files import in_use, write_whole

# CL-926: the real folder of THIS version, settled once, at the start. `<root>/source` may be a link,
# and an update can point it at another version while this one runs. Everything of the program comes
# from here; what is printed for a person or kept in the macOS service file says `<root>/source`.
OWN = Path(__file__).resolve().parents[1]


def program_python() -> str:
    """The Python of this version. Without one (stopping a service with the system's), our own."""
    own = OWN / "services/api/.venv/bin/python"
    return str(own) if own.exists() else sys.executable


def valid_config(owner: str, port: int) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,31}", owner) or owner in {
        "system",
        "legacy-import",
        "owner-unset",
        "crewhub-lead",
        "postman",
        "team-probe",
        "builder",
    }:
        raise Refused("choose an owner ID of 2–32 lowercase letters, digits or hyphens")
    if not 1024 <= port <= 65535:
        raise Refused("port must be from 1024 to 65535")


def environment(root: Path, owner: str, port: int) -> dict[str, str]:
    # Settings from another CrewHub must never select its database, bind address,
    # desktop/service mode, or public origin for this installation.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("CHL_")
    }
    origin = f"http://127.0.0.1:{port}"
    env.update(
        {
            "CHL_OWNER_USER_ID": owner,
            "CHL_STATE_DIR": str(root / "data/state"),
            "CHL_HAS_RUN_FILE": str(root / "has-run.json"),  # CL-962: beside config.json
            "CHL_UPLOADS_DIR": str(root / "data/uploads"),
            "CHL_SOCKET_PATH": str(root / "run/api"),
            "CHL_CONFIG_DIR": str(OWN / "config/generic"),
            "CHL_PLUGINS_DIR": str(OWN / "plugins"),
            "CHL_SKILLS_DIR": str(OWN / "skills"),
            "CHL_WEB_DIR": str(OWN / "apps/web/dist"),
            "CHL_AGENT_HOME": str(Path.home()),
            "CHL_HOST": "127.0.0.1",
            "CHL_PORT": str(port),
            "CHL_PUBLIC_URL": origin,
            "CHL_ALLOWED_ORIGINS": origin,
            "CHL_ALLOWED_HOSTS": "127.0.0.1,localhost",
            "CHL_COOKIE_SECURE": "false",
            "CHL_DISPATCH_INITIAL": "gated",
            "CHL_DECODE_WATCHDOG": "true" if sys.platform == "darwin" else "false",
        }
    )
    return env


def read_config(path: Path) -> tuple[str, int]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        owner, port = config["owner"], config["port"]
        if not isinstance(owner, str) or type(port) is not int:
            raise ValueError
        valid_config(owner, port)
    except (OSError, ValueError, KeyError, TypeError, Refused) as exc:
        raise Refused(
            "config.json is missing or invalid; repair its owner and port values "
            "(reinstalling preserves this file)"
        ) from exc
    return owner, port


def cut_off_owner(text: str) -> str | None:
    """None when this is not the beginning of a config.json that `init` was writing. Otherwise the
    owner in it, or "" when even that was cut off. (A power cut can leave zeros.)"""
    text, begin = text.strip("\0"), '{"owner": "'
    if begin.startswith(text):
        return ""
    owner, quote, rest = text.removeprefix(begin).partition('"')
    if not text.startswith(begin) or not re.fullmatch(r"[a-z0-9-]*", owner):
        return None
    if not quote:
        return ""
    return owner if re.fullmatch(r', "port": \d*', rest) or ', "port": '.startswith(rest) else None


def initialise(root: Path, owner: str, port: int) -> None:
    """Saved choices stay. Only what an older installer was still writing when it was cut off is
    written again, and only before there is a database: that one belongs to its owner."""
    path = root / "config.json"
    if path.exists():
        cut = None
        if not (root / "data/state/crewhub.db").exists():
            with contextlib.suppress(OSError, ValueError):
                cut = cut_off_owner(path.read_text(encoding="utf-8"))
        if cut is None:
            read_config(path)
            return
        with contextlib.suppress(Refused):
            valid_config(cut, port)
            owner = cut
        print(f"config.json was cut off while it was written. Now: owner {owner}, port {port}")
    write_whole(path, json.dumps({"owner": owner, "port": port}) + "\n")


def copy_database(root: Path, *, damaged: bool = False) -> None:
    """A checked copy of the database beside `data/state`, before a half update may change it.
    The function comes from the source files: the installed program can be incomplete now."""
    database, folder = root / "data/state/crewhub.db", root / "data"
    if not database.exists():
        return
    path = OWN / "services/api/src/crewhub_loops/checked_copy.py"
    spec = importlib.util.spec_from_file_location("checked_copy", path)
    checked_copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checked_copy)
    copy = folder / time.strftime("crewhub-before-%Y%m%d-%H%M%S.db")
    held = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one copy at a time
        if copy.exists():
            raise FileExistsError(errno.EEXIST, "it exists already; try again")
        bad = folder / f"damaged-{copy.name}" if damaged else None
        copy = checked_copy.copy(database, copy, if_damaged=bad)
    except checked_copy.Damaged:
        raise Refused(
            "the database is damaged, so it was not copied. Nothing was started. To go on all the"
            " same, once, add --migrate-damaged: what is damaged can get lost for good"
        ) from None
    except (checked_copy.CopyFailed, OSError, sqlite3.Error) as exc:
        why = str(exc) or "the copy is not good, the database itself is"
        raise Refused(
            f"the database could not be copied to {copy}: {why}. Nothing was started"
        ) from exc
    finally:
        os.close(held)
    print(f"The database is copied to {copy}")


def migrate_first(env: dict[str, str], *, damaged: bool = False) -> None:
    """CL-926: copy and migrate the database in view, before anything else opens it, and on a Mac
    before the service is loaded: that start has 60 seconds. Nothing to migrate: it does nothing."""
    argv = [program_python(), "-m", "crewhub_loops.serve", "--migrate-only"]
    argv += ["--migrate-damaged"] if damaged else []
    # (close_fds: it holds the lock of in_use too, so no installer comes in when only we are killed.)
    if subprocess.run(argv, env=env, check=False, close_fds=False).returncode:
        raise Refused("nothing was started; the reason is above")


QUICK_STARTS = "run/service-starts"
LASTED, PATIENT_AFTER, PATIENCE_S = 60, 3, 900


def slow_down(root: Path) -> None:
    """CL-920: launchd starts a server that ended again after ten seconds. One that fails every time
    would fill the log. From the fourth start in a row that did not last a minute, wait a quarter of
    an hour first. `crewhub service start` takes the note away, and that ends a wait. The caller
    holds no lock here: the installer that repairs this must be able to run."""
    note = root / QUICK_STARTS
    try:
        recent = 0 <= time.time() - note.stat().st_mtime < LASTED
        quick = int(note.read_text(encoding="ascii")) + 1 if recent else 0
    except (OSError, ValueError):
        quick = 0
    if quick >= PATIENT_AFTER:
        at = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + PATIENCE_S))
        print(
            "crewhub: the server keeps stopping within a minute after its start; the reason is above."
            f" The next try is at {at}. To try at once: crewhub service start",
            file=sys.stderr,
            flush=True,
        )
        until = time.monotonic() + PATIENCE_S
        while note.exists() and time.monotonic() < until:
            time.sleep(1)
        if not note.exists():
            quick = 0
    with contextlib.suppress(OSError):  # a full disk has no room for a log either
        note.parent.mkdir(mode=0o700, exist_ok=True)
        note.write_text(str(quick), encoding="ascii")


NOT_THERE = 7  # what `crewhub_loops/has_run.py` ends with


def ran_before(root: Path, env: dict[str, str], *, quiet: bool) -> int:
    """CL-962: 0: go on. 7: crewhub ran here before and its database is not there, or that cannot
    be told; the question said it. Asked before the data folder is made: a disk that comes later
    must not find one in its place. `quiet`: the service, that tries again: the log keeps short."""
    database = root / "data/state/crewhub.db"
    try:
        if database.is_file() and database.stat().st_size:
            return 0  # the server looks at it itself
    except OSError:
        pass
    argv = [program_python(), "-m", "crewhub_loops.has_run", *([] if quiet else ["--say"])]
    code = subprocess.run(argv, env=env, check=False).returncode
    if code not in (0, NOT_THERE):
        raise Refused("cannot tell whether CrewHub ran here before; nothing was started")
    return code


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--owner", required=True)
    init.add_argument("--port", type=int, required=True)
    start = commands.add_parser(
        "start", help="run in this terminal; Ctrl+C stops the server"
    )
    start.add_argument(
        "--after-backup",
        action="store_true",
        help="after an update that stopped halfway: copy the database, then try to start",
    )
    start.add_argument(
        "--migrate-damaged",
        action="store_true",
        help="migrate, this once, a database that was damaged already: more can get lost",
    )
    commands.add_parser("serve", help=argparse.SUPPRESS)
    service = commands.add_parser("service", help="manage the macOS background service")
    service.add_argument("args", nargs=argparse.REMAINDER)
    commands.add_parser(
        "setup-code", help="replace an unused/expired first-account code"
    )
    users = commands.add_parser("users", help="account recovery; stop the server first")
    users.add_argument("args", nargs=argparse.REMAINDER)
    commands.add_parser(
        "begin-anew",
        help="begin with an empty database where CrewHub ran before; nothing is thrown away",
    )
    back = commands.add_parser("go-back", help="go back to a version you had, or say why not")
    back.add_argument("args", nargs=argparse.REMAINDER)
    remove = commands.add_parser("remove-version", help="remove an older version")
    remove.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.command == "init":
        valid_config(args.owner, args.port)
        initialise(root, args.owner, args.port)
        return 0
    if args.command == "service":
        from source_service import main as service_main

        # Stopping, looking and removing also work while the installer runs: it asks for them.
        starts = {"install", "start", "restart"}.intersection(args.args)
        with in_use(root) if starts else contextlib.nullcontext():
            return service_main(root, args.args)
    if args.command == "remove-version":
        from source_remove import main as remove_version

        return remove_version(root, args.args)
    if args.command == "go-back":
        from source_back import main as go_back

        return go_back(root, args.args)
    if args.command == "serve":
        slow_down(root)
    with in_use(root):
        return launch(root, args)


def launch(root: Path, args: argparse.Namespace) -> int:
    """`start`, `serve`, `users` and `setup-code`, while the installation is in use."""
    owner, port = read_config(root / "config.json")
    if len(os.fsencode(root / "run/api")) >= 104:
        raise Refused(
            "installation path is too long for the socket; use a shorter --dir"
        )
    after_backup = args.command == "start" and args.after_backup
    if not after_backup:
        refuse_half_update(root, service=args.command == "serve")
    if args.command in ("start", "serve") and not (root / "crewhub").exists():
        installer, _ = way_out(root, service=args.command == "serve")
        print(
            f"crewhub: the start command {root / 'crewhub'} is missing. CrewHub starts anyway; "
            f"this makes it again: {installer}",
            file=sys.stderr,
            flush=True,
        )
    env = environment(root, owner, port)
    if args.command == "begin-anew":  # it asks on the terminal, and refuses while a server runs
        os.execve(program_python(), [program_python(), "-m", "crewhub_loops.begin_anew"], env)
        return 0
    if ran_before(root, env, quiet=args.command == "serve"):
        return NOT_THERE
    for path in (root / "data/state", root / "data/uploads", root / "run"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if after_backup:
        env["CHL_MIGRATION_COPY"] = "off"  # copy_database makes the copy, below
    elif args.command in ("users", "setup-code"):
        migrate_first(env)
    if args.command == "users":
        python = program_python()
        os.execve(
            python,
            [python, "-m", "crewhub_loops.auth.users_cli", *args.args],
            env,
        )
    if args.command in ("start", "serve"):
        if not (OWN / "apps/web/dist/index.html").is_file():
            raise Refused("web build is missing; rerun the installer")
        # Fail before rotating the setup code or opening the database.
        try:
            with socket.socket() as probe:
                # Match serve.bind_tcp: completed requests in TIME_WAIT must not
                # prevent an immediate restart after the previous server stopped.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise Refused(
                    f"port {port} is already in use; stop that server or change port in config.json"
                ) from exc
            raise Refused(f"cannot listen on 127.0.0.1:{port}: {exc.strerror}") from exc
        if after_backup:
            refuse_newer_plugins(root)
            copy_database(root, damaged=args.migrate_damaged)
        elif args.command == "start":
            migrate_first(env, damaged=args.migrate_damaged)
    if args.command == "serve":
        # launchd redirects output to a log: never issue or print a setup code here.
        # The interactive installer/setup-code command issues it after readiness.
        os.execve(program_python(), [program_python(), "-m", "crewhub_loops.serve"], env)
        return 0
    # The token CLI returns 3 once the first account exists. Keep the token off
    # files and URLs; write it to stdout (the caller may explicitly redirect it).
    result = subprocess.run(
        [program_python(), "-m", "crewhub_loops.auth.setup_token"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 3):
        print(result.stderr, file=sys.stderr, end="")
        raise Refused("could not prepare setup; no server was started")
    if result.returncode == 0:
        print(f"\nOpen http://127.0.0.1:{port}/setup\nUser name: {owner}\nSetup code:")
        print(result.stdout.strip())
        print(
            "Choose your display name and password in the browser. The code expires in 24 hours."
        )
    elif args.command == "setup-code":
        print("Setup is complete. To reset a password: crewhub users set-password <id>")
        return 3
    if args.command == "setup-code":
        return 0
    print(
        f"\nStarting CrewHub at http://127.0.0.1:{port}/ — wait for 'Application startup complete'."
    )
    print("Press Ctrl+C to stop; run this command again to restart.", flush=True)
    os.execve(program_python(), [program_python(), "-m", "crewhub_loops.serve"], env)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        print(f"crewhub: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
