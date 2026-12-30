"""CL-297 S9b: the `copy-data` mode. The copy of the app's data BEFORE an update, in the Linux backup format (the one `clients/service_backup.py` writes and
verifies): one tar `crewhub-backup-<version>-<UTC>.tar` holding exactly `crewhub.db`, `uploads.tar` and `BACKUP.json` (schema 1: version, commit, install_id,
user_version, created_at, sha256 and size of each part). Standard library only.

What it does, in this order, and what it never does:
  1. no database yet -> nothing to copy (a first start), exit 0, nothing written;
  2. the checks BEFORE anything is written: the uploads folder (missing = empty; a link or a plain file there refuses; an unreadable folder or file refuses:
     a copy that silently lacks files is worse than none) and the disk check (twice the data, counted as the LOGICAL database, WAL included, plus the tar
     headers, plus 200 MiB, free where the copies live);
  3. the database as a FILE when nobody has it open, else by SQLite's ONLINE backup (below), integrity-checked, journal mode DELETE; the uploads as a tar of plain
     files and folders only;
  4. the tar is made in a work folder and LINKED to its final name (never an overwrite), then READ BACK and verified as a stranger would read it. Everything
     after the link is inside the block that removes the copy again on any failure;
  5. keep the newest KEEP (5) VERIFIED copies OF THIS INSTALL, and the newest copy of each schema version (BACKUP.json user_version) outside that count (CL-434): only a verified copy whose
     BACKUP.json install_id is this install's is counted or removed;
     a copy that misses uploaded files its own database knows (all, or GONE_AT_ONCE) is counted apart, so it never takes the place of a whole one; and of each kind the newest copy
     that misses the fewest of them always stays, on top of the count, and where any are missing also the newest with the most;
     all that for the database of now: of each other one (a database that was made anew) the newest 2 stay, and the caller says so;
     never the one just made, never a damaged file, a copy of another install, or a file that is not a copy.
Nothing outside `<data>/backup/` (0700: the copies, the work folder `.work`, `install-id`) is made, changed or removed, and the database and the uploads are only READ.
The database is read in one of two ways, chosen by what is on the disk. With NO `crewhub.db-wal` and NO `crewhub.db-shm` beside it nobody has it open and no committed frame
lives outside the main file (S9c stops the jobs and the sidecar first, and nothing starts them while it copies): the file is COPIED AS A FILE by descriptor and SQLite only ever
opens the COPY, in the work folder (a read-only SQLite connection on a WAL database would CREATE an empty `-wal` and a `-shm` next to the source and leave them there). The copy
is bracketed (the source's size, mtime and inode before and after, the side files still absent); if anything moved it falls back to the second way. With a side file THERE (the API
is running, or a crash left it) the source is opened `mode=ro` and SQLite's ONLINE backup reads it: the only correct read of a live WAL database (a plain file copy would miss the
frames in the `-wal`), and with BOTH files there it creates nothing new, because SQLite only uses the coordination files that already exist. With exactly ONE of them there (a crash) it creates the other: a `-wal` alone gets the missing 32 KiB `-shm`, a `-shm` alone gets an empty `-wal` (measured with the same SQLite). Those two names, and only when exactly one of them was there, are all this mode can make outside `<data>/backup/`; on the closed way nothing.
The folder and the work folder are made and
opened RELATIVE to the data folder's descriptor with O_NOFOLLOW and judged on their descriptors (a link, a file or somebody else's folder there refuses the
copy and nothing is touched); every file in them is made and read through a descriptor (`dir_fd`). SQLite wants a path: the process changes its working
folder to the verified work folder (`fchdir`) for the length of the work and gives SQLite and tarfile the PLAIN NAME of a file this program just made
exclusively there, so no link can be on the way. The database being copied is read through the path the data-folder rule claimed; a race by processes of
the same user that swap folders while the app runs is outside the threat model (rule 8).
`install-id` = 32 random hex characters made once (a temporary name, then a no-replace link), 0600, never rewritten; a link, another type, a wrong shape or
an unreadable file is a Failure, never a silent new value. It is not a secret. It tells this install's copies from a copy of another install that was put in
the folder. Never the secrets, the env or the config: the key digests are in the database, the key files are not.

Failure is one sentence on stderr and exit 4; nothing is kept that did not verify. A failure to REMOVE an older copy after a verified copy exists is a
warning (a second sentence, exit 0): the new copy is there.
"""

import contextlib
import errno
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

KEEP = 5
OTHERS_KEEP = 2  # of each other database
GONE_AT_ONCE = 10  # so many uploaded files missing at once, or all of them: the number of clients/service_backup.py
BACKUP_SCHEMA = 1
DB, UPLOADS, META, OUT = "crewhub.db", "uploads.tar", "BACKUP.json", "out.tar"
MEMBERS = frozenset({DB, UPLOADS, META})
WORK_NAMES = frozenset({DB, UPLOADS, OUT, DB + "-journal", DB + "-wal", DB + "-shm"})
NAME_RE = re.compile(
    r"^crewhub-backup-([A-Za-z0-9][A-Za-z0-9._+-]{0,63})-(\d{8}T\d{6}Z)(?:-(\d{1,3}))?\.tar$"
)
ID_RE = re.compile(r"^[0-9a-f]{32}$")
FILES_GONE_FILE = "files-gone"  # which missing files a person went on without, and of which database
MAX_GONE = 16 << 20
INSTALL_ID_FILE = "install-id"
MAX_PART = 64 << 30
MAX_META = 64 * 1024
MAX_ENTRIES = 1_000_000
MARGIN = 200 << 20  # bytes of room beyond twice the data
BLOCK = 512
OPEN_RO = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
OPEN_DIR = OPEN_RO | os.O_DIRECTORY
OPEN_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
SKIP_TOP = (".replaced-", ".restoring-")  # the API's own work folders in uploads


class Failure(Exception):
    """One sentence for the person; exit 4."""


