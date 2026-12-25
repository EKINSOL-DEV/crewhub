"""CL-926: a checked copy of the database before a migration changes it.

Something will migrate (the program, or a plugin that already has tables here), so copy. For the
program that happens inside the write lock of the migration (`db/migrate.py`, `before`): nobody
writes between the two. A plugin migrates later, in the loader: until then the owner lock keeps
another server out, and nothing listens yet. `crewhub users` and `crewhub setup-code` take no lock:
the guide says to stop them. The signed service, the desktop app and a deploy that makes its own
backup do without it.

The copies of an update that has not ended, `before-<n>-<step>-<UTC>.db`, are one set. It is closed
when the server has really started, plugins included; the last two sets stay, of ONE database (and
two copies of each other one). The program never says
which copy is the one from before the update: versions without this work can have run in between. It
names them all, and the person knows when they last used the older one. Numbers: clocks go back.
"""

import logging
import re
import shlex
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from crewhub_loops import checked_copy, disk_room, has_run
from crewhub_loops.db.migrate import current_version, discover
from crewhub_loops.owner_lock import OwnerLock
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.settings import Settings

if TYPE_CHECKING:
    from crewhub_loops.domain import journal_days

log = logging.getLogger(__name__)

MARGIN = 200 << 20
BUILD = 500 << 20  # what the installer itself may use between its check and the first start
OUTSIDE = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR)
NAME = re.compile(
    r"(?:kept-(\d+)-)?(damaged-)?before-(\d+)-[a-z0-9-]+-(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)\d\dZ\.db",
    re.ASCII,
)
IN_USE = "Another program has it open. Start again when that is done."
NOT_READ = (
    "Look whether the disk is there, and whether this user may read and write in that folder."
    " Without that a new start does not help."
)
WAY_BACK = (
    "The way back: check out the version you had and run the installer again (with Docker:"
    ' "Go back to the version you had" in docs/compose.md).'
)
RISK = (
    "what is damaged can get lost for good, or the migration can fail; a copy of the damaged"
    " database is kept"
)
DAMAGED = (
    "migrations: REFUSED: your database was damaged already, before this update. Nothing was"
    f" changed. {WAY_BACK} To migrate it all the same, once: `crewhub start --migrate-damaged`, or"
    " for the macOS service `crewhub service restart --migrate-damaged` (`crewhub` is the file in"
    f" your installation folder; with Docker: docs/compose.md). The risk: {RISK}."
)


class BackupGateRefused(RuntimeError):  # noqa: N818 (the name the design uses)
    """A migration is pending and there is no good backup: the server does not start."""


def wanted(settings: Settings) -> bool:
    return settings.migration_copy == "on" and not settings.service_profile


def plugins_wait(conn: sqlite3.Connection, directory: Path) -> bool:
    """Whether a plugin with tables here brings more migrations than were applied. The loader runs
    them, after its checks, as ever. A folder that it refuses is the loader's to name. A migration
    file with a wrong name counts as waiting: another plugin can migrate before the loader does."""
    from crewhub_loops.plugins import loader  # noqa: PLC0415 - only when there is a database
    from crewhub_loops.plugins.check import read_kept  # noqa: PLC0415

    removed, kept = read_kept(conn)
    if not kept:
        return False
    try:
        found, _left_out = loader.judge(directory, removed, kept)
        applied = dict(conn.execute("SELECT plugin_id, version FROM plugin_schema").fetchall())
        return any(
            len(discover(folder / "migrations")) > applied.get(m.id, sys.maxsize)
            for folder, m in found
        )
    except PluginError:
        return False
    except ValueError:
        return True


def is_pending(conn: sqlite3.Connection, plugins: Path) -> bool:
    have = current_version(conn)
    return 0 < have and (have < len(discover()) or plugins_wait(conn, plugins))


