#!/usr/bin/env python3
"""The daily backup of the crewhub SERVICE (CL-536 slice 4). Installed as `XD/bin/crewhub-backup`; run by crewhub-backup.service (timer, 02:30).

No argument from the timer; `crewhub service backup` gives `--by-hand`: somebody who asks for a backup and gets none must hear it. `--uploads-once` (CL-946): this run copies the uploads too, the flag stays as it is. It reads the manifest `XC/service.json` (the uploads flag), makes ONE daily snapshot folder (`service_backup.make_daily`: the online
SQLite backup, integrity-checked, a SHA256SUMS, the uploads archive only when the flag is on), prunes to the newest 7 `-daily` folders of this database (and 2 of each other one), and records
the outcome in `XS/backup/last-daily.json` for `crewhub service status`. The SQLite online backup reads a running database.

CL-951: somebody who stops crewhub to put an older backup back must still find it. So old backups are removed only while crewhub answers on its own socket AND
this job holds the lock of an update or restore; in doubt nothing goes. While an update or restore runs, the job waits. It never takes the lock of the
DATABASE, not even to look: a crewhub that starts at that instant would refuse. One backup at a time: the job holds a lock on the backup folder. No new file beside these two: the updater of an older release would not install it.

A failure is recorded (status goes red), is one sentence without a path, and ends with exit 1 (the unit fails);
it never stops the service. Standard library only; the siblings `service_backup.py` sit beside it.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # CL-491: the siblings below are imported from XD/bin; no __pycache__ there, which the uninstall does not know (it would keep XD)
sys.path.insert(0, str(Path(__file__).resolve().parent))


PYTHON_MARK = "CREWHUB_BACKUP_PYTHON"  # in the environment of the second start: there is never a third
NO_PYTHON = "crewhub's own Python is not there or does not start, so no backup was made"


def own_python(program: Path, given: list[str]) -> str | None:
    """Go on with crewhub's own Python (`XD/current/.venv`), in this same process. The first line of this file finds the first python3 on the PATH, and an agent that
    launchd loaded before an update still starts it that way. None: this is that Python, or `program` is not in an installation (no `current`). Else why no backup
    can be made. It compares the environment's folder: the program in it is a link to a Python that others use too."""
    current = program.parent.parent / "current"
    if not os.path.lexists(current):
        return None
    venv = current / ".venv"
    if os.path.realpath(sys.prefix) == os.path.realpath(venv):
        return None
    if PYTHON_MARK in os.environ:
        return NO_PYTHON
    python = str(venv / "bin" / "python")
    env = {name: value for name, value in os.environ.items() if name != "__PYVENV_LAUNCHER__"}  # a Mac's Python can leave this one: the next would take itself for that one
    try:
        os.execve(python, [python, "-B", str(program), *given], {**env, PYTHON_MARK: "1"})
    except OSError:
        return NO_PYTHON


WRONG_PYTHON = own_python(Path(__file__).resolve(), sys.argv[1:]) if __name__ == "__main__" else None  # before the import below: that opens SQLite
import service_backup  # noqa: E402


WAIT_SECONDS, LOOK_EVERY, ANSWER_SECONDS = 3600, 5, 5
NO_FOLDER_LOCK = frozenset({errno.EBADF, errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP})  # as in service_fs.py, which is not installed beside this file


class Busy(Exception):
    """An update or a restore holds the lock of `releases`, or another backup that of the backup folder."""


def hold(folder: Path, *, alone: bool = False) -> int | None:
    """Lock a folder, without waiting: `releases` is what an update and a restore hold for their whole run (`service_update._only_one`). Shared, or `alone`. None: this folder
    cannot be locked. Any other error is raised."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if alone else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        raise Busy from None
    except OSError as exc:
        os.close(fd)
        if exc.errno in NO_FOLDER_LOCK:
            return None
        raise


def answers(sock: Path) -> bool:
    """Does a running crewhub listen on its own socket? Opened and closed, nothing is sent. One that is too busy to take the connection counts as in doubt: False."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(ANSWER_SECONDS)
            probe.connect(str(sock))
            return True
    except OSError:
        return False


