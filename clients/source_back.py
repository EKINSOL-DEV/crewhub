"""CL-926: `crewhub go-back`: the version you had, in one command, or the reason why not.

It compares what the older version can read with the database: the number of the program and the
number of every plugin with tables. When one is newer, `source` stays, and it names the copies of
the database that the older version can read. It says first what going back costs, and does it only
with `--yes`. The command that it prints for a copy sets the database of today aside first, whole:
nothing of a person is lost by following it. It never puts a copy back, copies a plugin or removes anything by itself.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import os
import re
import shlex
import sqlite3
import sys
import time
from pathlib import Path

import source_versions
from source_errors import Refused
from source_files import alone
from source_own import work_not_in

CORE = "services/api/src/crewhub_loops/db/migrations"
COPY = re.compile(r"(?:kept-\d+-)?before-\d+-[a-z0-9-]+-(\d{8})T(\d{4})\d\dZ\.db", re.ASCII)


def files_of(folder: Path) -> list[tuple[int, Path]]:
    """The migrations 1..n of a folder, as the program numbers them."""
    return sorted((int(f.name[:3]), f) for f in folder.glob("[0-9][0-9][0-9]_*.sql"))


def newer_than(version: Path, database: Path) -> list[str]:
    """What this database holds that the version cannot read. Empty: it can start on it."""
    # At rest: `immutable`, or a read-only look would leave a -wal and a -shm behind.
    rest = "" if database.with_name(database.name + "-wal").exists() else "&immutable=1"
    with contextlib.closing(
        sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro{rest}", uri=True, timeout=5)
    ) as db:
        have = int(db.execute("PRAGMA user_version").fetchone()[0])
        table = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'plugin_schema'"
        rows = "SELECT plugin_id, version, checksum FROM plugin_schema ORDER BY 1"
        plugins = db.execute(rows).fetchall() if db.execute(table).fetchone() else []
    known = files_of(version / CORE)
    if not known:
        raise Refused(f"cannot see which database {version} can read; nothing was changed")
    out = [f"the database is version {have}, it knows {known[-1][0]}"] if have > known[-1][0] else []
    for name, applied, said in plugins:
        if not (version / "plugins" / name).is_dir():
            continue  # it keeps the tables of a plugin that it does not have, and starts
        files = files_of(version / "plugins" / name / "migrations")
        digest = hashlib.sha256()
        for number, path in files[:applied]:
            digest.update(f"{number}:".encode() + path.read_bytes())
        if len(files) < applied:
            out.append(f"the plugin {name} is at version {applied}, it knows {len(files)}")
        elif digest.hexdigest() != said:
            out.append(f"the plugin {name} has other tables than it knows")
    return out


def copies_for(version: Path, folder: Path) -> list[str]:
    """The copies of the database that this version can read, the oldest first."""
    found = []
    for path in folder.glob("*before-*.db"):
        name = COPY.fullmatch(path.name)
        with contextlib.suppress(sqlite3.Error, OSError):
            if name and not newer_than(version, path):
                day, clock = name[1], name[2]
                when = f"{day[:4]}-{day[4:6]}-{day[6:]} {clock[:2]}:{clock[2:]} UTC"
                found.append((day + clock, f"{path.name}: {when}"))
    return [line for _, line in sorted(found)]


def refuse_running(root: Path) -> None:
    """A server from before the lock on the folder holds only the one beside its database."""
    with contextlib.suppress(FileNotFoundError):
        fd = os.open(root / "data/state/.owner.lock", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("CrewHub is running; stop it first. Nothing was changed") from None
        finally:
            os.close(fd)
    if sys.platform == "darwin":
        from source_service import main as service

        service(root, ["check-stopped"])


def main(root: Path, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="crewhub go-back", description="Go back to a version you had.")
    parser.add_argument("version", nargs="?", help="its name; without one it lists them")
    parser.add_argument("--yes", action="store_true", help="do it; without this it only looks")
    args = parser.parse_args(argv)
    with alone(root):
        refuse_running(root)
        now, others, folder = None, [], root / "versions"
        if folder.is_dir():  # looking makes nothing in an installation without it
            source_versions.settle(root)
            now = source_versions.current(root)
            others = sorted(
                p.name
                for p in folder.iterdir()
                if p.name != now and source_versions.NAME.fullmatch(p.name) and source_versions.complete(p)
            )
        if now is None or not others:
            raise Refused(
                "there is no other version here to go back to. The guide has the steps with a"
                ' backup: "When an update stops halfway" in docs/install-source.md'
            )
        crewhub = shlex.quote(str(root / "crewhub"))
        if args.version is None:
            print(f"Running now: {now}. You can go back to:")
            for name in others:
                print(f"    {crewhub} go-back {name}")
            return 0
        if args.version not in others:
            raise Refused(f"{args.version} is not one of: {', '.join(others)}")
        then, state = folder / args.version, root / "data/state"
        database = state / "crewhub.db"
        try:
            newer = newer_than(then, database) if database.exists() else []
        except sqlite3.Error as exc:
            raise Refused(f"cannot read {database} ({exc}); nothing was changed") from exc
        if newer:
            lines = [f"{args.version} cannot read your database: {'; '.join(newer)}."]
            good = copies_for(then, state / "backup")
            if good:
                aside = state / time.strftime("set-aside-%Y%m%d-%H%M%S")
                put, kept = shlex.quote(str(aside)), shlex.quote(str(state / "backup"))
                lines += [
                    "Nothing was changed. These copies of the database it can read:",
                    *(f"    {line}" for line in good),
                    (
                        "Take the OLDEST one that was made AFTER you last used that version. What you"
                        " did after that time is not in it, and links to newer files neither. The"
                        f" command first moves your database of today to {aside}: it stays there, and"
                        f" the present version, {now}, needs it when you come back. If the"
                        " command stops halfway, do not start CrewHub and do not give it again: move the"
                        " files in that folder back first. Before all this,"
                        f" save {shlex.quote(str(root / 'data/uploads'))}: the older version can remove"
                        " files that its database does not know. Then, with CrewHub stopped and"
                        " with the name of the copy for COPY:"
                    ),
                    # In ( ): a failure must not close the terminal. The database itself moves last.
                    (
                        f"    ( cd {shlex.quote(str(state))} && [ ! -e {put} ] &&"
                        f" cp {kept}/COPY crewhub.db.new && mkdir -m 700 {put} &&"
                        " for f in crewhub.db-shm crewhub.db-wal crewhub.db; do"
                        f' if [ -e "$f" ]; then mv "$f" {put}/ || exit 1; fi; done &&'
                        " mv crewhub.db.new crewhub.db )"
                    ),
                    f"    {crewhub} go-back {args.version} --yes",
                ]
            else:
                lines.append(
                    "Nothing was changed. There is no copy of the database left that it can read:"
                    " only those of the last two updates stay. Going back needs a backup of your own."
                )
            raise Refused("\n".join(lines))
        mine = work_not_in(folder / now, then)
        if mine:
            print("These plugins and changes of yours are not in the older version, or different there.")
            print(f"They stay in {folder / now} and do not come along:")
            for path in mine:
                print(f"    {path}")
        print(
            f"Your data stays. Save {root / 'data/uploads'} first: an older version can remove files"
            " that it does not know."
        )
        if not args.yes:
            print(f"Nothing was changed yet. To go back:\n    {crewhub} go-back {args.version} --yes")
            return 0
        source_versions.switch(root, args.version)
        print(f"Now it is {args.version}. {now} stays in {folder}. Start: {crewhub} start")
        installer = shlex.quote(str(folder / now / "scripts/install-source.sh"))
        print(f"To update again: bash {installer} --dir {shlex.quote(str(root))} --update")
    return 0
