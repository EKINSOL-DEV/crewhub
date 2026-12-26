"""CL-915: `crewhub-plugin-check`: before an update, say which plugin this version would not run.

The same judgement as the start (`loader.judge`), without the start: it reads each `plugin.json`
and, from the database opened read-only, the removal records and the ids that keep tables here. Of
the later refusals of the start it sees those that need no plugin code (`loader.refuse_unloadable`),
not a plugin whose code or migrations fail. It runs no code of a plugin and migrates nothing.

With `--before-build` (the installer) it also asks, when something will migrate, what
`migration_copy` asks at the start: room for the copy, and a database that is not damaged. With
`--trial-in` it then runs every migration on a copy there (`migration_trial.py`).

Exit codes: 0 every plugin runs, or each one that does not was named with `--leave-out`; 2 it cannot
look; 3 the database was made by a newer version; 4 this version would not start at all; 5 a plugin
would be left out; 6 the database cannot be copied and migrated;
7 a migration fails on the copy.
Never 1, which is also what a Python that fails ends with."""

import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from crewhub_loops import checked_copy, migration_copy
from crewhub_loops.db.migrate import (
    EXIT_SCHEMA_NEWER,
    SchemaNewer,
    check_opened,
    current_version,
    discover,
)
from crewhub_loops.plugins import loader, migration_trial
from crewhub_loops.plugins.errors import PluginError

# what to do, for the reasons whose sentence does not say it (the others say what to rename)
_NEWER = "install a version of the plugin made for this version of crewhub"
_STEP = {
    "hook_version": _NEWER,
    "sdk_version": _NEWER,
    "check_not_allowed": "install a version of the plugin without that check",
    "requires_left_out": "solve that plugin first",
}

EXIT_CANNOT_LOOK = 2
EXIT_WOULD_NOT_START = 4
EXIT_LEFT_OUT = 5
EXIT_NO_COPY = 6
EXIT_TRIAL_FAILED = 7