def wait_for_update(releases: Path, sleep: Callable[[float], None]) -> None:
    for _ in range(WAIT_SECONDS // LOOK_EVERY):
        try:
            fd = hold(releases)
        except Busy:
            sleep(LOOK_EVERY)
            continue
        except OSError:
            return
        if fd is not None:
            os.close(fd)
        return
    raise service_backup.BackupFailed("an update or restore of crewhub was busy for an hour, so no backup was made")


def unless_busy(releases: Path, remove: Callable[[], Any]) -> Any:
    """Whatever this job removes, it removes here: not while an update or a restore runs, and none can begin meanwhile."""
    try:
        fd = hold(releases)
    except (Busy, OSError):
        return None
    try:
        return remove()
    finally:
        if fd is not None:
            os.close(fd)


def run(home: str | None = None, *, free_bytes: int | None = None, sleep: Callable[[float], None] = time.sleep, by_hand: bool = False, uploads_once: bool = False, refused: str | None = None) -> int:
    home = home or os.environ.get("HOME", "")
    if not home.startswith("/"):
        print("crewhub-backup: HOME is not an absolute folder", file=sys.stderr)
        return 6
    xc, xs = Path(home) / ".config" / "crewhub-loops", Path(home) / ".local" / "state" / "crewhub-loops"
    backup = xs / "backup"
    releases = Path(home) / ".local" / "share" / "crewhub-loops" / "releases"
    late = service_backup.BackupFailed(refused) if refused else None
    try:
        if late is None:
            wait_for_update(releases, sleep)
    except service_backup.BackupFailed as exc:
        late = exc
    alone = None
    try:
        backup.mkdir(mode=0o700, exist_ok=True)
        alone = hold(backup, alone=True)
    except Busy:  # that one records what comes of it; nothing is written over its record
        if by_hand:
            print("crewhub-backup: NO backup was made: another one is running now. Wait until it is done, then try again.", file=sys.stderr)
            return 1
        print("crewhub-backup: another backup is running now, so this one made nothing")
        return 0
    except OSError:
        pass
    try:
        if alone is not None:  # the lock is ours, so no other backup is writing one now; before the copy, which asks for free space
            unless_busy(releases, lambda: service_backup.drop_half(backup))
        return _run(xc, xs, releases, late, free_bytes, uploads_once)
    finally:
        if alone is not None:
            os.close(alone)


def _run(xc: Path, xs: Path, releases: Path, late: Exception | None, free_bytes: int | None, uploads_once: bool = False) -> int:
    backup, sock = xs / "backup", xs / "run" / "api.sock"
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    last = service_backup.read_last(backup) or {}
    before = {"others": last.get("others"), "without_sums": last.get("without_sums"), "gone": last.get("gone")}  # a night that fails still says how much room those take: the disk can be full of them
    try:  # the run is marked FAILED first and replaced by its outcome: a run that dies half way (a full disk, a kill) leaves the status red
        service_backup.write_last(backup, {"ok": False, "at": at, "error": "the last run did not finish", **before})
    except OSError:
        pass
    folder = None
    try:
        if late is not None:
            raise late
        uploads = uploads_once or json.loads((xc / "service.json").read_text()).get("uploads_backup") is True
        folder, schema = service_backup.make_daily(xs)
        new = folder
        same = unless_busy(releases, lambda: service_backup.drop_if_same(new))
        folder = same or folder
        name = folder.name
        copy = folder / service_backup.DB
        if uploads:  # before anything old goes: a night that ends red because files would be missing removes nothing
            service_backup.check_whole(copy, xs, service_backup.on_disk(xs / "uploads"))
        removed = unless_busy(releases, lambda: service_backup.prune_daily(backup, name) if answers(sock) else []) or []
        archive = None
        if uploads:  # cleaned up before too: the copy asks for free space
            gone = unless_busy(releases, lambda: service_backup.prune_uploads(backup) if answers(sock) else []) or []
            archive = service_backup.make_uploads(xs, free_bytes=free_bytes, database=copy)
            unless_busy(releases, lambda: service_backup.prune_uploads(backup, len(gone)) if answers(sock) else [])
        later = service_backup.later_daily(backup, new.name)
        others = service_backup.others(backup, name)
        without = {"without_sums": service_backup.without_sums(backup)}
        if uploads:
            n, stays = service_backup.holds_gone(backup)
            without["gone"] = {"n": n, "stays": stays} if n else None
        kept = len(service_backup.old_daily(backup, name)) + (len(service_backup.old_uploads(backup)) if uploads else 0)
        note = "uploads off" if not uploads else (f"uploads {archive.name}" if archive else f"uploads unchanged since the last copy, {json.loads((backup / service_backup.LAST_UPLOADS).read_text())['name']}")
        service_backup.write_last(backup, {"ok": True, "at": at, "name": folder.name, "schema": schema, "uploads": uploads, "pruned": len(removed), "unchanged": same is not None, "kept": kept, "later": later, "others": others, **without})
        print(f"crewhub-backup: ok ({folder.name}{', the database has not changed since' if same else ''}, schema {schema}, {note}, {len(removed)} old removed)")
        if others:
            print(f"crewhub-backup: {service_backup.others_line({'others': others})}")
        if without["without_sums"]:
            print(f"crewhub-backup: {service_backup.without_sums_line(without, backup)}")
        if service_backup.gone_line(without):
            print(f"crewhub-backup: {service_backup.gone_line(without)}")
        if later:
            print(f"crewhub-backup: {later} backup(s) have a later date than the one just made: did the clock of this computer go back? The new one is kept.")
        return 0
    except Exception as exc:  # noqa: BLE001 - whatever happened is recorded, in one sentence without a path
        why = str(exc) if isinstance(exc, service_backup.BackupFailed) else f"an error stopped the backup ({type(exc).__name__})"
        made = {"name": folder.name} if folder is not None else {}  # CL-662: a refusal after the database snapshot was made says which snapshot it is
        try:
            service_backup.write_last(backup, {"ok": False, "at": at, "error": why, **before, **made})
        except OSError:
            pass
        print(f"crewhub-backup: FAILED: {why}" + (f" (the database snapshot {folder.name} was made)" if folder is not None else ""), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run(by_hand="--by-hand" in sys.argv[1:], uploads_once="--uploads-once" in sys.argv[1:], refused=WRONG_PYTHON))
