"""CL-536 slice 3: the backup the SERVICE makes before a migration, and the proof the server asks for.

`services/api/src/crewhub_loops/backup_gate.py` (slice 1) refuses a pending migration in the service profile unless it is handed a
proof file for a fresh, verified archive. This is the writer of both. Standard library only (copied beside the launcher).

The archive is the format of docs/install.md section 2b, `crewhub-backup-<version>-<UTC>[-n].tar` in `XS/backup/` (0700, the file
0600): exactly `crewhub.db` (an online SQLite copy, integrity-checked, no write-ahead log of its own), `uploads.tar` (plain files
and folders only; anything else is skipped and counted, and a name the restore would refuse fails the backup, CL-650) and `BACKUP.json` (schema 1: version, commit, install_id, user_version,
created_at, and size + sha256 of each part). Never a secret. It is then READ BACK and verified (three plain members, sizes and
digests, the database's integrity and user_version) before the proof is written; any failure removes what this run made and raises.

THE DAILY BACKUP (`make_daily`) is a different thing with a different shape: the shape of prod's MANUAL snapshots (`~/Backups/crewhub-loops/
state-<YYYYMMDD>-<HHMMSS>-manual-pre-<sha>/`: `crewhub.db` made by SQLite's online backup and integrity-checked, plus a `SHA256SUMS`), so ONE restore
road serves both (docs/deploy.md "Backup": check integrity and user_version, stop, move the old `crewhub.db`, `-wal`, `-shm` aside, put the copy in
place at 0600). Here the folder is `XS/backup/state-<YYYYMMDD>-<HHMMSS>-daily/` (0700; files 0600) with `crewhub.db` (journal mode DELETE: one
self-contained file, no -wal/-shm needed) and `SHA256SUMS` (`sha256sum` format). The newest 7 `-daily` folders of this database are kept (and 2 of each other one), and more while crewhub is stopped (CL-951,
`crewhub_backup.py`); a copy that is the same as the last one is not kept. The UPLOADS copy (only with the flag
on) is separate, as the plan has it: `XS/backup/uploads-<YYYYMMDD>-<HHMMSS>.tar` with a one-line `.sha256` beside it (plain files and folders only); NO new archive is
made when the listing of the uploads folder (names, sizes, mtimes) is the same as at the last one, it is refused when the backup disk has less than twice the
uploads' size free, and the newest 3 of this database are kept (and 2 of each other one). Nothing else in `XS/backup` is ever removed by this program. The pre-migration archive above keeps its own
format (the gate reads it).

THE LAUNCHER opens no database itself: its Python is the first python3 of the computer, and on a Mac the SQLite of that one refuses to look at a database that is
closed. It starts this file with the Python of the release (`main` below) and reads one line of JSON.

The proof is `XS/backup/.gate-<16 hex>`, JSON `{"v","schema","archive","size","sha256","created"}`, 0600, made exclusively.
"""

from __future__ import annotations


import calendar
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

DB, UPLOADS, META = "crewhub.db", "uploads.tar", "BACKUP.json"
MEMBERS = frozenset({DB, UPLOADS, META})
MAX_PART = 64 * 1024**3
MAX_META = 64 * 1024  # CL-696: the one cap on BACKUP.json, for the read-back here and the restore's inspection; every writer in the history writes under 1 KiB
ARCHIVE_SCHEMA = 1  # CL-696: BACKUP.json's "schema"; every writer in the history writes 1
META_TOO_LARGE = "BACKUP.json is larger than 64 KiB, which no version of this program writes"
META_NOT_SCHEMA_1 = "BACKUP.json does not say schema 1: this is not an archive format this program knows"
PROOF_RE = re.compile(r"\.gate-[0-9a-f]{16}")
SAFE_MEMBER = re.compile(r"[A-Za-z0-9._ @+=,~-]+(/[A-Za-z0-9._ @+=,~-]+)*")


def member_name_ok(name: str) -> bool:
    """CL-650: THE name rule for a member of an uploads tar, one for the writer (`_uploads_tar`, `verify_archive`) and the reader (`service_restore`): relative, no `..`, and every
    part of the name made of letters, digits and `. _ @ + = , ~ - space` only. A backup this module writes holds no name that a restore would refuse."""
    return not name.startswith("/") and ".." not in name.split("/") and SAFE_MEMBER.fullmatch(name.rstrip("/")) is not None


class MetaRefused(Exception):
    """CL-696: BACKUP.json is larger than `MAX_META`. The message is one sentence that names the reason and quotes nothing of the archive."""


def read_meta(tar: tarfile.TarFile, member: tarfile.TarInfo) -> Any:  # noqa: ANN401 (JSON)
    """CL-696: BACKUP.json of an archive, read with the cap and parsed, for `verify_archive` and the restore's inspection. Larger than `MAX_META` is a `MetaRefused`
    (refused by name); JSON that does not parse is the caller's own ValueError. THREAT MODEL: an honest mistake or a damaged file (a hand-made archive, a truncated
    copy, a later format), not a hostile archive."""
    if member.size > MAX_META:
        raise MetaRefused(META_TOO_LARGE)
    data = tar.extractfile(member).read(MAX_META + 1)  # type: ignore[union-attr]
    if len(data) > MAX_META:
        raise MetaRefused(META_TOO_LARGE)
    return json.loads(data)


def meta_is_this_format(meta: object) -> bool:
    """CL-696: BACKUP.json says `schema` 1, as the Mac readers (`mac-backup.read_copy`, `copydata.read_copy`) demand."""
    return isinstance(meta, dict) and meta.get("schema") == ARCHIVE_SCHEMA


class BackupFailed(RuntimeError):
    """No verified backup was made: nothing may migrate. The message is one sentence."""


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


