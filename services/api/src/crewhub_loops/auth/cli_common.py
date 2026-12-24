"""Shared by `crewhub-users` and `crewhub-agents`: open the API's database and seed it."""

import sqlite3
import sys
from pathlib import Path

from crewhub_loops import backup_gate, has_run, owner_lock
from crewhub_loops.db.connection import Database
from crewhub_loops.db.drain import DrainRequired
from crewhub_loops.db.migrate import SchemaNewer, exit_newer
from crewhub_loops.domain import journal_days
from crewhub_loops.fault_record import FULL_MAYBE_SAVED, is_full
from crewhub_loops.seed.config_loader import seed_all
from crewhub_loops.settings import Settings


def open_db(settings: Settings | None = None) -> Database:
    """The same SQLite file as the API (WAL, busy timeout), migrated and seeded, so a CLI run
    on a fresh install works before the API ever started."""
    settings = settings or Settings()
    try:
        owner_lock.hold_for_tool(
            settings
        )  # CL-536: in the service profile a tool never runs beside the API
    except owner_lock.OwnerLockError as exc:
        raise SystemExit(f"{sys.argv[0].rsplit('/', 1)[-1]}: {exc}") from None
    try:
        db = has_run.open_database(settings)
    except has_run.NotThere as exc:  # CL-962: a command makes no empty one either
        print(f"{sys.argv[0].rsplit('/', 1)[-1]}: {exc}", file=sys.stderr)
        raise SystemExit(has_run.EXIT_NOT_THERE) from None
    except (
        SchemaNewer
    ) as exc:  # CL-292: an older program on a newer database, refused before a write
        exit_newer(exc)
    try:
        # CL-444: the CLI may create the database before the server does; CL-536: the same gate
        with db.exclusive(
            "command line: the gated migration, one process, no other thread"
        ) as conn:
            backup_gate.migrate(conn, settings)
    except DrainRequired as exc:  # a pending migration waits for a drained database (CL-75)
        db.close()
        raise SystemExit(f"{sys.argv[0].rsplit('/', 1)[-1]}: {exc}") from None
    except SchemaNewer as exc:
        db.close()
        exit_newer(exc)
    except backup_gate.BackupGateRefused as exc:
        db.close()
        raise SystemExit(f"{sys.argv[0].rsplit('/', 1)[-1]}: {exc}") from None
    journal_days.command_begins(db)
    seed_all(db, settings.config_dir)
    return db


def close_db(db: Database) -> None:
    """The end of a command that began with `open_db`: what it wrote is counted for the day."""
    journal_days.command_ends(db)
    db.close()


def full_disk(fault: sqlite3.Error | OSError) -> int:
    """The end of a command on a full disk: the sentence that the page has too, no Python error.
    Any other fault goes on as it was."""
    if not is_full(fault):
        raise fault
    print(f"error: {FULL_MAYBE_SAVED[1]}", file=sys.stderr)
    return 1


def read_secret(path: str | None, *, prompt: str) -> str:
    """A password or key from `--…-file`, else a tty prompt, else stdin. Never from argv."""
    if path:
        return Path(path).read_text().rstrip("\r\n")
    if sys.stdin.isatty():
        import getpass

        return getpass.getpass(prompt)
    return sys.stdin.read().rstrip("\r\n")
