"""CL-962: whether crewhub ran here before, asked before anything opens the database. SQLite makes a
new, empty file where none is, so without this question a lost database begins as an empty one.

An earlier database is known by the note (`CHL_HAS_RUN_FILE`, outside the data folder, written as
soon as there is an account) or by what it left: a `-wal`, a copy, an uploaded file. Three answers:

* it may be made: nothing points to an earlier one. A first installation is always this one;
* it is there: then only that file is opened, never made (`Database(must_exist=True)`);
* `NotThere`: it is gone, or it cannot be told (`gone` is False: a folder that is away or cannot be
  read is not a lost database). Nothing is made, and nothing is written into the data folder."""

import json
import logging
import os
import socket
import sqlite3
import stat
import sys
from contextlib import closing, suppress
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from crewhub_loops.auth import permission_observer, write_boundary_record
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.intake_mark import NAME as INTAKE_MARK
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, parse_iso, utcnow
from crewhub_loops.uploads import store

log = logging.getLogger(__name__)

AGAIN = timedelta(hours=1)
REMOVED = "removed-on-purpose"  # `service_remove.REMOVED`, in the state folder
EXIT_NOT_THERE = 7  # not 6: the service must try again, a disk can come later
Inside = Literal["accounts", "no_accounts", "no_tables", "unknown"]


class NotThere(RuntimeError):  # noqa: N818 (what is the case, not a fault of the program)
    """The whole sentence, and the short one for every next time."""

    def __init__(self, whole: str, short: str, *, gone: bool) -> None:
        super().__init__(whole)
        self.short, self.gone = short, gone


@dataclass(frozen=True)
class Note:
    """`since`: None when crewhub never saw the account itself. `whole` and `last`: when the log
    said it, of this one time that the database is not there. `host`: in the log of which computer:
    a new container has a new log, and the note stays in its volume. `quiet`: only the log wrote it,
    crewhub never saw an account. That is no proof that crewhub ran here."""

    database: str
    since: str | None = None
    whole: str | None = None
    last: str | None = None
    gone: bool = False  # which of the two sentences
    host: str | None = None
    quiet: bool = False


def _missing(path: Path) -> bool:
    """Whether nothing is there. Raises when that cannot be told: also for a link to a place that
    is away, which `stat` calls missing."""
    try:
        path.stat()
        return False
    except NotADirectoryError:
        raise
    except FileNotFoundError:
        for place in (path, *path.parents):
            if place.is_symlink() and not place.exists():
                raise OSError(f"{place} is a link to a place that is not there") from None
        return True


def read_note(file: Path) -> Note | None:
    """None: there is none. One that cannot be understood is still a note. Raises `OSError` when it
    cannot be told whether there is one."""
    if file == Path() or _missing(file):
        return None
    raw = file.read_bytes()
    try:
        said = json.loads(raw)
        return Note(**{key: said[key] for key in Note.__dataclass_fields__ if key in said})
    except (ValueError, TypeError, KeyError, RecursionError):
        return Note("")