READONLY_ROLLBACK = 776  # SQLITE_READONLY_ROLLBACK: only who may write can take a half change back


def user_version(db: Path) -> int | None:
    """The schema number of `db`, read-only; None when there is no database file yet."""
    if not db.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        try:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", 0) == READONLY_ROLLBACK:
            if _was_empty(db):
                return 0
            raise BackupFailed(
                f"a start was cut off: {db.name}-journal lies beside the database, and it is not sure that it belongs to it. Nothing was changed. Put a backup back:"
                " crewhub service restore (it moves both aside)"
            ) from None
        raise BackupFailed("the database cannot be read to see its schema") from None


def _was_empty(db: Path) -> bool:
    """CL-962: a first start that was cut off leaves a `-journal`, and that says how many pages the database had before (SQLite's file format, section 3). None:
    there was nothing in it yet. The server takes the half change back itself, through its own door; this program never opens it to write."""
    try:
        with open(f"{db.resolve()}-journal", "rb") as handle:  # SQLite puts it beside the file, not beside a link to it
            head = handle.read(20)
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:  # beside a copy that was put in place the same journal would empty it
            if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                return False
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        return False
    return len(head) == 20 and head[:8] == b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" and head[16:20] == b"\0\0\0\0"


def _sha(path: Path) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not path.is_dir() or path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise BackupFailed("the backup folder is not a private folder of this user")
    if not os.access(path, os.W_OK | os.X_OK):
        raise BackupFailed("the backup folder cannot be written")


def _walk_uploads(uploads: Path):  # noqa: ANN202
    """(path, arcname) of every entry of the uploads folder; arcname is None for an entry that is no plain file or folder (a link, a device): it is not backed up."""
    if uploads.is_dir():  # the folder itself may be a link to another disk; a link inside it is not followed
        for here, dirs, files in os.walk(uploads, followlinks=False):
            for name in sorted(dirs) + sorted(files):
                path = Path(here) / name
                os.lstat(path)  # an entry that vanished mid-walk is an error, as it always was
                plain = not path.is_symlink() and (path.is_dir() or path.is_file())
                yield path, (path.relative_to(uploads).as_posix() if plain else None)


GONE_AT_ONCE = 10  # this many uploaded files more missing than at the last good copy: rather a disk that is not connected than files that are gone
FILES_GONE = "FILES ARE GONE"  # what a person types for those: `crewhub service backup --uploads-backup once` asks it


class ManyGone(BackupFailed):
    """So many are missing that a person says whether they are gone. `n`: how many are missing now."""

    def __init__(self, said: str, n: int) -> None:
        super().__init__(f"{said} No copy of the uploaded files was made. Are the files gone for good? Then run this at a terminal, it asks you: crewhub service backup --uploads-backup once")
        self.said, self.n = said, n


def known_files(database: Path) -> set[str]:
    """The uploaded files that this database knows, by their name in the uploads folder."""
    try:
        conn = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        try:
            tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            files = {key for (key,) in conn.execute("SELECT storage_key FROM attachments WHERE deleted_at IS NULL")} if "attachments" in tables else set()
            return files | ({f"intake/{key}" for (key,) in conn.execute("SELECT storage_key FROM p_intake_files")} if "p_intake_files" in tables else set())
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        raise BackupFailed("the database does not say which uploaded files there are, so no copy of them was made") from None


def on_disk(uploads: Path) -> set[str]:
    return {arc for _path, arc in _walk_uploads(uploads) if arc is not None}


def in_archive(archive: Path) -> set[str]:
    """The files in an archive of the uploads; an error when it cannot be read to its end."""
    with tarfile.open(archive, "r:") as tar:
        return {m.name for m in tar.getmembers() if m.isfile()}


def _absent(keys: set[str], uploads: Path) -> set[str]:
    """Which of these are really not there. One that is there, or whose folder cannot be looked into, is an error: a copy without it is not whole."""
    gone = set()
    for key in sorted(keys):
        try:
            os.lstat(uploads / key)
        except FileNotFoundError:
            gone.add(key)
            continue
        except OSError:
            pass
        raise BackupFailed(
            f"the folder {(uploads / key).parent} cannot be read, or it is behind a link, so its files would be missing: no copy of the uploaded files was made. "
            "Let this user read it, or put the folder itself in the place of the link. Then run: crewhub service backup"
        )
    return gone


def check_whole(copy: Path, xs: Path, have: set[str]) -> int:
    """A copy of the uploads (`have`: the files in it) that misses a file its database `copy` knows is never called good. The exception is a file that was gone before: no copy can hold it, so
    it is counted, and the count is returned. Are they suddenly many, or all of them, then the disk is perhaps not connected: an error, until a person says that they are gone (`accept_gone`)."""
    known, uploads = known_files(copy), xs / "uploads"
    gone = _absent(known - have, uploads)
    if gone and gone - known_files(xs / "state" / DB):
        raise BackupFailed("an uploaded file was removed while the copy was made, so no copy of the uploaded files was made. Wait for the next night, or run: crewhub service backup")
    n, before = len(gone), gone_before(xs / "backup")
    if n - before >= GONE_AT_ONCE or n > before and n == len(known):
        raise ManyGone(f"Of the uploaded files that crewhub knows ({len(known)}), {n} are not there; at the last good copy that was {before}. Is the disk with {uploads} connected?", n)
    return n


def gone_before(backup: Path) -> int:
    """How many were missing at the last good copy of the uploads beside this database, or when a person said that they are gone."""
    said = (_read_json_file(backup / LAST_UPLOADS) or {}).get("gone")
    return said["n"] if isinstance(said, dict) and isinstance(said.get("n"), int) and said.get("of") == _born_now(backup) else 0