def read_kept(conn: sqlite3.Connection) -> tuple[set[str], list[str]]:
    """The built-ins an admin removed (as `bundled.read_removals` reads them), and the ids with a
    `plugin_schema` row. A table this database does not have yet is empty: the start makes it."""
    tables = {n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    removed: set[str] = set()
    if "bundled_removals" in tables:
        rows = conn.execute("SELECT plugin_id FROM bundled_removals WHERE restored_at IS NULL")
        removed = {str(n) for (n,) in rows}
    kept: list[str] = []
    if "plugin_schema" in tables:
        kept = [str(n) for (n,) in conn.execute("SELECT plugin_id FROM plugin_schema") if n]
    return removed, kept


def _open(path: Path) -> sqlite3.Connection:
    """Read-only. A database at rest (no `-wal`) is opened `immutable`: a plain read-only open of a
    WAL database makes a `-wal` and a `-shm` and leaves them behind."""
    real = Path(os.path.realpath(path))  # a symlink: the real file and its real sidecars
    at_rest = "" if real.with_name(real.name + "-wal").exists() else "&immutable=1"
    return sqlite3.connect(f"{real.as_uri()}?mode=ro{at_rest}", uri=True, timeout=5)


def report(
    directory: Path, removed: set[str], kept: list[str], accepted: Sequence[str], offer: bool = True
) -> tuple[int, list[str]]:
    """The exit code and the lines to print. `offer`: name `--leave-out` as a way to go on."""
    try:
        found, left_out = loader.judge(directory, removed, kept)
        loader.refuse_unloadable(found, removed)
    except PluginError as exc:
        return EXIT_WOULD_NOT_START, [f"this version would not start: {exc}"]
    lines = [f"{p.message} [{'accepted' if p.id in accepted else p.reason}]" for p in left_out]
    lines += [
        f"plugin {p.id}: what to do: {_STEP[p.reason]}" for p in left_out if p.reason in _STEP
    ]
    lines += [
        f"the plugin folder {name!r} is empty: crewhub starts without it" for name in found.empty
    ]
    out = {p.id for p in left_out}
    runs = {m.id for _, m in found}
    lines += [
        f"plugin {i}: " + ("nothing to leave out, it runs" if i in runs else "it is not installed")
        for i in accepted
        if i not in out
    ]
    if out - set(accepted):
        if offer:
            # an ID may begin with a dash, and would then read as an option of its own
            flags = " ".join(f"--leave-out{'=' if i[0] == '-' else ' '}{i}" for i in sorted(out))
            lines.append(f"to go on without {'it' if len(out) == 1 else 'them'}: {flags}")
        return EXIT_LEFT_OUT, lines
    lines.append(f"plugins: {len(found)} fit this version, {len(out)} left out")
    return 0, lines


def new_ones_wait(
    conn: sqlite3.Connection, plugins: Path, removed: set[str], kept: list[str]
) -> bool:
    """Whether a plugin that has nothing here yet brings migrations. A start makes no copy for that
    (`migration_copy.plugins_wait`); an update tries them on one all the same."""
    try:
        found, _ = loader.judge(plugins, removed, kept)
        applied = {row[0] for row in conn.execute("SELECT plugin_id FROM plugin_schema")}
        return any(
            discover(folder / "migrations")
            for folder, m in found
            if m.id not in applied and m.id not in found.without_migrations
        )
    except PluginError:
        return False  # `report` names it
    except ValueError:
        return True


def look_before_build(
    conn: sqlite3.Connection, database: Path, due: bool, damaged_ok: bool, trial: bool
) -> None:
    """Refuse now, while the installed program still works, what the first start would refuse.
    `trial`: the copy for it is checked, so the database is not read twice."""
    if due:
        migration_copy.refuse_without_room(database, database.parent, extra=migration_copy.BUILD)
        if damaged_ok or trial:
            return
        print("Looking whether the database is whole; a large one can take minutes…", flush=True)
        if not checked_copy.is_whole(conn):
            raise migration_copy.BackupGateRefused(migration_copy.DAMAGED)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="crewhub-plugin-check",
        description="Say which installed plugin this version of crewhub would not run."
        " Reads only; changes nothing.",
    )
    parser.add_argument("--plugins", type=Path, help="the plugins folder (default: the server's)")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--db", type=Path, help="the database file (default: the server's)")
    which.add_argument(
        "--no-database",
        action="store_true",
        help="there is none yet: judge the plugins themselves",
    )
    parser.add_argument(
        "--leave-out",
        action="append",
        default=[],
        metavar="ID",
        help="this plugin may be left out (repeat for more)",
    )
    parser.add_argument(
        "--no-offer",
        action="store_true",
        help="do not name --leave-out as a way to go on (`crewhub service update` has none)",
    )
    parser.add_argument("--before-build", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--trial-in", type=Path, metavar="FOLDER", help=argparse.SUPPRESS)
    parser.add_argument("--migrate-damaged", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    directory, database = args.plugins, args.db
    try:
        if directory is None or (database is None and not args.no_database):
            from crewhub_loops.settings import Settings

            settings = Settings()
            directory = directory or loader.plugins_dir(settings)
            database = database or settings.db_path
        if args.db is not None and not args.db.is_file():
            raise FileNotFoundError("there is no database")
        removed: set[str] = set()
        kept: list[str] = []
        trial = False
        # none: a first start, which keeps nothing yet
        if not args.no_database and database is not None and database.exists():
            conn = _open(database)
            try:
                check_opened(conn)
                removed, kept = read_kept(conn)
                if args.before_build:
                    due = migration_copy.is_pending(conn, directory) or (
                        current_version(conn) > 0 and new_ones_wait(conn, directory, removed, kept)
                    )
                    trial = due and args.trial_in is not None and not args.migrate_damaged
                    look_before_build(conn, database, due, args.migrate_damaged, trial)
            finally:
                conn.close()
        code, lines = report(directory, removed, kept, args.leave_out, not args.no_offer)
        if trial and code == 0 and database is not None:
            print("Trying the update on a copy of your database first…", flush=True)
            found, _ = loader.judge(directory, removed, kept)
            lines += migration_trial.run(database, found, directory, args.trial_in, _open)
    except SchemaNewer as exc:
        code, lines = EXIT_SCHEMA_NEWER, [str(exc)]
    except migration_copy.BackupGateRefused as exc:
        code, lines = EXIT_NO_COPY, [str(exc)]
    except migration_trial.TrialFailed as exc:
        code, lines = EXIT_TRIAL_FAILED, [str(exc)]
    except (OSError, sqlite3.Error) as exc:
        why = f"cannot check the plugins ({type(exc).__name__}: {exc}); the database is {database}"
        code, lines = EXIT_CANNOT_LOOK, [why]
    except Exception as exc:  # noqa: BLE001 - every way of not looking is exit 2, never "it fits"
        code, lines = EXIT_CANNOT_LOOK, [f"cannot check the plugins: {type(exc).__name__}"]
    for line in lines:
        print(f"crewhub-plugin-check: {line}", file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