def write_note(file: Path, note: Note) -> bool:
    """Whole or not at all. False: it could not be written, and the old one stands."""
    half = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    outside()
    try:
        fd = os.open(half, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump({"v": 1} | {k: v for k, v in asdict(note).items() if v}, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(half, file)
        return True
    except OSError:
        with suppress(OSError):
            half.unlink(missing_ok=True)
        return False


def inside(database: Path) -> Inside:
    """What the file holds, read only. `unknown`: locked, damaged, no database."""
    outside()
    try:
        with closing(
            sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        ) as conn:
            tables = {n for (n,) in conn.execute("SELECT name FROM sqlite_master")}
            if not tables:
                return "no_tables"
            if "users" not in tables:
                return "no_accounts"
            found = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            return "accounts" if found else "no_accounts"
    except sqlite3.Error:
        return "unknown"


def _is_work(entry: os.DirEntry[str]) -> bool:
    info = entry.stat(follow_symlinks=False)
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def beside(database: Path) -> list[Path]:
    """The other files of a database, by its name: `-wal`, `.new`, `.restoring`. Not `-shm`: it
    holds nothing."""
    shm = f"{database.name}-shm"
    names = (f"{database.name}-", f"{database.name}.")
    return sorted(
        Path(e.path)
        for e in os.scandir(database.parent)
        if e.name.startswith(names) and e.name != shm and _is_work(e)
    )


def signs(settings: Settings, begun: set[str] | frozenset[str] = frozenset()) -> list[Path]:
    """What an earlier database left. Raises `OSError` when a place cannot be read; a place that is
    not there holds nothing. `begun`: what a first start that was cut off leaves itself."""
    found: list[Path] = []
    folder, name = settings.db_path.parent, settings.db_path.name
    if not _missing(folder):
        found += [p for p in beside(settings.db_path) if p.name.removeprefix(name) not in begun]
        real = settings.db_path.resolve()  # a link: SQLite puts its files beside the file itself
        if real != settings.db_path.absolute() and not _missing(real.parent):
            found += [p for p in beside(real) if p.name.removeprefix(real.name) not in begun]
        # a server makes these when its database is whole, so a first start never has them before
        made = (permission_observer.FILE_NAME, write_boundary_record.FILE_NAME, INTAKE_MARK)
        found += [folder / other for other in made if not _missing(folder / other)]
        places = [e.path for e in os.scandir(folder) if e.is_dir(follow_symlinks=False)]
        if real.parent != folder.resolve() and not _missing(real.parent):
            places += [str(p) for p in real.parent.glob("*half-journal-*") if p.is_dir()]
        for place in places:  # `backup`, `set-aside-…`, `crewhub-rescued-…`
            found += _copies(place)[:1]
    return found + _uploaded(settings)


def _copies(place: str) -> list[Path]:
    """Copies of a database in a folder, and in the two that `half_journal` makes in its own."""
    found: list[Path] = []
    for entry in os.scandir(place):
        if entry.name in ("aside", "trial") and entry.is_dir(follow_symlinks=False):
            found += [
                Path(e.path) for e in os.scandir(entry.path) if ".db" in e.name and _is_work(e)
            ]
        elif ".db" in entry.name and _is_work(entry):
            found.append(Path(entry.path))
    return found


def _uploaded(settings: Settings) -> list[Path]:
    found: list[Path] = []
    root = settings.uploads_dir
    if not _missing(root):
        for place in (root, store.intake_root(root)):
            found += [path for _, path in store.iter_stored(place)][:1]
            found += [path for _, _, path in store.iter_aside(place)][:1]
    return found


def _on_purpose(settings: Settings) -> bool:
    """Whether a person removed the database here and typed the install id for it: an empty plain
    file says so. Anything else of that name says nothing."""
    try:
        info = (settings.db_path.parent / REMOVED).lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == 0


def _not_excused(settings: Settings, found: list[Path], begun: set[str]) -> list[Path]:
    """A database removed on purpose leaves the uploaded files, so those are no sign then. All the
    rest still is, and so is every file of the database itself, also an empty one or a `-shm`. Of a
    first start that was cut off, a `-journal` goes on only when it holds nothing of a database."""
    from crewhub_loops import half_journal  # noqa: PLC0415 - it imports the door too

    with suppress(FileNotFoundError):
        half = half_journal.journal_of(settings.db_path).stat().st_size > 0
        if half and not half_journal.of_a_first_start(settings.db_path):
            begun = begun - {"-journal"}
    uploaded = set(_uploaded(settings))
    left = [p for p in found if p not in uploaded]
    for path in {settings.db_path, settings.db_path.resolve()}:
        for end in {"-wal", "-shm", "-journal"} - begun:
            file = path.with_name(path.name + end)
            if file not in left and os.path.lexists(file):
                left.append(file)
    return left


def _rescued(folder: Path) -> list[Path]:
    """What crewhub saved while it still ran (CL-964): beside the database, or in the home folder
    when that disk was full or gone. The one in the home folder is told and is no sign: it can be
    of another installation, and a first one may never be stopped by it."""
    found: list[Path] = []
    with suppress(OSError, RuntimeError):
        for place in (folder, Path.home()):
            found += sorted(place.glob("crewhub-rescued-*/*.db"))
    return found


def _ways(settings: Settings) -> tuple[str, str]:
    if settings.service_profile:
        return "crewhub service restore", "crewhub service begin-anew"
    guide = "in docs/install-source.md, or with Docker in docs/compose.md"
    return f'"Putting a backup back" {guide}', f'"Beginning anew" {guide}'


def _gone(settings: Settings, note: Note | None, found: list[Path], *, empty: bool) -> NotThere:
    path = settings.db_path.absolute()
    restore, anew = _ways(settings)
    what = (
        f"the database that is there holds no account: {path}"
        if empty
        else f"its database is not there: {path}"
    )
    whole = [
        f"crewhub ran here before, but {what}. It does not start, so that nothing new is written"
        " into an empty one. Is a disk not connected, or was the file moved? Put it back, and"
        " start again."
    ]
    rescued = sorted(_rescued(path.parent), key=lambda copy: copy.name.startswith("damaged"))
    for copy in rescued:  # before the backup: it is usually the newest
        damaged = copy.name.startswith("damaged")
        whole.append(
            f"{'A damaged copy' if damaged else 'A copy'} that crewhub saved itself is in"
            f" {copy.parent}."
        )
    whole.append(
        "Is it lost? Look first at what crewhub saved itself: it is usually the newest. Or put"
        if rescued
        else "Is it lost? Put"
    )
    whole[-1] += f" a backup back: {restore}. Only to begin with nothing: {anew}."
    if note and note.database and note.database != str(path):
        whole.append(f"The last time it was in {note.database}.")
    for sign in found:
        if sign.name in (f"{path.name}-journal", f"{path.name}-wal"):
            whole.append(f"Do not remove {sign.name}: it can hold your last changes.")
    short = f"Still no database at {path}; crewhub waits for it."
    return NotThere(" ".join(whole), short, gone=True)


def _untold(settings: Settings, why: OSError) -> NotThere:
    path = settings.db_path.absolute()
    where = f" ({why.strerror}: {why.filename})" if why.filename else f" ({why})"
    return NotThere(
        f"crewhub cannot see whether its database is there: {path}{where}. It does not start, so"
        " that nothing new is written into an empty one. This does not mean that the database is"
        " gone. Is the disk connected, and may this user read that place? Solve that, and start"
        " again.",
        f"Still cannot see whether the database is at {path}; crewhub waits for it.",
        gone=False,
    )


def look(settings: Settings) -> bool:
    """True: the database is there, open only that one. False: a new one may be made. `NotThere`:
    neither. It writes nothing."""
    path = settings.db_path
    if str(path) == ":memory:":
        return False
    untold: OSError | None = None
    try:
        note = read_note(settings.has_run_file)
    except OSError as exc:  # with a database there crewhub starts all the same
        note, untold = None, exc
    if note is not None and note.quiet:
        note = None
    try:
        missing = _missing(path)
        # A first start makes the file, writes its first page with a `-journal`, and then fills it
        # in ONE transaction, in the `-wal`. Cut off before the end it holds no table, and SQLite
        # has just looked through that `-wal` and found nothing that was ever saved.
        begun = set() if missing else {"-journal"}
        if not missing and path.stat().st_size > 0:
            held = inside(path)
            if held in ("accounts", "unknown"):  # what cannot be read is the start's own to name
                return True
            if held == "no_accounts":  # a first installation stands here until its first account
                if note is not None:
                    raise _gone(settings, note, signs(settings), empty=True)
                return True
            begun = {"-journal", "-wal", "-shm"}
        found = signs(settings, begun)
        if note is None and found and _on_purpose(settings):
            found = _not_excused(settings, found, begun)
        if note is None and not found:
            if untold is not None:
                raise untold
            return False
        if _missing(path.parent):
            raise FileNotFoundError(2, "the folder is not there", str(path.parent))
        raise _gone(settings, note, found, empty=False)
    except OSError as exc:
        raise _untold(settings, exc) from exc


def open_database(settings: Settings, *, anew: bool = False) -> Database:
    """The one way to open the database of the installation. `anew`: a person asked for a new one
    and typed the words (`begin_anew`)."""
    there = not anew and look(settings)
    if there:
        from crewhub_loops import half_journal  # noqa: PLC0415 - it imports the door too

        why = half_journal.why_not(settings)
        if why is not None:
            raise NotThere(why, why, gone=False)
    must = {"must_exist": True} if there else {}
    try:
        return Database(settings.db_path, busy_timeout_ms=settings.busy_timeout_ms, **must)
    except sqlite3.OperationalError:
        if there:
            look(settings)  # it went away in between: say that
        raise


def remember(settings: Settings, db: Database) -> None:
    """Leave the note once there is an account, and let it forget what the log said. It stops
    nothing: without a note crewhub works as before."""
    file, path = settings.has_run_file, str(settings.db_path.absolute())
    if db.path == ":memory:" or db.query_one("SELECT 1 FROM users LIMIT 1") is None:
        return
    mark = settings.db_path.with_name(REMOVED)
    if os.path.lexists(mark):  # from now on an uploaded file is of this database
        outside()
        try:
            mark.unlink()
        except OSError:
            log.warning("crewhub cannot remove %s; remove it by hand", mark)
    if file == Path():
        return
    try:
        old = read_note(file)
    except OSError:
        old = None
    since = (old.since if old else None) or now_iso()
    new = Note(path, since)
    if new != old and not write_note(file, new):
        log.warning(
            "crewhub cannot write down that it ran here (%s). It works, but when the database is"
            " ever gone, it may not notice",
            file,
        )


def tell(settings: Settings, what: NotThere, *, typed: bool) -> None:
    """The log line of a start that was refused. Every try is a new process, so when it was said
    stands in the note: whole the first time, then a short line at most once an hour. Who types
    the command always reads it whole."""
    if typed or settings.has_run_file == Path():
        log.error("%s", what)
        return
    try:
        note = read_note(settings.has_run_file)
    except OSError:
        log.error("%s", what.short)
        return
    if note is None:
        if not what.gone:  # nobody knows yet whether crewhub ever ran here: no note
            log.error("%s", what)
            return
        note = Note(str(settings.db_path.absolute()), quiet=True)
    host = socket.gethostname()
    first = note.whole is None or note.gone != what.gone or note.host != host
    if not first and not _an_hour_ago(note.last):
        return
    now = now_iso()
    whole = now if first else note.whole
    kept = replace(note, last=now, whole=whole, gone=what.gone, host=host)
    if write_note(settings.has_run_file, kept) and first:
        log.error("%s", what)
    else:
        log.error("%s", what.short)


def _an_hour_ago(last: str | None) -> bool:
    try:
        said: datetime | None = parse_iso(last) if last else None
    except (ValueError, TypeError):
        said = None
    return said is None or not timedelta(0) <= utcnow() - said < AGAIN


def main(argv: list[str]) -> int:
    """`python -m crewhub_loops.has_run`: the question alone, for who starts the server (it must
    not make the data folder before this) and, with `--say`, for a command that a person typed."""
    settings = Settings()
    try:
        look(settings)
    except NotThere as exc:
        if "--say" in argv:
            print(exc)
        else:
            tell(settings, exc, typed=False)
        return EXIT_NOT_THERE
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main(sys.argv[1:]))