def accept_gone(backup: Path, n: int) -> None:
    _private_dir(backup)
    _write_last_uploads(backup, {**(_read_json_file(backup / LAST_UPLOADS) or {}), "gone": {"n": n, "of": _born_now(backup)}})


def many_gone(xs: Path) -> ManyGone | None:
    """What a person is asked before a copy of the uploads, or nothing. Every other error is for the backup itself."""
    try:
        check_whole(xs / "state" / DB, xs, on_disk(xs / "uploads"))
    except ManyGone as asked:
        return asked
    except (BackupFailed, OSError):
        pass
    return None


def refused_names(uploads: Path) -> list[str]:
    """CL-662: the names the writer refuses (the same walk, the same rule): `crewhub service backup --list-names` prints them, on a terminal only. Never logged."""
    return [arc for _path, arc in _walk_uploads(uploads) if arc is not None and not member_name_ok(arc)]


def refusal_text(count: int) -> str:
    """The one sentence a refused backup says: the count, the rule in words, and the command that lists the names (CL-662). It carries no name."""
    return (
        f"{count} file names in the uploads folder are outside what a restore accepts, so a backup of them could not be put back and none was made. "
        "A path is accepted only when it is relative, no part of it is exactly '..', and every part is made of the letters a-z and A-Z, the digits 0-9, spaces and . _ @ + = , ~ - and nothing else. "
        "To see which names they are, run this on your own terminal: crewhub service backup --list-names"
    )


def _uploads_tar(uploads: Path, out: Path) -> int:
    """Plain files and folders into `out`; returns how many entries (links, devices) were skipped. A name the restore's rule refuses fails the backup (CL-650): a count, never a name."""
    skipped, refused = 0, 0
    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as tar:
        for path, arcname in _walk_uploads(uploads):
            if arcname is None:
                skipped += 1
            elif not member_name_ok(arcname):
                refused += 1
            else:
                tar.add(path, arcname=arcname, recursive=False)
    if refused:
        raise BackupFailed(refusal_text(refused))
    return skipped