def refuse_without_room(database: Path, folder: Path, *, extra: int = 0) -> int:
    """The size of the database in bytes, or a refusal."""
    wal = database.with_name(database.name + "-wal")
    data = database.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    need, free = 2 * data + MARGIN + extra, shutil.disk_usage(folder).free
    if free < need:
        raise BackupGateRefused(
            f"migrations: REFUSED: not enough room for a copy of the database: {need >> 20} MB"
            f" needed, {free >> 20} MB free in {folder}. Nothing was changed. Make room and start"
            f" again. {WAY_BACK}"
        )
    return data


def make(database: Path, folder: Path, what: str, damaged_ok: bool = False) -> None:
    """The checked copy `before-<n>-<what>-<UTC>.db`. The caller holds the write lock."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / checked_copy.TMP).unlink(missing_ok=True)  # half a copy would take the room it needs
    size = refuse_without_room(database, folder)
    shown = f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"
    log.info("migrations: copying the database first, %s; this can take minutes", shown)
    began, made = time.monotonic(), _open_set(folder)
    number = max((int(name[3]) for name in made.values()), default=0) + 1
    name = f"before-{number}-{what}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
    try:
        final = checked_copy.copy(
            database, folder / name, if_damaged=folder / f"damaged-{name}" if damaged_ok else None
        )
    except checked_copy.Damaged:
        raise BackupGateRefused(DAMAGED) from None
    except checked_copy.CopyFailed:
        raise BackupGateRefused(
            "migrations: REFUSED: the copy of the database is not good, the database itself is."
            " Nothing was changed. Start again; when it happens again, look at the disk."
        ) from None
    if final.name != name:
        log.warning("migrations: the database was damaged already. The risk: %s", RISK)
    seconds = time.monotonic() - began
    log.info("migrations: the database is copied and checked in %.0f s: %s", seconds, final)
    state = _state(final)
    # The new copy replaces only one that knows the same work, and never the first of those.
    _remove([p for p in made if state and _state(p) == state][1:])


State = tuple[int, list[tuple[str, int]], list[tuple[str, int]], str | None]


def _state(copy: Path) -> State | None:
    """The program's version, each plugin's, the counters, and which database it is
    (`checked_copy.born`). None: it cannot be read."""
    try:
        with closing(
            sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        ) as conn:
            return _state_of(conn)
    except sqlite3.Error:
        return None


def _state_of(conn: sqlite3.Connection) -> State:
    tables = {n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    plugins = "SELECT plugin_id, version FROM plugin_schema ORDER BY 1"
    counters = "SELECT name, seq FROM sqlite_sequence ORDER BY 1"
    born = "SELECT max(created_at) FROM principals WHERE id = 'system'"
    return (
        current_version(conn),
        conn.execute(plugins).fetchall() if "plugin_schema" in tables else [],
        conn.execute(counters).fetchall() if "sqlite_sequence" in tables else [],
        conn.execute(born).fetchone()[0] if "principals" in tables else None,
    )


def _named(folder: Path) -> dict[Path, re.Match[str]]:
    found = {p: NAME.fullmatch(p.name) for p in folder.glob("*before-*.db")}
    return {p: name for p, name in found.items() if name}


def _open_set(folder: Path) -> dict[Path, re.Match[str]]:
    """The copies of the update that has not ended, in the order in which they were made."""
    made = {p: name for p, name in _named(folder).items() if not name[1]}
    return dict(sorted(made.items(), key=lambda item: int(item[1][3])))


def _remove(copies: list[Path]) -> None:
    for old in copies:
        try:
            if "damaged-" not in old.name:  # those are for a person to remove
                old.unlink()
        except OSError as exc:  # the next time tries again
            log.warning("migrations: %s could not be removed (%s)", old, type(exc).__name__)


def close_set(folder: Path) -> None:
    """The server has started, plugins included: the update has ended. Nothing of its set goes, only
    what is older than the set before it. That counts for one database: beside one that was made
    anew, two copies of each other one stay: the first and the last of its newest set."""
    made = _open_set(folder)
    kept = {p: int(name[1]) for p, name in _named(folder).items() if name[1]}
    if not made:
        return
    ours = checked_copy.born([*made][-1])
    last = max(kept.values(), default=0)
    try:
        for copy in made:
            copy.rename(folder / f"kept-{last + 1}-{copy.name}")
    except OSError as exc:
        log.warning("migrations: the copies could not be renamed (%s)", type(exc).__name__)
    found = sorted(_named(folder).items(), key=lambda i: (int(i[1][1] or last + 1), int(i[1][3])))
    birth = {p: checked_copy.born(p) for p, _ in found}
    of_now = {p: n for p, n in kept.items() if ours and birth.get(p) == ours}
    of_others = [(p, b) for p, b in birth.items() if not ours or b != ours]
    # A damaged copy never takes the place of a good one, and only a person removes it
    of_now = {p: n for p, n in of_now.items() if "damaged-" not in p.name}
    others_of = [(p, b) for p, b in of_others if "damaged-" not in p.name]
    _remove([p for p, number in of_now.items() if number < max(of_now.values())])
    # The first of a set is the one from before an update that failed: it goes after the others
    sets = {p: int(name[1] or last + 1) for p, name in found}
    newest = {b: max(sets[p] for p, of in others_of if of == b) for _, b in others_of}
    firsts = [next(p for p, b in others_of if b == of and sets[p] == n) for of, n in newest.items()]
    ends = {[p for p, b in others_of if b == of][-1] for of in newest}
    order = sorted(others_of, key=lambda i: (i[0] in ends) * 2 + (i[0] in firsts))
    _remove(checked_copy.spare(order, ours, 0)[: len(made)])
    others = checked_copy.about_others([(p, b) for p, b in of_others if p.exists()], ours)
    if others:
        log.warning("migrations: %s", others)


def say_copies(settings: Settings) -> None:
    """No server came up: which copies there are, and which one a person puts back."""
    folder = settings.state_dir / "backup"
    lines = []
    for copy, name in _open_set(folder).items():
        state = _state(copy)
        version = f"database version {state[0]}" if state else "cannot be read"
        when = "{3}-{4}-{5} {6}:{7} UTC".format(*name.groups())
        lines.append(f"\n  {copy.name}: {when}, {version}")
    if not lines:
        return
    # The database of today is moved, never removed. Its -wal goes first: stopped between the two,
    # the database stands there without its last work, hence the last sentence. (The other way round
    # a start would make a new, empty one.) In ( ): a failure must not close the terminal.
    aside = f"set-aside-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    real, copies = settings.db_path, "backup"  # `CHL_DB_PATH` can be anywhere
    if real.parent != settings.state_dir:
        copies = shlex.quote(str(folder))
    ends = ("", ".new", "-journal", "-wal", "-shm")
    db, new, journal, wal, shm = (shlex.quote(real.name + end) for end in ends)
    how = f"`( cd {shlex.quote(str(real.parent))} && cp {copies}/COPY.db {new}"
    how += f" && mkdir -m 700 {aside} && for f in {journal} {shm} {wal} {db};"
    how += f' do if [ -e "$f" ]; then mv "$f" {aside}/ || exit 1; fi; done'
    how += f" && mv {new} {db} )`. It first moves the database of today to the folder"
    how += f" {aside} beside it; when that folder cannot be made, nothing is moved. If this stops"
    how += f" halfway, do not start crewhub: move the files in {aside} back first"
    if settings.state_dir == Path("/state"):  # a path inside the container says nothing to a person
        how = "docs/compose.md has the steps"
    log.error(
        "If the version you had refuses the database, stop crewhub and put a copy back: %s. Put"
        " back the OLDEST copy that was made AFTER you last used the version you go back to. What"
        " you did after that time is then gone. The copies:%s",
        how,
        "".join(lines),
    )


def is_due(settings: Settings) -> bool:
    """Whether something of an existing database waits for this step. Read-only. When only a plugin
    waits, a copy in the open set is enough if nobody has worked since: the plugins and the counters
    are as they are now. (An event moves a counter; a change without one, as in a plugin's own
    tables, does not.) The step before this start made it, or a start that failed. launchd gives a
    start 60 seconds: it is not made again."""
    from crewhub_loops.plugins import loader  # noqa: PLC0415

    if not settings.db_path.is_file():
        return False
    try:
        with closing(checked_copy.read_only(settings.db_path)) as conn:
            if not is_pending(conn, loader.plugins_dir(settings)):
                return False
            version, *rest = _state_of(conn)
            made = [_state(copy) for copy in _open_set(settings.state_dir / "backup")]
            return version < len(discover()) or not any(s and [*s[1:]] == rest for s in made)
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF in (
            sqlite3.SQLITE_NOTADB,
            sqlite3.SQLITE_CORRUPT,
        ):
            docker = settings.state_dir == Path("/state")  # as in `say_copies`
            raise BackupGateRefused(
                f"migrations: REFUSED: {settings.db_path} cannot be read as a database. Nothing was"
                " changed. Stop crewhub. First move crewhub.db, and crewhub.db-wal and"
                " crewhub.db-shm if they are there, together to another folder and keep them. Only"
                " then put a copy from the folder `backup`, or your own backup, in place as"
                " crewhub.db" + (": docs/compose.md has the steps." if docker else ".")
            ) from None
        if getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_READONLY_ROLLBACK:
            return True  # CL-962: a start was cut off; only who may write can take that back: `run`
        if disk_room.is_why(exc, folders := [settings.db_path.parent]):
            raise BackupGateRefused(disk_room.sentence(folders, unchanged=True)) from None
        busy = getattr(exc, "sqlite_errorcode", 0) & 0xFF in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        )
        raise BackupGateRefused(  # else a plugin could migrate without a copy
            f"migrations: REFUSED: could not look at the database ({exc}). Nothing was changed. "
            + (IN_USE if busy else NOT_READ)
        ) from None


def run(
    settings: Settings, lock: OwnerLock | None, *, damaged_ok: bool = False
) -> "journal_days.Found | None":
    """The step before a start, before anything listens: copy, and migrate the program. When only a
    plugin waits: just the copy. It wants the owner lock itself: until the loader has migrated the
    plugins nothing else keeps another server or start out. (Windows has no such lock.)
    When it migrates it answers what the write journal found right before that, for this start only;
    None: nothing was migrated, so the server can still look itself."""
    from crewhub_loops import backup_gate  # noqa: PLC0415 - it imports this module
    from crewhub_loops.domain.journal_days import look_back  # noqa: PLC0415

    if lock is None and sys.platform != "win32":
        raise ValueError("the owner lock is held through this step")
    if not is_due(settings):
        return None
    db = has_run.open_database(settings)
    try:
        with db.exclusive("the migration step before a start: no other thread") as conn:
            version = current_version(conn)
            if version < len(discover()):
                found = look_back(db.path, conn)
                backup_gate.migrate(conn, settings, damaged_ok=damaged_ok)
                return found
            conn.execute("BEGIN IMMEDIATE")
            try:
                folder = settings.state_dir / "backup"
                make(settings.db_path, folder, f"plugins-at-{version}", damaged_ok)
            finally:
                conn.execute("ROLLBACK")
            return None
    except (sqlite3.Error, OSError, ValueError) as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        outside = isinstance(exc, OSError) or code in OUTSIDE
        what = "Nothing was changed. Solve that and start again." if outside else WAY_BACK
        raise BackupGateRefused(
            f"migrations: FAILED, the server does not start ({type(exc).__name__}: {exc}). {what}"
        ) from exc
    finally:
        db.close()