class NoRoom(Failure):
    """Not enough free space for the copy (CL-248 step 2): the same sentence and the same refusal, and the bytes the copy needs, so the shell can name the space in
    a fixed word (the number only; never a path). Exit 8."""

    def __init__(self, message: str, need: int) -> None:
        super().__init__(message)
        self.need = need


class NoDatabase(Failure):
    """There is data of an earlier database, and no database. Exit 10."""


class FilesGone(Failure):
    """All uploaded files that the database knows are missing, or many more than before: only a person can say that they are gone. The numbers are all the shell reads. Exit 9."""

    def __init__(self, missing: int, known: int) -> None:
        super().__init__(f"{missing} of the {known} uploaded files that the database knows are not there: no copy was made")
        self.missing, self.known = missing, known


# -- folders, by descriptor ---------------------------------------------------------------------------------------------------------------------------


def open_own_folder(name: str, dir_fd: int, what: str, *, make: bool) -> int:
    """`name` inside `dir_fd`, opened without following a link and judged on its descriptor (ours, a folder, exactly 0700). Made 0700 when missing and
    `make`. A link, a file, somebody else's folder or another mode refuses and nothing in it is touched."""
    if make:
        try:
            os.mkdir(name, 0o700, dir_fd=dir_fd)
        except FileExistsError:
            pass
        except OSError as exc:
            raise Failure(
                f"{what} cannot be made ({type(exc).__name__}): no copy was kept"
            ) from None
    try:
        fd = os.open(name, OPEN_DIR, dir_fd=dir_fd)
    except OSError:
        raise Failure(
            f"{what} is not a folder of yours (a link or a file is there): nothing was touched, no copy was kept"
        ) from None
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        os.close(fd)
        raise Failure(
            f"{what} is not a folder of yours with mode 0700: nothing was touched, no copy was kept"
        )
    return fd


FULL_ERRNOS = (errno.ENOSPC, errno.EDQUOT)


def is_disk_full(exc: BaseException | None) -> bool:
    """The disk (or the quota) ran out while writing: an OSError with ENOSPC/EDQUOT, or SQLite's SQLITE_FULL (13, "database or disk is full")."""
    if isinstance(exc, OSError):
        return exc.errno in FULL_ERRNOS
    if isinstance(exc, sqlite3.Error):
        return getattr(exc, "sqlite_errorcode", None) == 13 or "disk is full" in str(exc).lower()
    return False


def require_fresh(data: Path) -> None:
    """"No database" is "nothing to copy" ONLY on a truly fresh data folder: no `crewhub.db*` name in `state/` (a renamed database, an orphan `-wal`) and nothing in
    `uploads/`. Anything else is data that has lost its database: a Failure, never a success that made no copy. Folders are opened without following a link."""
    try:
        data_fd = os.open(data, OPEN_DIR)
    except OSError as exc:
        raise Failure(f"the data folder cannot be opened ({type(exc).__name__}): no copy was kept") from None
    try:
        for sub in ("state", "uploads"):
            try:
                fd = os.open(sub, OPEN_DIR, dir_fd=data_fd)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise Failure(f"{sub}/ cannot be read ({type(exc).__name__}): no copy was kept") from None
            try:
                held = [n for n in fresh_listing(fd) if n.startswith(DB) or sub == "uploads"]
            finally:
                os.close(fd)
            if held:
                raise NoDatabase(f"the data folder holds data ({sub}/) but no database file: no copy was kept, nothing was touched")
    finally:
        os.close(data_fd)


SQLITE_MAGIC = b"SQLite format 3\x00"
SIDE_FILES = (DB + "-wal", DB + "-shm", DB + "-journal")