def make_archive(xs: Path, *, version: str, commit: str, install_id: str, now: float | None = None, whole: bool = True) -> tuple[Path, int]:
    """The verified archive of `XS/state/crewhub.db` and `XS/uploads`; returns (its path, the schema it holds). `whole=False` is for a start that only changes the database:
    uploaded files that would be missing do not stop it, they are counted and said. The database is always whole."""
    db = xs / "state" / "crewhub.db"
    have = user_version(db)
    if have is None:
        raise BackupFailed("there is no database to back up")
    backup = xs / "backup"
    _private_dir(backup)
    work = backup / f".work-{secrets.token_hex(8)}"
    work.mkdir(mode=0o700)
    made: list[Path] = []
    try:
        copy = work / DB
        src = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            dst = sqlite3.connect(copy)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
                if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise BackupFailed("the copy of the database failed its integrity check")
            finally:
                dst.close()
        finally:
            src.close()
        try:
            skipped = _uploads_tar(xs / "uploads", work / UPLOADS)
        except (OSError, BackupFailed):
            if whole or not (xs / "uploads").is_symlink():
                raise
            skipped = 0  # on another disk: no room for all of it here, or a name that is refused
            with tarfile.open(work / UPLOADS, "w"):
                pass
        gone = missing = 0
        try:
            gone = check_whole(copy, xs, in_archive(work / UPLOADS))
        except BackupFailed:
            if whole:
                raise
            missing = len(known_files(copy) - in_archive(work / UPLOADS))
        parts = {}
        for name in (DB, UPLOADS):
            digest, size = _sha(work / name)
            parts[name] = {"sha256": digest, "size": size}
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
        meta = {
            "schema": 1, "version": version, "commit": commit, "install_id": install_id, "user_version": have,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "parts": parts,
        }  # fmt: skip
        meta_bytes = json.dumps(meta, sort_keys=True, indent=1).encode()
        counter = 0
        while True:
            final = backup / f"crewhub-backup-{version}-{stamp}{f'-{counter}' if counter else ''}.tar"
            try:
                fd = os.open(final, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                break
            except FileExistsError:
                counter += 1
        made.append(final)
        with os.fdopen(fd, "wb") as handle, tarfile.open(fileobj=handle, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name in (DB, UPLOADS):
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = parts[name]["size"], 0o600, int(time.time())
                with open(work / name, "rb") as part:
                    tar.addfile(info, part)
            info = tarfile.TarInfo(META)
            info.size, info.mode, info.mtime = len(meta_bytes), 0o600, int(time.time())
            tar.addfile(info, io.BytesIO(meta_bytes))
            handle.flush()
            os.fsync(handle.fileno())
        verify_archive(final, work, expect_schema=have)
        _sync_dir(backup)  # the archive's directory entry is durable
        if skipped:
            print(f"backup: {skipped} entries of the uploads folder are not plain files and were not copied")
        if gone:
            print(f"backup: {gone_line({'gone': {'n': gone}})}", flush=True)
        if missing:
            print(
                f"backup: {final.name} holds the whole database. Uploaded files that crewhub knows and that are not in it: {missing}."
                f" Is the disk with {xs / 'uploads'} connected, and can this user read all of it? crewhub starts all the same.", flush=True)  # fmt: skip
        return final, have
    except BaseException:
        for path in made:
            try:
                os.unlink(path)
            except OSError:
                pass
        raise
    finally:
        for name in (DB, UPLOADS, META):
            try:
                os.unlink(work / name)
            except OSError:
                pass
        try:
            os.rmdir(work)
        except OSError:
            pass


def verify_archive(archive: Path, work: Path, *, expect_schema: int) -> None:
    """Read the archive back the way a stranger would: three plain members, sizes and digests as BACKUP.json says, the
    database passes its integrity check and holds the schema it should."""
    try:
        with tarfile.open(archive, "r:") as tar:
            members = tar.getmembers()
            if len(members) != 3 or {m.name for m in members} != MEMBERS:
                raise BackupFailed("the archive does not hold exactly its three parts")
            by_name = {m.name: m for m in members}
            for m in members:
                if not m.isfile() or m.linkname or m.size > MAX_PART:
                    raise BackupFailed("the archive holds a part that is not a plain file")
            with tarfile.open(fileobj=tar.extractfile(by_name[UPLOADS]), mode="r:") as inner:  # CL-650: what the restore will judge, judged now
                if not all((m.isfile() or m.isdir()) and member_name_ok(m.name) for m in inner):
                    raise BackupFailed("the uploads in the archive hold a member that a restore would refuse")
            try:
                meta = read_meta(tar, by_name[META])  # CL-696: with the cap (it was read whole)
            except MetaRefused as exc:
                raise BackupFailed(str(exc)) from None
            for name in (DB, UPLOADS):
                digest, size = hashlib.sha256(), 0
                source = tar.extractfile(by_name[name])
                with open(work / f"verify-{name}", "wb") as out:
                    while chunk := source.read(1 << 20):  # type: ignore[union-attr]
                        digest.update(chunk)
                        size += len(chunk)
                        out.write(chunk)
                if (digest.hexdigest(), size) != (meta["parts"][name]["sha256"], meta["parts"][name]["size"]):
                    raise BackupFailed("a part of the archive does not match its recorded digest")
        check = sqlite3.connect(work / f"verify-{DB}")
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or int(check.execute("PRAGMA user_version").fetchone()[0]) != expect_schema:
                raise BackupFailed("the database inside the archive is damaged or at another schema")
        finally:
            check.close()
        if not meta_is_this_format(meta):  # CL-696: last, so every earlier refusal keeps its sentence
            raise BackupFailed(META_NOT_SCHEMA_1)
    except (tarfile.TarError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        raise BackupFailed("the archive could not be read back and verified") from None
    finally:
        for name in (DB, UPLOADS):
            try:
                os.unlink(work / f"verify-{name}")
            except OSError:
                pass


def write_proof(archive: Path, schema: int, now: float | None = None) -> Path:
    """The one-run proof for the server's gate, beside the archive."""
    digest, size = _sha(archive)
    body = {
        "v": 1, "schema": schema, "archive": archive.name, "size": size, "sha256": digest,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }  # fmt: skip
    proof = archive.parent / f".gate-{secrets.token_hex(8)}"
    fd = os.open(proof, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(body))
        handle.flush()
        os.fsync(handle.fileno())
    _sync_dir(archive.parent)  # the proof's directory entry is durable
    return proof


def drop_old_proofs(backup: Path, older_than_s: float = 3600.0) -> None:
    """Proofs this program made and nobody consumed (a start that failed): the ones older than an hour, by exact name."""
    try:
        names = os.listdir(backup)
    except OSError:
        return
    for name in names:
        path = backup / name
        try:
            if PROOF_RE.fullmatch(name) and time.time() - os.lstat(path).st_mtime > older_than_s:
                os.unlink(path)
        except OSError:
            pass


# ----------------------------------------------------------------------------------------------------------------- the daily backup
DAILY_RE = re.compile(r"state-(\d{8})-(\d{6})-daily")
DAILY_KEEP = 7
OTHERS_KEEP = 2  # of each other database: one that was made anew never pushes out the copies with the work in it
A_NIGHT = 2  # of the old ones at most this many go at one clean-up: after nights that removed nothing, the good ones do not all go at once
LAST_NAME = "last-daily.json"


def _write_sums(folder: Path, names: list[str]) -> None:
    lines = "".join(f"{_sha(folder / name)[0]}  {name}\n" for name in names)
    fd = os.open(folder / "SHA256SUMS", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(lines)
        handle.flush()
        os.fsync(handle.fileno())


def _macos_made(folder: Path, name: str) -> bool:
    """On macOS only: the two kinds of file macOS itself puts into a folder it looks at, `.DS_Store` (Finder) and `._<name>` (AppleDouble, on a volume that cannot hold
    the extended attributes), and only as a REGULAR file (judged by `lstat`, no link followed): a folder or a link of that name is an extra like any other. Nothing
    else is ignored, and never on another system."""
    if sys.platform != "darwin" or not (name == ".DS_Store" or (name.startswith("._") and len(name) > 2)):
        return False
    try:
        return stat.S_ISREG(os.lstat(folder / name).st_mode)
    except OSError:
        return False


def verify_daily(folder: Path) -> int:
    """Check a daily folder the way `sha256sum -c` and prod's restore steps do; returns the schema number it holds."""
    try:
        wanted = {DB, "SHA256SUMS"}
        found = {p.name for p in folder.iterdir() if not _macos_made(folder, p.name)}
        if found != wanted:
            # the names say what is wrong (they are file names of this folder, never content); a failed run leaves its folder, so the same names are on the disk
            raise BackupFailed(
                "the backup folder does not hold exactly the expected files"
                + (f" (extra: {', '.join(sorted(found - wanted))[:200]})" if found - wanted else "")
                + (f" (missing: {', '.join(sorted(wanted - found))})" if wanted - found else "")
            )
        for line in (folder / "SHA256SUMS").read_text().splitlines():
            digest, _, name = line.partition("  ")
            if name != DB or _sha(folder / name)[0] != digest:
                raise BackupFailed("a file of the backup does not match its SHA256SUMS")
        conn = sqlite3.connect(f"{(folder / DB).resolve().as_uri()}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupFailed("the database in the backup fails its integrity check")
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except (OSError, ValueError, sqlite3.Error):
        raise BackupFailed("the backup could not be read back and verified") from None


def make_daily(xs: Path, *, now: float | None = None) -> tuple[Path, int]:
    """One daily snapshot folder (see the module docstring), read back and verified; returns (its path, the schema it holds). Any SQLite or disk error is a
    BackupFailed (the caller records it)."""
    db = xs / "state" / DB
    if user_version(db) is None:
        raise BackupFailed("there is no database to back up")
    backup = xs / "backup"
    _private_dir(backup)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    folder = backup / f"state-{stamp}-daily"
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise BackupFailed("a daily backup of this second already exists") from None
    except OSError:
        raise BackupFailed("the backup folder cannot be written") from None
    try:
        src = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        try:
            dst = sqlite3.connect(folder / DB)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
                if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise BackupFailed("the copy of the database failed its integrity check")
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(folder / DB, 0o600)
        _write_sums(folder, [DB])
        return folder, verify_daily(folder)
    except (sqlite3.Error, OSError):
        raise BackupFailed("the database could not be copied (is the disk full?)") from None
    finally:
        if not (folder / "SHA256SUMS").exists() or sys.exc_info()[0] is not None:
            for name in (DB, "SHA256SUMS"):
                try:
                    os.unlink(folder / name)
                except OSError:
                    pass
            try:
                os.rmdir(folder)
            except OSError:
                pass


UPLOADS_RE = re.compile(r"uploads-(\d{8}-\d{6})\.tar")
UPLOADS_KEEP = 3
LAST_UPLOADS = "last-uploads.json"


def uploads_listing(uploads: Path) -> tuple[str, int]:
    """(a hash of the names, sizes and mtimes of the plain files and folders, the total bytes); links are skipped."""
    digest, total = hashlib.sha256(), 0
    rows = []
    if uploads.is_dir():  # the folder itself may be a link to another disk; a link inside it is not followed
        for here, dirs, files in os.walk(uploads, followlinks=False):
            for name in dirs + files:
                path = Path(here) / name
                info = os.lstat(path)
                if path.is_symlink() or not (path.is_dir() or path.is_file()):
                    continue
                rows.append(f"{path.relative_to(uploads).as_posix()}\0{info.st_size if path.is_file() else -1}\0{info.st_mtime_ns}")
                total += info.st_size if path.is_file() else 0
    for row in sorted(rows):
        digest.update(row.encode("utf-8", "surrogateescape") + b"\n")  # CL-650: a name that is not valid UTF-8 is hashed as its bytes; the writer then refuses it with a clean sentence
    return digest.hexdigest(), total


def _write_last_uploads(backup: Path, record: dict) -> None:
    tmp = backup / f".{LAST_UPLOADS}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(record))
    os.replace(tmp, backup / LAST_UPLOADS)


HALF_RE = re.compile(r"\.uploads-[0-9a-f]{12}\.tmp")  # the name that `make_uploads` works under


def drop_half(backup: Path, older_than_s: float = 3600.0) -> None:
    """The half archives of nights that were killed. Only for who holds the lock on the backup folder, so that no other backup is writing one: by exact name, a plain file of this user, not written to for an hour."""
    try:
        names = os.listdir(backup)
    except OSError:
        return
    for name in names:
        try:
            info = os.lstat(backup / name)
            if HALF_RE.fullmatch(name) and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1 and time.time() - info.st_mtime > older_than_s:
                os.unlink(backup / name)
        except OSError:
            pass


def _good(archive: Path, database: Path, xs: Path) -> bool:
    """Whether the archive that is there already is a copy to rely on: with its check file, readable to its end, and missing nothing."""
    try:
        if _size(archive.with_name(archive.name + ".sha256")) == 0:
            return False
        have = in_archive(archive)
    except (OSError, tarfile.TarError):
        return False
    return not (known_files(database) & on_disk(xs / "uploads")) - have


def make_uploads(xs: Path, *, now: float | None = None, free_bytes: int | None = None, database: Path | None = None) -> Path | None:
    """The uploads archive (flag on), whole for `database` (the copy of this run; else the one of now): None when the listing is the same as at the last one and that one is good; refused when the backup disk has less than twice the uploads' size
    free; otherwise `uploads-<stamp>.tar` + `.sha256`, read back. It removes nothing: `prune_uploads` does."""
    backup = xs / "backup"
    _private_dir(backup)
    database = database or xs / "state" / DB
    listing, total = uploads_listing(xs / "uploads")
    births, ours = {n: b for n, b in _uploads_births(backup) if b}, _born_now(backup)
    last = _read_json_file(backup / LAST_UPLOADS)
    if ours and last is not None and _written_births(backup) is None:
        _write_last_uploads(backup, {**last, "born": births})
    copied = str((last or {}).get("name", ""))
    of_another = ours and births.get(copied, ours) != ours  # the same files, but `copied` goes with its own database and can be cleaned up with it
    if last is not None and last.get("listing") == listing and not of_another and _good(backup / copied, database, xs):
        gone = check_whole(database, xs, on_disk(xs / "uploads"))
        _write_last_uploads(backup, {**(_read_json_file(backup / LAST_UPLOADS) or {}), "gone": {"n": gone, "of": ours}, "missing": _written_missing(backup) | {copied: gone}})
        return None
    free = shutil.disk_usage(backup).free if free_bytes is None else free_bytes
    if free < 2 * total + (1 << 20):
        raise BackupFailed("there is not twice the uploads' size free on the backup disk: no uploads copy was made")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    final = backup / f"uploads-{stamp}.tar"
    if any(os.path.lexists(p) for p in (final, final.with_name(final.name + ".sha256"))):  # the clock went back: the older one is never written over, nor removed when this one fails
        raise BackupFailed("an uploads copy of this second already exists: no copy of the uploaded files was made. Run it again: crewhub service backup")
    work = backup / f".uploads-{secrets.token_hex(6)}.tmp"
    try:
        _uploads_tar(xs / "uploads", work)
        os.chmod(work, 0o600)
        with tarfile.open(work, "r:") as tar:
            tar.getmembers()  # read back: a damaged archive fails here
        gone = check_whole(database, xs, in_archive(work))
        digest, _ = _sha(work)
        os.replace(work, final)
        side = backup / f"uploads-{stamp}.tar.sha256"
        fd = os.open(side, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(f"{digest}  {final.name}\n")
        _write_last_uploads(backup, {"listing": listing, "name": final.name, "born": births | ({final.name: ours} if ours else {}), "gone": {"n": gone, "of": ours},
                                      "missing": {n: m for n, m in _written_missing(backup).items() if os.path.lexists(backup / n)} | {final.name: gone}})  # fmt: skip
    except (OSError, tarfile.TarError, BackupFailed) as exc:
        for leftover in (work, final):
            try:
                os.unlink(leftover)
            except OSError:
                pass
        if isinstance(exc, BackupFailed):
            raise
        raise BackupFailed("the uploads archive could not be made (is the disk full?)") from None
    return final


def _whole(folder: Path) -> bool:
    """`SHA256SUMS` is written last, so a daily folder without it never counts as a backup. It is never removed either: its database can be whole."""
    try:
        return os.lstat(folder / "SHA256SUMS").st_size > 0
    except OSError:
        return False


def _daily(backup: Path) -> tuple[list[str], list[str]]:
    """(the whole daily folders, the half ones), oldest name first."""
    try:
        names = sorted(n for n in os.listdir(backup) if DAILY_RE.fullmatch(n))
    except OSError:
        return [], []
    whole = [n for n in names if _whole(backup / n)]
    return whole, [n for n in names if n not in whole]


def born(database: Path, *, closed: bool = True) -> str | None:
    """When this database was made: its first migration wrote that, and it says WHICH database it is, also after a copy is put back. None: it cannot be read."""
    try:
        conn = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro{'&immutable=1' if closed else ''}", uri=True, timeout=30)
        try:
            row = conn.execute("SELECT created_at FROM principals WHERE id = 'system'").fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None
    return str(row[0]) if row and row[0] else None


def spare(copies: list[tuple[str, str | None]], ours: str | None, keep: int) -> list[str]:
    """Which of these copies (name, `born`; the oldest first) can go: of our database all but the newest `keep`. Of each other one the newest two always stay, and older
    ones go one by one, only where new copies need the place. One that does not say which database it is stays, and beside such a database everything stays. (`crewhub_loops/checked_copy.py` has the same rule; this file is installed without it.)"""
    of: dict[str, list[str]] = {}
    for name, birth in copies:
        if birth is not None and ours is not None:
            of.setdefault(birth, []).append(name)
    gone = of.pop(ours or "", [])[:-keep]
    too_many = sum(b is not None for _, b in copies) - len(gone) - keep
    rest = {n for names in of.values() for n in names[:-OTHERS_KEEP]}
    return gone + [n for n, _ in copies if n in rest][: max(0, too_many)]


def _daily_births(backup: Path) -> list[tuple[str, str | None]]:
    return [(name, born(backup / name / DB)) for name in _daily(backup)[0]]


def old_daily(backup: Path, made: str = "") -> list[str]:
    """What can go. `made`: the copy of this run, which says which database is ours; else the newest."""
    copies = _daily_births(backup)
    return spare(copies, dict(copies).get(made or (copies[-1][0] if copies else "")), DAILY_KEEP)


def others(backup: Path, made: str) -> dict | None:
    """The copies of other databases, for the log and the status: how many, how much room, the newest daily one of an OLDER database (None: there is none), and when ours was made."""
    daily, ours = _daily_births(backup), born(backup / made / DB)
    found = [(backup / name / DB, name, birth) for name, birth in daily if birth is None or birth != ours]
    older = [name for _, name, birth in found if birth and ours and birth < ours]
    found += [(backup / name, name, birth) for name, birth in _uploads_births(backup) if birth is None or birth != ours]
    if not found:
        return None
    return {"n": len(found), "bytes": sum(_size(path) for path, _, _ in found), "older": older[-1] if older else None, "born": ours,
            "unknown": all(birth is None for _, _, birth in found)}  # fmt: skip


def _of_one(said: str) -> str:
    """The same sentence about one."""
    for many, one in (("backup files", "backup file"), ("do not say", "does not say"), ("they are of", "it is of"), ("are kept", "is kept"), ("emove them", "emove it"), ("need them", "need it")):
        said = said.replace(many, one)
    return said


def others_line(last: dict) -> str:
    """One sentence on them, or nothing."""
    said = last.get("others")
    if not isinstance(said, dict):
        return ""
    many = f"{said.get('n')} backup files of another"
    room = f"are kept ({(said.get('bytes') or 0) / 1e6:.1f} MB)"
    if said.get("unknown"):
        line = f"{said.get('n')} backup files do not say which database they are of and {room}. Remove them yourself when you no longer need them."
    elif not said.get("older"):
        line = f"{many} database {room}. Remove them yourself when you no longer need them."
    else:
        line = (
            f"{many}, older database {room}, the newest is {said['older']}. The database of now was made on {str(said.get('born'))[:10]}. Is your work gone? Then put that backup back"
            " (`crewhub service restore`). Did you begin anew yourself? Then remove them when you no longer need them."
        )
    return _of_one(line) if said.get("n") == 1 else line


def without_sums(backup: Path) -> dict | None:
    """The daily folders without a check file, for the log and the status: how many and how much room. Nothing removes them, so they are said."""
    names = _daily(backup)[1]
    return {"n": len(names), "bytes": sum(_size(p) for n in names for p in (backup / n).glob("*"))} if names else None


def without_sums_line(last: dict, backup: Path) -> str:
    """One sentence on them, or nothing."""
    said = last.get("without_sums")
    if not isinstance(said, dict):
        return ""
    one, room = said.get("n") == 1, f"({(said.get('bytes') or 0) / 1e6:.1f} MB)"
    if one:
        return f"1 backup folder in {backup} has no checksum file {room}: crewhub does not remove it. Look whether you still need it."
    return f"{said.get('n')} backup folders in {backup} have no checksum file {room}: crewhub does not remove them. Look whether you still need them."


def holds_gone(backup: Path) -> tuple[int, list[str]]:
    """(how many files the database of now knows that are not there, the archives that stay for them: of each such file the newest one that still holds it)."""
    xs = backup.parent
    left = _absent(known_files(xs / "state" / DB) - on_disk(xs / "uploads"), xs / "uploads")
    n, stays = len(left), []
    for name in reversed([name for name, _ in _uploads_births(backup)] if left else []):
        try:
            found = left & in_archive(backup / name)
        except (OSError, tarfile.TarError):
            continue
        if found:
            stays.append(name)
            left -= found
    return n, stays


def gone_line(last: dict) -> str:
    """What is said about the files that are gone and the copies that stay for them, or nothing."""
    said = last.get("gone")
    if not isinstance(said, dict) or not said.get("n"):
        return ""
    line = f"Uploaded files that crewhub knows and that are not there any more: {said['n']}. No new copy holds them."
    if "stays" not in said:
        return line
    return line + (f" Kept because it still holds some of them: {', '.join(said['stays'])}." if said["stays"] else " No older copy of the uploads holds them.")


def later_daily(backup: Path, name: str) -> int:
    """How many whole daily folders have a later date than `name`, the one just made: any means that the clock went back."""
    return sum(n > name for n in _daily(backup)[0])


def old_uploads(backup: Path) -> list[str]:
    """Never the one made last: after the clock went back it has the oldest name. Nor, while the one made last is less than half of the biggest one of this database, the newest
    that is not so small: an uploads folder that was lost, or that is not put back yet, never pushes out the newest archive with the files in it. Nor one that `_fullest` or `holds_gone` names."""
    made, copies, ours = (_read_json_file(backup / LAST_UPLOADS) or {}).get("name"), _uploads_births(backup), _born_now(backup)
    sizes = {name: _size(backup / name) for name, _ in copies}
    half = max((sizes[name] for name, birth in copies if birth == ours), default=0) / 2
    full = [name for name, birth in copies if birth == ours and sizes[name] >= half]
    stays = {made, *(full[-1:] if sizes.get(str(made), 0) < half else [])}
    old = [name for name in spare(copies, ours, UPLOADS_KEEP) if name not in stays]
    full_ones = _fullest(backup, copies, ours) if old else set()
    old = [name for name in old if name not in full_ones]
    try:
        held = holds_gone(backup)[1] if old else []
    except (BackupFailed, OSError):
        return []  # it cannot be told what they hold that is nowhere else
    return [name for name in old if name not in held]


def _fullest(backup: Path, copies: list[tuple[str, str | None]], ours: str | None) -> set[str]:
    """Where an archive of another database misses uploaded files, two of that database stay on top of the count: the newest that misses the fewest, and the newest with the most files. How many one misses
    is written down when it is made. One without that number is not taken for a whole one, and nothing goes because of it. Where nothing is missing the newest is both, and that one stays anyway.
    Not for the database of now: there `holds_gone` knows which files are gone, and one more that stays would keep what was erased on purpose."""
    missing, of, stays = _written_missing(backup), {}, set()
    for name, birth in reversed(copies):
        if birth != ours:
            of.setdefault(birth, []).append(name)
    for names in of.values():
        if not any(missing.get(name) for name in names):
            continue
        files = {}
        for name in names:
            try:
                files[name] = len(in_archive(backup / name))
            except (OSError, tarfile.TarError):  # damaged: it does not take the place of one that can be read
                continue
        counted = [name for name in files if name in missing]
        stays |= {min(counted, key=missing.__getitem__)} if counted else set()  # `min` and `max` give the first of equals: the newest
        stays |= {max(files, key=files.__getitem__)} if files else set()
    return stays


def _size(path: Path) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _born_now(backup: Path) -> str | None:
    return born(backup.parent / "state" / DB, closed=False)


def _uploads_births(backup: Path) -> list[tuple[str, str | None]]:
    """The archives with the database each was made beside, the oldest first. An archive does not hold that, so it is written down when it is made (`LAST_UPLOADS`). While nothing is written down yet
    they are of an older version of this program: what was made before the database of now is of another one. That is judged once (`make_uploads` writes it down); after it, one without a note is unknown."""
    try:
        names = sorted(n for n in os.listdir(backup) if UPLOADS_RE.fullmatch(n))
    except OSError:
        return []
    known, ours = _written_births(backup), _born_now(backup)
    if known is not None:
        return [(n, known.get(n)) for n in names]
    start = re.sub(r"[-:T]", "", ours)[:14] if ours else ""
    return [(n, (None if not ours else ours if n[8:23].replace("-", "") >= start else "before")) for n in names]


def _written_births(backup: Path) -> dict[str, str] | None:
    said = (_read_json_file(backup / LAST_UPLOADS) or {}).get("born")
    return {n: b for n, b in said.items() if isinstance(b, str)} if isinstance(said, dict) else None


def _written_missing(backup: Path) -> dict[str, int]:
    """How many uploaded files that its database knew each archive misses, where that is written down."""
    said = (_read_json_file(backup / LAST_UPLOADS) or {}).get("missing")
    return {n: m for n, m in said.items() if type(m) is int and m >= 0} if isinstance(said, dict) else {}


def prune_uploads(backup: Path, gone: int = 0) -> list[str]:
    """Remove the uploads archives beyond the newest 3 of this database and 2 of each other, each with its check file, at most two in one run (`gone` went before). Returns the archives removed."""
    removed = []
    for old in old_uploads(backup)[: max(0, A_NIGHT - gone)]:
        for victim in (old, old + ".sha256"):
            try:
                os.unlink(backup / victim)
                removed += [victim] if victim == old else []
            except OSError:
                pass
    return removed


def _read_json_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def prune_daily(backup: Path, made: str = "") -> list[str]:
    """Remove the daily folders beyond the newest 7 of this database and 2 of each other (by the stamp in the name), by exact name, at most two; one without a check file stays (`without_sums`); never `made`, the one of this run (after the clock went back
    it has the oldest name); a folder that holds anything but the files
    this program makes is left and reported. Returns the names removed."""
    old = [name for name in old_daily(backup, made) if name != made][:A_NIGHT]
    return [name for name in old if _remove_daily(backup / name)]


def _remove_daily(folder: Path) -> bool:
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        inside = {p.name for p in folder.iterdir()}
        made_by_macos = sorted(n for n in inside if _macos_made(folder, n))  # a Finder's `.DS_Store` must not keep an old folder for ever
        if not inside - set(made_by_macos) <= {DB, "SHA256SUMS"}:
            return False
        for item in (DB, "SHA256SUMS", *made_by_macos):
            try:
                os.unlink(folder / item)
            except FileNotFoundError:
                pass
        os.rmdir(folder)
        return True
    except OSError:
        return False


def drop_if_same(folder: Path) -> Path | None:
    """CL-951: when the new daily folder holds the same database as the one before it, the NEW one goes and the older one is returned: a stopped crewhub does not fill the
    disk, and equal copies push nothing out. The older one is read back first; a damaged one never replaces a good one. Only an OLDER name: of two equal copies one always stays."""
    others = [n for n in _daily(folder.parent)[0] if n < folder.name]
    if not others:
        return None
    last = folder.parent / others[-1]
    try:
        if last.is_symlink() or (last / "SHA256SUMS").read_text() != (folder / "SHA256SUMS").read_text():
            return None
        verify_daily(last)
    except (OSError, ValueError, BackupFailed):
        return None
    return last if _remove_daily(folder) else None


def write_last(backup: Path, record: dict) -> None:
    """The outcome of the last daily run, for `service status` (0600, replaced whole)."""
    tmp = backup / f".{LAST_NAME}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(record))
    os.replace(tmp, backup / LAST_NAME)


def read_last(backup: Path) -> dict | None:
    return _read_json_file(backup / LAST_NAME)


def latest_daily(backup: Path) -> tuple[str, float] | None:
    """(name, seconds since it was made) of the newest whole daily folder, by its stamp; None if there is none."""
    names = _daily(backup)[0]
    if not names:
        return None
    m = DAILY_RE.fullmatch(names[-1])
    assert m is not None
    made = calendar.timegm(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))  # the stamp is UTC
    return names[-1], max(0.0, time.time() - made)


def uploads_copy(backup: Path) -> tuple[str, float] | bool | None:
    """For the status: (name, seconds since it was made) of the newest uploads archive of the database of NOW; False: there is none; None: that cannot be known. One of another database holds the
    files of that one, so it is never named here."""
    ours, copies = _born_now(backup), _uploads_births(backup)
    names = [name for name, birth in copies if ours and birth == ours]
    try:
        made = calendar.timegm(time.strptime(names[-1][8:23], "%Y%m%d-%H%M%S"))
        return names[-1], max(0.0, time.time() - made)
    except (IndexError, ValueError):
        return False if not copies or (ours and all(birth for _, birth in copies)) else None


# ---------------------------------------------------------------------------------------------------- for the launcher
def answer(words: list[str]) -> dict[str, Any]:
    """`look DATABASE`: its schema (None: no database yet). `archive XS VERSION COMMIT INSTALL`: the archive before a migration, and the name of its proof.
    `said` is what there is to tell, `refused` a sentence, `error` only the kind of anything else: its text can hold a path."""
    said = io.StringIO()
    try:
        with contextlib.redirect_stdout(said):
            if words[0] == "look":
                found: dict[str, Any] = {"have": user_version(Path(words[1]))}
            else:
                xs, version, commit, install_id = Path(words[1]), *words[2:]
                drop_old_proofs(xs / "backup")
                found = {"proof": write_proof(*make_archive(xs, version=version, commit=commit, install_id=install_id, whole=False)).name}
    except BackupFailed as exc:
        found = {"refused": str(exc)}
    except Exception as exc:  # noqa: BLE001
        found = {"error": type(exc).__name__}
    return {**found, "said": said.getvalue().splitlines()}


def _end_with_the_launcher() -> None:
    """Standard input is a pipe that only the launcher holds: it ends when the launcher does, also when that one was killed. Nothing may go on writing then."""
    try:
        os.read(0, 1)
    finally:
        os._exit(1)


if __name__ == "__main__":
    threading.Thread(target=_end_with_the_launcher, daemon=True).start()
    print(json.dumps(answer(sys.argv[1:])), flush=True)
