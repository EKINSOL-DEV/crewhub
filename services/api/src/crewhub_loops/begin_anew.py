"""CL-962: `python -m crewhub_loops.begin_anew`: the one way to begin with an empty database where
crewhub ran before. A person types it; no setting does this, for a setting stays in its file.

It removes nothing but the note, and that LAST: cut off anywhere, crewhub still does not start by
itself with an empty database, and the command can be run again. What is left of the earlier
database goes into a new folder beside it; the uploaded files into a new folder INSIDE the uploads
folder, for in a container only that folder is kept. The backups stay where they are."""

import os
import sqlite3
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops import backup_gate, has_run, owner_lock, serve
from crewhub_loops.domain import intake_mark
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import Settings

WORDS = "BEGIN ANEW"
NAME = "before-anew-"
REFUSED = 6


class Refused(RuntimeError):  # noqa: N818 (a decision, not a fault)
    """`reason`: the sentence, a fixed one with the paths of this installation."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _left(settings: Settings) -> tuple[list[Path], list[Path]]:
    """What moves: beside the database, and in the uploads folder."""
    path = settings.db_path
    try:
        os.scandir(path.parent).close()
        held = has_run.inside(path) if path.exists() and path.stat().st_size else "no_tables"
        if held == "accounts":
            raise Refused(f"there is a database with accounts at {path}: start crewhub")
        if held == "unknown":
            raise Refused(f"{path} cannot be read (in use, damaged, or no database)")
        mine = [path, path.with_name(f"{path.name}-shm"), path.with_name(intake_mark.NAME)]
        files = [p for p in mine if os.path.lexists(p)] + has_run.beside(path)
        root = settings.uploads_dir
        parts = list(os.scandir(root)) if root.exists() else []
        uploads = [
            Path(e.path)
            for e in parts
            if e.name in ("intake", ".aside") or (len(e.name) == 4 and e.name.isdecimal())
        ]
    except OSError:
        raise Refused(
            f"{path.parent} or {settings.uploads_dir} cannot be read. That is not the same as"
            " gone: is the disk connected, and may this user read it?"
        ) from None
    return files, uploads


def _move(things: list[Path], into: Path) -> None:
    if things:
        outside()
        into.mkdir(mode=0o700)  # refuses a name that is there: nothing is written over
        for thing in things:
            thing.rename(into / thing.name)


def begin_anew(settings: Settings, ask: Callable[[str], str], say: Callable[[str], None]) -> bool:
    """False: the words were not typed, or there was nothing to do. `Refused` before a change."""
    if not settings.db_path.parent.is_dir():  # taking the lock would make it
        raise Refused(
            f"the folder {settings.db_path.parent} is not there. Is the disk not connected? Is it"
            " really lost, make the folder first"
        )
    try:
        lock = owner_lock.take(
            settings.state_dir, road=owner_lock.ROAD_TOOL, release_id=settings.release_id
        )
    except owner_lock.OwnerLockError:
        raise Refused(
            f"crewhub runs, or another command of it does, or {settings.state_dir} is not a folder"
            " of this user: stop crewhub first"
        ) from None
    try:
        files, uploads = _left(settings)
        note = settings.has_run_file
        noted = note != Path() and os.path.lexists(note)
        if not (noted or files or uploads or has_run.signs(settings)):
            say("There is nothing here of an earlier database: just start crewhub.")
            return False
        stamp = f"{NAME}{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        aside, kept = settings.db_path.with_name(stamp), settings.uploads_dir / stamp
        say("crewhub begins with an EMPTY database: no projects, tickets or accounts.")
        say("Nothing is thrown away. This is moved:" if files or uploads else "Nothing is moved.")
        for things, into in ((files, aside), (uploads, kept)):
            if things:
                say(f"  {', '.join(p.name for p in things)} -> {into}")
        say("The backups stay where they are, and crewhub never removes what is moved.")
        if ask(f"Type {WORDS} to go on: ").strip() != WORDS:
            say("Nothing was changed.")
            return False
        _move(files, aside)
        _move(uploads, kept)
        serve.migrate_only(settings, anew=True)
        if noted:  # last: until here a start still refuses
            outside()
            note.unlink()
        say("Done. Start crewhub: it is a first installation now.")
        return True
    finally:
        if lock is not None:
            lock.release()


def main() -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("This command asks a question: run it in a terminal. Nothing was changed.")
        return 2
    try:
        begin_anew(Settings(), input, print)
    except Refused as exc:
        print(f"begin anew: {exc.reason}", file=sys.stderr)
        return REFUSED
    except (OSError, sqlite3.Error, backup_gate.BackupGateRefused) as exc:
        print(
            f"begin anew: it did not end ({type(exc).__name__}). Nothing is lost: solve that, and"
            " run the command again",
            file=sys.stderr,
        )
        return REFUSED
    except (EOFError, KeyboardInterrupt):
        print("\nNothing was changed.", file=sys.stderr)
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main())