def stored_schema(data: Path) -> tuple[int, bool] | None:
    """CL-248 step 2: the schema (`user_version`) the data was last written at, and whether a side file (`-wal`, `-shm`, a hot `-journal`) is beside the database, for the
    decision "is a migration pending". Read WITHOUT opening SQLite (a read-only open of a closed WAL database creates `-wal`/`-shm`, which would also switch the copy off its
    closed-file road): the folder walk is the copy's own (`state/` through `open_own_folder`, no link, ours, 0700; `crewhub.db` opened O_NOFOLLOW relative to it and judged on
    the descriptor: a regular file of ours), then the 100-byte header through that descriptor: the `SQLite format 3` magic, `user_version` the big-endian int at offset 60.
    None: there is no database yet. A link, a foreign file, a short read or a bad magic is a Failure (never "no database", never a guess). A side file means the header can be
    stale: the caller must then copy."""
    try:
        data_fd = os.open(data, OPEN_DIR)
    except OSError as exc:
        raise Failure(f"the data folder cannot be opened ({type(exc).__name__}): no copy was kept") from None
    state_fd = db_fd = -1
    try:
        try:
            os.stat("state", dir_fd=data_fd, follow_symlinks=False)
        except FileNotFoundError:
            require_fresh(data)
            return None
        except OSError as exc:
            raise Failure(f"the state folder cannot be read ({type(exc).__name__}): no copy was kept") from None
        state_fd = open_own_folder("state", data_fd, "the state folder", make=False)
        try:
            os.stat(DB, dir_fd=state_fd, follow_symlinks=False)
        except FileNotFoundError:
            require_fresh(data)
            return None
        except OSError as exc:
            raise Failure(f"the database cannot be read ({type(exc).__name__}): no copy was kept") from None
        try:
            db_fd = os.open(DB, OPEN_RO, dir_fd=state_fd)
        except OSError:
            raise Failure("the database is not a plain file of yours (a link is there): nothing was touched, no copy was kept") from None
        info = os.fstat(db_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise Failure("the database is not a plain file of yours: nothing was touched, no copy was kept")
        header = os.pread(db_fd, 100, 0)
        if len(header) < 100 or header[:16] != SQLITE_MAGIC:
            raise Failure("the database cannot be read (it is not a SQLite file): no copy was kept")
        side = any(name in SIDE_FILES for name in fresh_listing(state_fd))
        return int.from_bytes(header[60:64], "big"), side
    except OSError as exc:
        raise Failure(f"the database cannot be read ({type(exc).__name__}): no copy was kept") from None
    finally:
        for fd in (db_fd, state_fd, data_fd):
            if fd >= 0:
                os.close(fd)


def fresh_listing(fd: int) -> list[str]:
    """The names in a folder, through a FRESH open of '.': a re-read of the same descriptor lists nothing on btrfs."""
    again = os.open(".", OPEN_DIR, dir_fd=fd)
    try:
        return os.listdir(again)
    finally:
        os.close(again)


def clear_work(work_fd: int) -> None:
    """Remove what a run leaves in the work folder: only the names this program makes, only regular files, each by descriptor. Anything else in it is not
    ours: it stops the copy and is left alone."""
    for name in fresh_listing(work_fd):
        if name not in WORK_NAMES:
            raise Failure(
                "the work folder holds something that is not ours: remove it and start again"
            )
        info = os.stat(name, dir_fd=work_fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise Failure(
                "the work folder holds something that is not a plain file: remove it and start again"
            )
        os.unlink(name, dir_fd=work_fd)


@contextlib.contextmanager
def in_folder(fd: int) -> Iterator[None]:
    """The process works INSIDE the verified folder for the length of the block, so a plain file name is all SQLite and tarfile are given."""
    back = os.open(".", OPEN_DIR)
    try:
        os.fchdir(fd)
        yield
    finally:
        os.fchdir(back)
        os.close(back)


# -- reading a copy (the same checks a stranger makes); call inside in_folder(work_fd) -------------------------------------------------------------------


def sha256_of(name: str) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with os.fdopen(os.open(name, OPEN_RO), "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def check_database(name: str) -> int:
    """The database opened read-only: integrity ok; returns its schema (`user_version`)."""
    try:
        conn = sqlite3.connect(f"file:{name}?mode=ro", uri=True, timeout=10)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Failure("the copy of the database did not pass its integrity check")
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise Failure(f"the copy of the database cannot be read ({type(exc).__name__})") from None


def born(name: str) -> str | None:
    """When the database was made: its first migration wrote that, and it says WHICH database it is, also after a copy is put back. None: it cannot be read."""
    try:
        conn = sqlite3.connect(f"file:{name}?mode=ro", uri=True, timeout=10)
        try:
            row = conn.execute("SELECT created_at FROM principals WHERE id = 'system'").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def known_files(name: str) -> set[str]:
    """The uploaded files that the database `name` knows, by their name in the uploads folder (as `known_files` in clients/service_backup.py)."""
    conn = sqlite3.connect(f"file:{name}?mode=ro", uri=True, timeout=10)
    try:
        tables = {n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        files: set[str] = set()
        if "attachments" in tables:
            rows = conn.execute("SELECT storage_key FROM attachments WHERE deleted_at IS NULL")
            files |= {key for (key,) in rows}
        if "p_intake_files" in tables:
            rows = conn.execute("SELECT storage_key FROM p_intake_files")
            files |= {f"intake/{key}" for (key,) in rows}
        return files
    finally:
        conn.close()


def many_missing(missing: int, known: int) -> bool:
    """A few that are gone are counted, no more: that is not a folder that is empty or away."""
    return missing > 0 and (missing == known or missing >= GONE_AT_ONCE)


def missing_files(database: str, uploads_tar: str) -> tuple[set[str], int]:
    """(the uploaded files that this database knows and that are not in the tar, how many it knows; -1: that cannot be read). A file that crewhub set aside (`.aside/<day>/`) is there: it puts that back itself."""
    try:
        known = known_files(database)
    except sqlite3.Error:  # an older shape that does not say it: nothing is known, nobody is stopped
        return set(), -1
    if not known:
        return set(), 0
    with tarfile.open(uploads_tar, "r:") as tar:
        have = {re.sub(r"^(intake/)?\.aside/[^/]+/", r"\1", m.name) for m in tar if m.isreg()}
    return known - have, len(known)


def files_in_copy() -> tuple[tuple[int, int] | None, bool]:
    """Of the copy unpacked in the current folder: (how many uploaded files that its own database knows are not in it, how many are), None when that cannot be read; and whether many are not."""
    missing, known = missing_files(DB, UPLOADS)
    return ((len(missing), known - len(missing)) if known >= 0 else None), many_missing(len(missing), known)


def check_uploads_tar(name: str) -> int:
    """A tar of the uploads: plain files and folders only, no absolute name, no `..`, bounded. Returns the number of entries."""
    count = 0
    try:
        with tarfile.open(name, "r:") as tar:
            for member in tar:
                count += 1
                parts = Path(member.name).parts
                if (
                    count > MAX_ENTRIES
                    or member.name.startswith("/")
                    or ".." in parts
                    or not (member.isreg() or member.isdir())
                ):
                    raise Failure(
                        "the uploads copy holds something that is not a plain file or folder"
                    )
    except tarfile.TarError as exc:
        raise Failure(f"the uploads copy is not a readable tar ({type(exc).__name__})") from None
    return count


def read_copy(handle: Any) -> dict[str, Any]:
    """Verify the copy open as `handle` (closed by the caller) and unpack its two parts into the current folder (the verified work folder)."""
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        raise Failure("the copy is not a plain file")
    try:
        with tarfile.open(fileobj=handle, mode="r:") as tar:
            members = tar.getmembers()
            if (
                {m.name for m in members} != MEMBERS
                or len(members) != 3
                or not all(m.isreg() for m in members)
            ):
                raise Failure(
                    "the file is not a crewhub copy (exactly crewhub.db, uploads.tar and BACKUP.json)"
                )
            raw = tar.extractfile(META)
            data = raw.read(MAX_META + 1) if raw else b""
            if len(data) > MAX_META:
                raise Failure("BACKUP.json is too long")
            meta = json.loads(data)
            parts = meta["parts"]
            for name in (DB, UPLOADS):
                member = tar.getmember(name)
                if member.size != parts[name]["size"] or member.size > MAX_PART:
                    raise Failure(f"{name} is not the size BACKUP.json says")
                source = tar.extractfile(name)
                assert source is not None
                digest = hashlib.sha256()
                with os.fdopen(os.open(name, OPEN_NEW, 0o600), "wb") as out:
                    for block in iter(lambda s=source: s.read(1 << 20), b""):
                        digest.update(block)
                        out.write(block)
                if digest.hexdigest() != parts[name]["sha256"]:
                    raise Failure(f"{name} does not match its checksum: the copy is damaged")
    except (tarfile.TarError, ValueError, KeyError, TypeError, AssertionError):
        raise Failure("the file is not a readable crewhub copy") from None
    if meta.get("schema") != BACKUP_SCHEMA:
        raise Failure("the copy has a format this program does not know")
    version = check_database(DB)
    if version != meta.get("user_version"):
        raise Failure("the database in the copy is not the schema BACKUP.json says")
    check_uploads_tar(UPLOADS)
    files, lacks = files_in_copy()
    return {"meta": meta, "schema": version, "born": born(DB), "lacks": lacks, "files": files}


def verify_named(folder_fd: int, name: str, work_fd: int) -> dict[str, Any]:
    """The copy `name` in the backup folder, verified in a CLEAN work folder."""
    try:
        fd = os.open(name, OPEN_RO | os.O_NONBLOCK, dir_fd=folder_fd)
    except OSError as exc:
        raise Failure(f"{name} cannot be opened ({type(exc).__name__})") from None
    with os.fdopen(
        fd, "rb"
    ) as handle:  # closed whatever happens below, also when entering the work folder fails
        clear_work(work_fd)
        with in_folder(work_fd):
            return read_copy(handle)


def verify_file(path: Path) -> dict[str, Any]:
    """A copy anywhere, verified in a throwaway folder (for the tests and the proof; never for the folder of copies)."""
    with tempfile.TemporaryDirectory(prefix="copy-data-verify.") as tmp:
        os.chmod(tmp, 0o700)
        work_fd = os.open(tmp, OPEN_DIR)
        try:
            with (
                os.fdopen(os.open(path, OPEN_RO | os.O_NONBLOCK), "rb") as handle,
                in_folder(work_fd),
            ):
                return read_copy(handle)
        except OSError as exc:
            raise Failure(f"{path.name} cannot be opened ({type(exc).__name__})") from None
        finally:
            os.close(work_fd)


# -- the install id -----------------------------------------------------------------------------------------------------------------------------------


def install_id(folder_fd: int) -> str:
    """The id of THIS install: 32 random hex characters in `<data>/backup/install-id`, not a secret, made once and never rewritten. A temporary name is
    written first and linked to the final name without replacing, so a killed run never leaves a half file under the real name."""
    try:
        return _read_id(folder_fd)
    except FileNotFoundError:
        pass
    value = secrets.token_hex(16)
    temp = f".install-id.{secrets.token_hex(6)}"
    try:
        fd = os.open(temp, OPEN_NEW, 0o600, dir_fd=folder_fd)
        with os.fdopen(fd, "w") as handle:
            handle.write(value + "\n")
        try:
            os.link(temp, INSTALL_ID_FILE, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
        except FileExistsError:
            pass  # another run made it first: its value is the id
    except OSError as exc:
        raise Failure(
            f"the install id cannot be made ({type(exc).__name__}): no copy was kept"
        ) from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=folder_fd)
    try:
        return _read_id(folder_fd)
    except FileNotFoundError:
        raise Failure("the install id was not made: no copy was kept") from None


def gone_before(folder_fd: int, birth: str | None) -> set[str]:
    """The missing files that a person went on without, for this database; empty when nobody said so, or it cannot be read (then it is asked again)."""
    try:
        with os.fdopen(os.open(FILES_GONE_FILE, OPEN_RO | os.O_NONBLOCK, dir_fd=folder_fd)) as handle:
            said = json.loads(handle.read(MAX_GONE))
        return {str(name) for name in said["files"]} if birth and said["of"] == birth else set()
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def remember_gone(folder_fd: int, birth: str | None, files: set[str]) -> None:
    """Under a temporary name first, so a killed run leaves no half answer. It cannot be written: a person is asked again, no more."""
    temp = f".{FILES_GONE_FILE}.{secrets.token_hex(6)}"
    try:
        with os.fdopen(os.open(temp, OPEN_NEW, 0o600, dir_fd=folder_fd), "w") as handle:
            handle.write(json.dumps({"of": birth, "files": sorted(files)}))
        os.rename(temp, FILES_GONE_FILE, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=folder_fd)


def see_who_came_back(data: Path) -> None:
    """At a start that copies nothing: a file that a person went on without and that is there again is no longer in that yes, so when it goes once more a person is asked again."""
    try:
        folder_fd = os.open(data / "backup", OPEN_DIR)
    except OSError:
        return
    try:
        with os.fdopen(os.open(FILES_GONE_FILE, OPEN_RO | os.O_NONBLOCK, dir_fd=folder_fd)) as handle:
            said = json.loads(handle.read(MAX_GONE))
        files = {str(name) for name in said["files"]}
        still = {name for name in files if not os.path.lexists(data / "uploads" / name)}
        if still != files:
            remember_gone(folder_fd, said["of"], still)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    finally:
        os.close(folder_fd)


def ask_first(missing: set[str], known: int, before: set[str], without: int) -> bool:
    """Whether a person must say first that the files are gone. `before`: what they went on without earlier; `without`: the number they chose to go on without now. A yes holds for that,
    not for more."""
    if missing <= before or len(missing) <= without:
        return False
    return bool(before) or without > 0 or many_missing(len(missing), known)


TEMP_ID_RE = re.compile(r"^\.install-id\.[0-9a-f]{12}$")


def _drop_orphan(folder_fd: int, info: os.stat_result) -> bool:
    """Remove the one other name of install-id when it is `.install-id.<12 hex>` in this folder and the same file (device and inode)."""
    for name in fresh_listing(folder_fd):
        if not TEMP_ID_RE.match(name):
            continue
        try:
            other = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
            if (other.st_dev, other.st_ino) == (info.st_dev, info.st_ino):
                os.unlink(name, dir_fd=folder_fd)
                return True
        except OSError:
            continue
    return False


def _read_id(folder_fd: int) -> str:
    try:
        fd = os.open(INSTALL_ID_FILE, OPEN_RO | os.O_NONBLOCK, dir_fd=folder_fd)
    except FileNotFoundError:
        raise
    except OSError:
        raise Failure(
            "install-id is a link or cannot be opened: nothing was changed, no copy was kept"
        ) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 64:
            raise Failure(
                "install-id is not a plain file of yours: nothing was changed, no copy was kept"
            )
        if info.st_nlink != 1:
            # A run killed (or racing) between the link and the removal of its temporary name leaves ONE other name for the same file. Only that name is
            # removed: our own temporary shape, in this folder, the same device and inode (never a replace, never another file). Anything else is refused.
            if info.st_nlink != 2 or not _drop_orphan(folder_fd, info):
                raise Failure(
                    "install-id has another name than ours: nothing was changed, no copy was kept"
                )
            return _read_id(
                folder_fd
            )  # now with one link; a second orphan would not be removed again (nlink 2 needs one more name)
        text = os.read(fd, 65).decode("ascii", "replace").strip()
    except OSError:
        raise Failure("install-id cannot be read: nothing was changed, no copy was kept") from None
    finally:
        os.close(fd)
    if not ID_RE.fullmatch(text):
        raise Failure(
            "install-id is not what this program writes: nothing was changed, no copy was kept"
        )
    return text


# -- what is there, before anything is written --------------------------------------------------------------------------------------------------------


def _walk_failed(exc: OSError) -> None:
    raise Failure(
        f"the uploads cannot be read completely ({type(exc).__name__}: {os.path.basename(str(exc.filename))[:60]}): no copy was kept"
    )


def uploads_root(uploads: Path) -> bool:
    """True when there is an uploads folder to pack; False when there is none (an empty tar). A link or a plain file there refuses."""
    try:
        info = os.lstat(uploads)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Failure(
            f"the uploads folder cannot be read ({type(exc).__name__}): no copy was kept"
        ) from None
    if not stat.S_ISDIR(info.st_mode):
        raise Failure(
            "the uploads folder is a link or not a folder: it is not copied as empty, no copy was kept"
        )
    return True


def tar_cost(rel: str, size: int) -> int:
    """What one entry costs in the uploads tar as `tarfile` writes it (PAX): its 512-byte header, the extended header's 512-byte header (the float mtime
    always makes one), the extended header's data in 512-byte blocks (path and mtime records, with room), and the payload rounded up to 512 (a folder has none)."""
    pax = -(-(len(rel.encode()) + 64) // BLOCK) * BLOCK
    return BLOCK + BLOCK + pax + -(-size // BLOCK) * BLOCK


def uploads_stats(uploads: Path) -> int:
    """The size the uploads tar will have, at most (see `tar_cost`), the two end blocks and the padding to the record size; an unreadable folder or file is a Failure."""
    total = 2 * BLOCK
    if not uploads_root(uploads):
        return tarfile.RECORDSIZE
    for root, dirs, files in os.walk(uploads, onerror=_walk_failed):
        rel = Path(root).relative_to(uploads)
        for name in dirs:
            total += tar_cost(str(rel / name), 0)
        for name in files:
            try:
                size = os.lstat(os.path.join(root, name)).st_size
            except OSError as exc:
                raise Failure(
                    f"an upload cannot be read ({type(exc).__name__}): no copy was kept"
                ) from None
            total += tar_cost(str(rel / name), size)
    return (
        -(-total // tarfile.RECORDSIZE) * tarfile.RECORDSIZE
    )  # `tarfile` pads the whole archive to a multiple of its record size


def source_is_closed(path: Path) -> bool:
    """True when neither `<db>-wal` nor `<db>-shm` exists: nobody has the database open, and no committed frame is outside the main file."""
    for suffix in ("-wal", "-shm"):
        try:
            os.lstat(path.with_name(path.name + suffix))
            return False
        except FileNotFoundError:
            continue
        except OSError:
            return False  # cannot be told: take the way that creates nothing new and reads through SQLite
    return True


def clear_old_work(data: Path) -> None:
    """What a killed run left in `<data>/backup/.work`, removed by exact names BEFORE the space check (CL-248 step 2b, the outside review): nothing is made here (no `backup/`, no `.work`); a folder that is
    missing is nothing to clear; a link, a file or a wrong mode refuses (as the copy itself would); a name this program did not make stops it and is left alone (`clear_work`)."""
    try:
        data_fd = os.open(data, OPEN_DIR)
    except OSError as exc:
        raise Failure(f"the data folder cannot be opened ({type(exc).__name__}): no copy was kept") from None
    folder_fd = work_fd = -1
    try:
        try:
            os.stat("backup", dir_fd=data_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        folder_fd = open_own_folder("backup", data_fd, "the backup folder", make=False)
        try:
            os.stat(".work", dir_fd=folder_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        work_fd = open_own_folder(".work", folder_fd, "the work folder (backup/.work)", make=False)
        clear_work(work_fd)
    finally:
        for fd in (work_fd, folder_fd, data_fd):
            if fd >= 0:
                os.close(fd)


def database_size(path: Path) -> int:
    """The LOGICAL database at most: the file plus its `-wal` (an upper bound, from file sizes alone). SQLite is opened for the page count ONLY when BOTH `-wal` and `-shm`
    exist (the API is running: a read-only open then creates nothing); with exactly ONE of them (a crash) an open would create the other, before the space check has even
    said yes, so the bound is used instead."""
    try:
        wal, shm = (path.with_name(path.name + suffix) for suffix in ("-wal", "-shm"))
        wal_size = wal.stat().st_size if wal.exists() else 0
        if not (wal.exists() and shm.exists()):
            return path.stat().st_size + wal_size
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            pages = (
                conn.execute("PRAGMA page_count").fetchone()[0]
                * conn.execute("PRAGMA page_size").fetchone()[0]
            )
        finally:
            conn.close()
        return max(pages, path.stat().st_size) + wal_size
    except (sqlite3.Error, OSError) as exc:
        raise Failure(
            f"the database cannot be read ({type(exc).__name__}): no copy was kept"
        ) from None


def disk_check(db_size: int, up_tar_size: int, free: int) -> int:
    """The bytes the copy needs; NoRoom when `free` is less."""
    need = 2 * (db_size + up_tar_size) + MARGIN
    if free < need:
        raise NoRoom(
            f"not enough room for the copy: {free >> 20} MiB free, {need >> 20} MiB needed (twice your data and the archive's headers, and 200 MiB); free some space and start the update again",
            need,
        )
    return need


# -- the copy -----------------------------------------------------------------------------------------------------------------------------------------


def pack_uploads(uploads: Path) -> None:
    """`uploads.tar` in the current (work) folder: plain files and folders; anything else, and anything unreadable, refuses the copy."""
    with (
        os.fdopen(os.open(UPLOADS, OPEN_NEW, 0o600), "w+b") as handle,
        tarfile.open(fileobj=handle, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        if uploads_root(uploads):
            for root, dirs, files in os.walk(uploads, onerror=_walk_failed):
                rel = Path(root).relative_to(uploads)
                if rel == Path("."):
                    dirs[:] = [d for d in dirs if not d.startswith(SKIP_TOP)]
                    files = [f for f in files if not f.startswith(SKIP_TOP)]
                for name in sorted([*dirs, *files]):
                    path = Path(root) / name
                    try:
                        info = os.lstat(path)
                    except OSError as exc:
                        raise Failure(
                            f"an upload cannot be read ({type(exc).__name__}): no copy was kept"
                        ) from None
                    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                        raise Failure(
                            "the uploads hold something that is not a plain file or folder: no copy was kept"
                        )
                    try:
                        tar.add(path, arcname=str(rel / name), recursive=False)
                    except OSError as exc:
                        raise Failure(
                            f"an upload could not be read ({type(exc).__name__}): no copy was kept"
                        ) from None
        handle.flush()
        os.fsync(handle.fileno())


def bracket_holds(before: tuple, after: tuple, same_file: bool, side_files_present: bool) -> bool:
    """THE decision that a file copy of a closed database is whole: the source's (size, mtime_ns, inode) are the same before and after, the path still leads to the same file
    (`same_file`), and no side file has appeared meanwhile. Anything else: the copy is thrown away and the online backup is used, never a half copy."""
    return before == after and same_file and not side_files_present


def copy_closed_database(source: Path) -> bool:
    """A database nobody has open, copied as a FILE into `crewhub.db` in the work folder (made exclusively, 0600), then checked and switched to journal mode DELETE by SQLite
    on the COPY. True when done; False (the partial copy removed) when anything moved while it was read: the caller takes the online backup instead."""
    try:
        src_fd = os.open(source, OPEN_RO)
    except OSError:
        return False
    try:
        before = os.fstat(src_fd)
        if not stat.S_ISREG(before.st_mode):
            return False
        with os.fdopen(os.open(DB, OPEN_NEW, 0o600), "wb") as out:
            while True:
                block = os.read(src_fd, 1 << 20)
                if not block:
                    break
                out.write(block)
        after = os.fstat(src_fd)
        try:
            path_now = os.stat(source)
            same_file = (path_now.st_ino, path_now.st_dev) == (before.st_ino, before.st_dev)
        except OSError:
            same_file = False
        moved = not bracket_holds(
            (before.st_size, before.st_mtime_ns, before.st_ino),
            (after.st_size, after.st_mtime_ns, after.st_ino),
            same_file,
            not source_is_closed(source),
        )
        if moved:
            os.unlink(DB)
            return False
    finally:
        os.close(src_fd)
    dst = None
    try:
        dst = sqlite3.connect(DB)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Failure("the copy of the database did not pass its integrity check")
        dst.execute("PRAGMA journal_mode = DELETE")
    except sqlite3.Error as exc:
        if is_disk_full(exc):
            raise NoRoom(FULL_SENTENCE, 0) from None  # copy_data adds the bytes
        raise Failure(f"the database could not be copied ({type(exc).__name__})") from None
    finally:
        if dst is not None:
            dst.close()
    return True


BACKUP_PAGES = 1024  # pages per step of the online backup: Python code (the progress callback) runs between steps, so a signal handler can end the copy


def _between_pages(_status: int, _remaining: int, _total: int) -> None:
    """Called by the online backup after every step: its only job is to be Python code that runs in the main thread, where signal handlers run."""


def copy_database(source: Path) -> None:
    """The database into `crewhub.db` in the current (work) folder, integrity-checked, journal mode DELETE: as a FILE when nobody has it open (see the module docstring), else
    by SQLite's online backup (made exclusively first)."""
    if source_is_closed(source) and copy_closed_database(source):
        return
    os.close(os.open(DB, OPEN_NEW, 0o600))
    src = dst = None
    try:
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(DB)
        src.backup(dst, pages=BACKUP_PAGES, progress=_between_pages)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Failure("the copy of the database did not pass its integrity check")
        dst.execute("PRAGMA journal_mode = DELETE")
    except sqlite3.Error as exc:
        raise Failure(f"the database could not be copied ({type(exc).__name__})") from None
    finally:
        for conn in (dst, src):
            if conn is not None:
                conn.close()


def tar_member(tar: tarfile.TarFile, name: str, size: int, handle: Any, when: int) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = size, 0o600, when
    tar.addfile(info, handle)


def listed(folder_fd: int) -> list[tuple[str, int, str]]:
    """The files of the copies' own name shape, oldest first: (stamp, counter, name). Only regular files."""
    found = []
    for name in fresh_listing(folder_fd):
        match = NAME_RE.match(name)
        if match is None:
            continue
        try:
            info = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            found.append((match.group(2), int(match.group(3) or 0), name))
    return sorted(found)


def copy_data(
    data: Path,
    *,
    version: str,
    keep: int = KEEP,
    without: int = 0,
    now: Callable[[], float] = time.time,
    free_bytes: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
) -> tuple[Path | None, list[str], str]:
    """Returns (the new copy, the names removed, a warning); (None, [], "") when there is no database to copy. A warning is a failure to remove an older
    copy AFTER the new one verified: the copy is there. `without`: a person chose to go on without this many uploaded files."""
    db_path = data / "state" / DB
    if not db_path.is_file():
        require_fresh(data)  # only a truly fresh folder has nothing to copy; data that lost its database is a failure
        return None, [], ""
    up_dir = data / "uploads"
    clear_old_work(data)  # a killed run's leftovers (exact names only) FIRST: a big one must not make the space check say "no room" for a copy that would fit
    need = disk_check(database_size(db_path), uploads_stats(up_dir), free_bytes(data))
    try:
        return _make_copy(data, db_path, up_dir, version, keep, without, now)
    except NoRoom as exc:
        if exc.need:
            raise
        raise NoRoom(str(exc), need) from None  # the disk filled up WHILE writing: the same refusal, with the bytes the preflight counted
    except Failure as exc:
        # every inner road that wraps an OS or SQLite error into a Failure (the folders, install-id, the tar, the database) keeps the original as `__context__`: when THAT was a
        # full disk, the refusal is the same NoRoom (exit 8, the bytes), not a plain failure; everything else stays a Failure
        if is_disk_full(exc.__context__):
            raise NoRoom(FULL_SENTENCE, need) from None
        raise
    except (OSError, sqlite3.Error) as exc:
        if is_disk_full(exc):
            raise NoRoom(FULL_SENTENCE, need) from None
        raise


FULL_SENTENCE = "the disk filled up while the copy was written: no copy was kept; free some space and start the update again"


def _make_copy(
    data: Path,
    db_path: Path,
    up_dir: Path,
    version: str,
    keep: int,
    without: int,
    now: Callable[[], float],
) -> tuple[Path | None, list[str], str]:
    try:
        data_fd = os.open(data, OPEN_DIR)
    except OSError as exc:
        raise Failure(
            f"the data folder cannot be opened ({type(exc).__name__}): no copy was kept"
        ) from None
    folder_fd = work_fd = -1
    try:
        folder_fd = open_own_folder("backup", data_fd, "the backup folder", make=True)
    finally:
        os.close(data_fd)
    try:
        work_fd = open_own_folder(".work", folder_fd, "the work folder (backup/.work)", make=True)
        clear_work(work_fd)  # what a killed run left, by exact names
        install = install_id(folder_fd)
        with in_folder(work_fd):
            copy_database(db_path)
            user_version = check_database(DB)
            pack_uploads(up_dir)
            check_uploads_tar(UPLOADS)
            missing, known = missing_files(DB, UPLOADS)
            birth = born(DB)
            before = gone_before(folder_fd, birth)
            if ask_first(missing, known, before, without):
                raise FilesGone(len(missing), known)
            parts = {}
            for name in (DB, UPLOADS):
                digest, size = sha256_of(name)
                if size > MAX_PART:
                    raise Failure(f"{name} is larger than the format allows")
                parts[name] = {"sha256": digest, "size": size}
            when = int(now())
            commit = hashlib.sha256(f"app:{version}".encode()).hexdigest()
            meta = json.dumps(
                {
                    "schema": BACKUP_SCHEMA, "version": version, "commit": commit, "install_id": install,
                    "user_version": user_version, "parts": parts,
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when)),
                },
                sort_keys=True,
                indent=1,
            ).encode()  # fmt: skip
            with os.fdopen(os.open(OUT, OPEN_NEW, 0o600), "w+b") as out_file:
                with tarfile.open(fileobj=out_file, mode="w", format=tarfile.PAX_FORMAT) as tar:
                    for name in (DB, UPLOADS):
                        with os.fdopen(os.open(name, OPEN_RO), "rb") as handle:
                            tar_member(tar, name, parts[name]["size"], handle, when)
                    tar_member(tar, META, len(meta), io.BytesIO(meta), when)
                out_file.flush()
                os.fsync(out_file.fileno())
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(when))
        same = [c for t, c, _n in listed(folder_fd) if t == stamp]
        counter = max(same) + 1 if same else 0  # always sorts after a copy of the same second
        while True:
            final = (
                f"crewhub-backup-{version}-{stamp}" + (f"-{counter}" if counter else "") + ".tar"
            )
            try:
                os.link(
                    OUT, final, src_dir_fd=work_fd, dst_dir_fd=folder_fd
                )  # a link, not a rename: an existing copy is never overwritten
                break
            except FileExistsError:
                counter += 1
        try:  # everything from here is inside the block that removes the copy again: it is read back as a stranger would read it, or it is not kept
            os.fsync(folder_fd)
            verify_named(folder_fd, final, work_fd)
        except BaseException:
            try:
                os.unlink(final, dir_fd=folder_fd)
            except OSError:
                raise Failure(
                    f"{final} is NOT verified and could not be removed: remove it by hand"
                ) from None
            raise
        if before or without:
            remember_gone(folder_fd, birth, missing)
        gone, warning = _prune(folder_fd, final, keep, work_fd, install)
        if missing:
            said = f"{len(missing)} of the {known} uploaded files that the database knows are not there any more, so they are not in this copy"
            warning = f"{said}. {warning}" if warning else said
        return data / "backup" / final, gone, warning
    finally:
        if work_fd >= 0:
            with contextlib.suppress(OSError, Failure):
                clear_work(work_fd)
            os.close(work_fd)
            with contextlib.suppress(OSError):
                os.rmdir(".work", dir_fd=folder_fd)
        if folder_fd >= 0:
            os.close(folder_fd)


def _schema_of_mine(
    folder_fd: int, name: str, work_fd: int, install: str
) -> tuple[bool, Any, str | None, bool, tuple[int, int] | None]:
    """(True, the schema `user_version` its BACKUP.json says, `born`, `files_in_copy`) when the copy verifies AND is this install's; else (False, None, None, False, None)."""
    try:
        copy = verify_named(folder_fd, name, work_fd)
        meta = copy["meta"]
        mine = bool(meta.get("install_id") == install)
        return mine, meta.get("user_version"), copy["born"], copy["lacks"], copy["files"]
    except (Failure, OSError):
        return False, None, None, False, None


def _prune(
    folder_fd: int, just_made: str, keep: int, work_fd: int, install: str
) -> tuple[list[str], str]:
    """Keep the newest `keep` VERIFIED copies of THIS install, always the one just made, and (CL-434) the NEWEST copy of EACH schema version (`user_version` in its BACKUP.json) outside
    that count: a crash loop after a migration makes one copy per start at the NEW schema (a side file means "copy"), and must never push out the last copy made BEFORE the migration. Only a
    verified copy of this install is ever counted or removed. All that counts for ONE database: beside one that was made anew, the newest two copies of each other one stay (older ones
    go one by one, only where new copies need the place), and the warning says so; and a copy that lacks its uploaded files is counted with its like only, in all of this. Of each such kind the newest copy that misses the fewest files, and where any are missing the newest with the most files, are spared at the end, when all else is decided, so sparing them costs no other; a copy that does not say which database it is stays too. A failure here is a warning: the new copy is already verified and in place."""
    gone: list[str] = []
    good: dict[tuple[str | None, bool], int] = {}
    others: list[tuple[str, str | None]] = []
    extra: list[tuple[str, bool]] = []
    newest_of: set[Any] = set()  # the schemas whose newest copy has been seen (we walk newest first), whole or not
    going: list[tuple[str, bool]] = []
    counted: dict[tuple[str | None, bool], list[tuple[int, int, str]]] = {}  # of each kind, newest first: how many files are missing, how many are there
    try:
        ours = _schema_of_mine(folder_fd, just_made, work_fd, install)[2]
        for _stamp, _counter, name in reversed(listed(folder_fd)):
            mine, schema, birth, lacks, files = _schema_of_mine(folder_fd, name, work_fd, install)
            if name != just_made and not mine:
                continue
            if files is not None:
                counted.setdefault((birth, lacks), []).append((*files, name))
            nth = good[birth, lacks] = good.get((birth, lacks), 0) + 1
            if name != just_made and (birth is None or birth != ours):
                others.append((name, birth))
                if birth and ours and nth > OTHERS_KEEP:
                    extra.append((name, lacks))
                continue
            newest_for_its_schema = (schema, lacks) not in newest_of
            newest_of.add((schema, lacks))
            if nth > keep and name != just_made and not newest_for_its_schema:
                going.append((name, lacks))
        for kind in (False, True):
            less = sum(lacks == kind for _, lacks in going)
            too_many = sum(n for (birth, k), n in good.items() if birth and k == kind) - less - keep
            older_ones = [name for name, lacks in extra[::-1] if lacks == kind]
            going += [(name, kind) for name in older_ones[: max(0, too_many)]]
        spared = set()
        for alike in counted.values():  # `min` and `max` give the first of equals: the newest
            spared.add(min(alike, key=lambda copy: copy[0])[2])
            if any(missing for missing, _, _ in alike):
                spared.add(max(alike, key=lambda copy: copy[1])[2])
        for name, _ in going:
            if name not in spared:
                os.unlink(name, dir_fd=folder_fd)
                gone.append(name)
        others = [(name, birth) for name, birth in others if name not in gone]
        room = sum(
            os.stat(name, dir_fd=folder_fd, follow_symlinks=False).st_size for name, _ in others
        )
    except (OSError, Failure) as exc:
        return (
            gone,
            f"an older copy could not be removed ({type(exc).__name__}); the new copy is kept",
        )
    older = [name for name, birth in others if birth and ours and birth < ours]
    unknown = all(birth is None for _, birth in others)
    return gone, _about_others(len(others), room, older[0] if older else "", ours, unknown=unknown)


def _of_one(said: str) -> str:
    """The same sentence about one."""
    for many, one in (
        ("copies", "copy"),
        ("do not say", "does not say"),
        ("they are of", "it is of"),
        ("are kept", "is kept"),
        ("emove them", "emove it"),
        ("need them", "need it"),
    ):
        said = said.replace(many, one)
    return said


def _about_others(
    others: int, room: int, older: str, ours: str | None, *, unknown: bool = False
) -> str:
    """One sentence on the copies of other databases, or nothing."""
    if not others:
        return ""
    if unknown:
        said = f"{others} copies do not say which database they are of and are kept ({room / 1e6:.1f} MB). Remove them yourself when you no longer need them."
    elif not older:
        said = f"{others} copies of another database are kept ({room / 1e6:.1f} MB). Remove them yourself when you no longer need them."
    else:
        said = (
            f"{others} copies of another, older database are kept ({room / 1e6:.1f} MB), the newest is {older}. The database of now was made on {str(ours)[:10]}. Is your work gone? Then put"
            " that copy back. Did you begin anew yourself? Then remove them when you no longer need them."
        )
    return _of_one(said) if others == 1 else said
