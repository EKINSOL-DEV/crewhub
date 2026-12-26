"""CL-536 slice 5: put a backup back (`crewhub service restore <file>`, and the update's recovery). Standard library only.

NOTHING OF YOURS IS DELETED (only a copy this run made itself, when it could not be put in place). What a restore replaces (the database, its -journal, -wal and -shm, the uploads folder) is MOVED to `XS/backup/replaced-<UTC>/` (0700, kept, never
removed by this program). Every file operation goes through `fs` (the `service_fs` interface: directory descriptors, no link followed anywhere on a path, the
source's too; moves only by `rename`, never over an existing name) and every database question through `db`; every change is made DURABLE with the helpers of
`service_fs` (the file and its parent folder; a new folder and its parent) before the next step depends on it.

THE SOURCE is checked BEFORE anything moves, whichever of the three shapes it is (one restore road for all of them):
- a snapshot FOLDER (`state-<date>-<time>-daily`, or prod's `state-<date>-<time>-manual-pre-<sha>`): `crewhub.db` and a `SHA256SUMS` in `sha256sum` format; every
  file the sums list must match and `crewhub.db` must be listed;
- the pre-migration ARCHIVE `crewhub-backup-<version>-<time>.tar` (`crewhub.db`, `uploads.tar`, `BACKUP.json`): the sizes and digests of the parts as BACKUP.json says;
- an UPLOADS archive `uploads-<date>-<time>.tar` with its `.sha256` beside it: restores the uploads only.
A database whose schema is NEWER than the installed release knows is refused (an older program must never meet a newer database).

THE BYTES THAT WERE VERIFIED ARE THE BYTES THAT ARE APPLIED: the source is never opened a second time by name for the data. It is COPIED (or extracted) into a private
staging file while it is hashed, the hash must be the verified one, and THAT file is checked (integrity, schema) and then renamed into place.

RESUMABLE. A run can be cut at any point (the power-cut test does). The intermediate names and what the NEXT run does with each:
- `replaced-<UTC>[-n]/`: a fresh folder every run (a name that exists gets a new suffix); a half-filled one from a cut run is kept as it is, it holds originals;
- `state/crewhub.db.restoring` and `uploads.restoring/` (the staging copies): found by the next run, they are MOVED aside (`stale-...` in its own `replaced-` folder), never
  trusted and never deleted; the next run makes new ones from the source;
- the database moved aside but the new one not yet placed: the next run sees no `crewhub.db`, makes the staging copy again and places it; the originals are in the
  earlier `replaced-` folder.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import tarfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import service_backup
import service_fs

DB, UPLOADS, META = "crewhub.db", "uploads.tar", "BACKUP.json"
MOUNTS = Path("/proc/self/mountinfo")
RESTORE_STEPS = ("restore-aside-made", "restore-new-written", "restore-db-moved", "restore-db-placed", "restore-uploads-moved", "restore-uploads-placed")


class RestoreRefused(RuntimeError):
    """The restore cannot go on; the message is one sentence. Nothing was moved when this is raised before `apply`."""


MOUNTED = "a disk is mounted at the uploads folder, and a restore cannot move that: nothing was replaced"


class UploadsMounted(RestoreRefused):
    """A disk is mounted at the uploads folder, so that cannot be moved: everything stands where it stood."""


@dataclass
class Source:
    kind: str  # "folder", "archive" or "uploads"
    path: Path
    schema: int | None
    has_db: bool
    has_uploads: bool
    db_sha: str | None = None
    uploads_sha: str | None = None
    files: set[str] = field(default_factory=set)  # the uploaded files in it, by the name a database gives them


def _parse_sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._-]{1,100})", line)
        if not m or m.group(2) in out:
            raise RestoreRefused("SHA256SUMS is malformed")
        out[m.group(2)] = m.group(1)
    return out


def _read(fs, path: Path, limit: int = 1 << 20) -> bytes:  # noqa: ANN001
    try:
        return fs.read_bytes(path, limit)
    except (service_fs.UnsafePath, OSError):
        raise RestoreRefused(f"{path.name} is missing, is a link, or cannot be read") from None


NEWER_SCHEMA = "the backup's database is at schema {schema} but the installed release only knows {known}: an older program never meets a newer database"


def inspect_source(fs, db, path: Path, known_schema: int) -> Source:  # noqa: ANN001
    """Verify the source completely (every component of the path without a link, digests, readability) WITHOUT changing anything."""
    try:
        is_folder = fs.is_dir(path)
    except service_fs.UnsafePath:
        raise RestoreRefused("a link stands on the path of the backup: give the real folder or file") from None
    if is_folder:
        sums = _parse_sums(_read(fs, path / "SHA256SUMS").decode("utf-8", "replace"))
        if DB not in sums:
            raise RestoreRefused("SHA256SUMS does not list crewhub.db")
        for name, digest in sums.items():
            try:
                if fs.sha256(path / name) != digest:
                    raise RestoreRefused(f"{name} does not match the SHA256SUMS")
            except (service_fs.UnsafePath, OSError):
                raise RestoreRefused(f"{name} is missing, is a link, or cannot be read") from None
        schema = db.schema(path / DB)
        if schema is None:
            raise RestoreRefused("the database in the backup cannot be read")
        if schema > known_schema:
            raise RestoreRefused(NEWER_SCHEMA.format(schema=schema, known=known_schema))
        return Source("folder", path, schema, True, False, db_sha=sums[DB])
    if re.fullmatch(r"uploads-\d{8}-\d{6}\.tar", path.name):
        sums = _parse_sums(_read(fs, Path(str(path) + ".sha256")).decode("utf-8", "replace"))
        if path.name not in sums or fs.sha256(path) != sums[path.name]:
            raise RestoreRefused("the uploads archive does not match its .sha256")
        files = _check_uploads(fs, path, None)
        return Source("uploads", path, None, False, True, uploads_sha=sums[path.name], files=files)
    if path.name.startswith("crewhub-backup-") and path.name.endswith(".tar"):
        try:
            with fs.open_read(path) as handle, tarfile.open(fileobj=handle, mode="r:") as tar:
                listed = tar.getmembers()
                members = {m.name: m for m in listed}  # a name twice: the last one, as before; judged at the END (CL-696)
                if set(members) != {DB, UPLOADS, META} or not all(m.isfile() for m in members.values()):
                    raise RestoreRefused("the archive does not hold exactly its three plain parts")
                try:
                    meta = service_backup.read_meta(tar, members[META])  # CL-696: the cap is refused by name (65536 bytes were read and parsed)
                except service_backup.MetaRefused as exc:
                    raise RestoreRefused(str(exc)) from None
                for name in (DB, UPLOADS):
                    digest, size = hashlib.sha256(), 0
                    source = tar.extractfile(members[name])
                    while chunk := source.read(1 << 20):  # type: ignore[union-attr]
                        digest.update(chunk)
                        size += len(chunk)
                    if (digest.hexdigest(), size) != (meta["parts"][name]["sha256"], meta["parts"][name]["size"]):
                        raise RestoreRefused(f"{name} in the archive does not match BACKUP.json")
                schema = int(meta["user_version"])
                db_sha, up_sha = meta["parts"][DB]["sha256"], meta["parts"][UPLOADS]["sha256"]
        except (tarfile.TarError, service_fs.UnsafePath, OSError, ValueError, KeyError, TypeError):
            raise RestoreRefused("the archive cannot be read as a backup of this program") from None
        if schema > known_schema:
            raise RestoreRefused(NEWER_SCHEMA.format(schema=schema, known=known_schema))
        files = _check_uploads(fs, path, UPLOADS)  # CL-650: the names inside uploads.tar are judged NOW, before apply moves the database aside
        # CL-696: the NEW refusals come LAST, after every older check has passed, so an archive refused before keeps its sentence; this is inspection only,
        # nothing was staged, moved or written. The archive's shape first (exactly three members, none with a link name), then what its BACKUP.json says.
        if len(listed) != 3 or any(m.linkname for m in listed):
            raise RestoreRefused("the archive does not hold exactly its three plain parts")
        if not service_backup.meta_is_this_format(meta):
            raise RestoreRefused(service_backup.META_NOT_SCHEMA_1)
        return Source("archive", path, schema, True, True, db_sha=db_sha, uploads_sha=up_sha, files=files)
    raise RestoreRefused("this is not a snapshot folder, a crewhub-backup-*.tar archive or an uploads-*.tar archive")


def _check_uploads(fs, tar_path: Path, inner: str | None) -> set[str]:  # noqa: ANN001
    try:
        with fs.open_read(tar_path) as handle, tarfile.open(fileobj=handle, mode="r:") as outer:
            if inner is None:
                return _check_members(outer)
            with tarfile.open(fileobj=outer.extractfile(inner), mode="r:") as tar:
                return _check_members(tar)
    except (tarfile.TarError, OSError, KeyError, ValueError):  # KeyError/ValueError: no `uploads.tar` member, or one that is not a plain file
        raise RestoreRefused("the uploads archive cannot be read") from None


def _check_members(tar: tarfile.TarFile) -> set[str]:
    """Judges every name; returns the files by the name a database gives them. One that is set aside (`.aside/<day>/`) counts: crewhub puts it back itself."""
    files = set()
    for m in tar:
        if not (m.isfile() or m.isdir()) or not service_backup.member_name_ok(m.name):
            raise RestoreRefused("the uploads archive holds a member that is not a plain file or folder with a safe name")
        if m.isfile():
            files.add(re.sub(r"^(intake/)?\.aside/[^/]+/", r"\1", Path(m.name).as_posix()))
    return files


UNCOUNTED = "It could not be checked whether uploaded files will be missing after this restore."


def files_line(fs, db, xs: Path, src: Source) -> str | None:  # noqa: ANN001
    """What a person reads before the word is typed when uploaded files will be missing after this restore; None when all are there. It never stops a restore: what goes wrong gives a fixed line."""
    try:
        if src.kind == "folder":
            known = db.known_files(src.path / DB)
            have = _in_folder(fs, xs / "uploads", known)
        else:
            known = db.known_files(xs / "state" / DB) if src.kind == "uploads" else _known_in_archive(fs, db, xs, src)
            have = len(known & src.files)
    except Exception:  # noqa: BLE001
        return UNCOUNTED
    if have == len(known):
        return None
    of = f"{have} of the {len(known)} uploaded file{'' if len(known) == 1 else 's'} that"
    if src.kind == "folder":
        return f"This backup holds only the database, no uploaded files. The uploads folder here stays as it is: it has {of} the database in this backup knows."
    return f"This backup holds {of} {'its database' if src.has_db else 'the database here'} knows."


def _in_folder(fs, uploads: Path, known: set[str]) -> int:  # noqa: ANN001
    """How many of these are in the uploads folder (it may be a link to another disk), or set aside in it."""
    root = Path(os.path.normpath(uploads.parent / (fs.readlink(uploads) or uploads)))
    n = 0
    for part in ("", "intake/"):
        aside = root / part / ".aside"
        places = [root / part, *(aside / day for day in (fs.listdir(aside) if fs.is_dir(aside) else []))]
        keys = [key[len(part) :] for key in known if key.startswith("intake/") == bool(part)]
        n += sum(any(fs.exists(place / key) for place in places) for key in keys)
    return n


def _known_in_archive(fs, db, xs: Path, src: Source) -> set[str]:  # noqa: ANN001
    """The database can only be asked as a file: a copy in a folder of its own, which this run makes and removes again."""
    work = xs / "backup" / f".work-{secrets.token_hex(8)}"
    fs.mkdir(work, 0o700)
    try:
        _stage_db(fs, src, work / DB)
        return db.known_files(work / DB)
    finally:
        fs.rmtree(work)


def _stage_db(fs, src: Source, dest: Path) -> str:  # noqa: ANN001
    """The database bytes into the NEW file `dest` while hashing; returns the sha256 of what was written."""
    if src.kind == "folder":
        return fs.copy(src.path / DB, dest)
    digest = hashlib.sha256()
    with fs.open_read(src.path) as handle, tarfile.open(fileobj=handle, mode="r:") as tar, fs.create(dest, 0o600) as out:
        source = tar.extractfile(DB)
        while chunk := source.read(1 << 20):  # type: ignore[union-attr]
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def _stage_uploads_tar(fs, src: Source, dest: Path) -> str:  # noqa: ANN001
    """The uploads tar (the uploads archive itself, or the `uploads.tar` inside a backup archive) into the NEW private file `dest` while hashing; returns the sha256 of what was written."""
    if src.kind == "uploads":
        return fs.copy(src.path, dest)
    digest = hashlib.sha256()
    with fs.open_read(src.path) as handle, tarfile.open(fileobj=handle, mode="r:") as tar, fs.create(dest, 0o600) as out:
        source = tar.extractfile(UPLOADS)
        while chunk := source.read(1 << 20):  # type: ignore[union-attr]
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def _stage_uploads(fs, staged_tar: Path, dest: Path) -> list[Path]:  # noqa: ANN001
    """The uploads from the STAGED copy (never from the source again) into the NEW folder `dest`; returns every file and folder made (to be made durable). Plain files and folders with safe names only."""
    made: list[Path] = [dest]
    fs.mkdir(dest, 0o700)
    with fs.open_read(staged_tar) as handle, tarfile.open(fileobj=handle, mode="r:") as inner:
        for m in inner:
            if not (m.isfile() or m.isdir()) or not service_backup.member_name_ok(m.name):
                raise RestoreRefused("the uploads archive holds a member that is not a plain file or folder with a safe name")
            target = dest / m.name.rstrip("/")
            if m.isdir():
                if not fs.exists(target):
                    fs.mkdir(target, 0o700)
                    made.append(target)
                continue
            with fs.create(target, 0o600) as out:
                source = inner.extractfile(m)
                while chunk := source.read(1 << 20):  # type: ignore[union-attr]
                    out.write(chunk)
            made.append(target)
    return made


# CL-725: the key files of this computer that a restored database does not know. The service makes its keys at its first start, in the database it has then; a
# restore puts ANOTHER database in its place (a backup of another install), which holds other keys, often under the same names (the old Mac road registered the
# lead, builder, postman, team-probe and the host label too). So the check is never by name: for each key FILE NAME in the keys folder (a listing; no key file is
# ever opened), the REPLACED database's live digests for that name are looked up in the RESTORED database, inside read-only queries (`db.keys_known`); the host
# key by the id in `host.id` (a non-secret file the enrolment wrote). Only file NAMES are printed: never a key, a digest, a fingerprint or a path.
KEY_FILE_RE = re.compile(r"(agent|admin|host)-([a-z0-9][a-z0-9-]{0,63})\.key")
HOST_ID_RE = re.compile(r"hs_[0-9A-Za-z]{1,40}")
KEYS_DOC = 'docs/service.md, "Restoring"'


_HOST_LIVE = "SELECT 1 FROM {db}.hosts h WHERE h.id = ? AND EXISTS (SELECT 1 FROM {db}.host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)"


def keys_known_in(conn, items: list[tuple[str, str, str | None]]) -> dict[str, str]:  # noqa: ANN001
    """On ONE connection where `main` is the RESTORED database and `old` the REPLACED one: for each (file name, scope, agent name or host id), `known` (the
    restored database holds a live key with a digest the replaced one held live for that name, or the host id with a live key), `unknown` (the replaced database
    knew it, the restored one does not) or `unknown_before` (the replaced database did not know it either). The digests are compared INSIDE the query: none is
    ever selected into Python."""
    words: dict[str, str] = {}
    for filename, scope, name in items:
        if scope == "host":
            before = name is not None and conn.execute(_HOST_LIVE.format(db="old"), (name,)).fetchone() is not None
            now = before and conn.execute(_HOST_LIVE.format(db="main"), (name,)).fetchone() is not None
        else:
            before = conn.execute("SELECT 1 FROM old.agent_keys WHERE agent_id = ? AND scope = ? AND revoked_at IS NULL", (name, scope)).fetchone() is not None
            now = before and conn.execute(
                "SELECT 1 FROM old.agent_keys o JOIN main.agent_keys n ON n.digest = o.digest AND n.agent_id = o.agent_id AND n.scope = o.scope"
                " WHERE o.agent_id = ? AND o.scope = ? AND o.revoked_at IS NULL AND n.revoked_at IS NULL",
                (name, scope),
            ).fetchone() is not None
        words[filename] = "known" if now else "unknown" if before else "unknown_before"
    return words


def _host_id(fs, secrets: Path) -> str | None:  # noqa: ANN001
    """The host id in `host.id` (its first line), or None. Not a key file: the id and `label=`."""
    try:
        first = fs.read_bytes(secrets / "host.id", 256)[:256].decode("ascii", "replace").split("\n", 1)[0].strip()
    except (service_fs.UnsafePath, OSError):
        return None
    return first if HOST_ID_RE.fullmatch(first) else None


NOT_LISTED = f"keys: the keys folder of this computer could not be listed: stop and ask before you start the service ({KEYS_DOC})"


def _not_compared(names: list[str]) -> str:
    return f"keys: these key files of this computer could not be compared with the restored database: {', '.join(names)}. Stop and ask before you start the service ({KEYS_DOC})"


def key_lines(fs, db, secrets: Path, replaced_db: Path, restored_db: Path) -> list[str]:  # noqa: ANN001
    """The lines a restore prints about this computer's key files (none when the restored database knows every one). Names only. It NEVER raises: the restore is
    applied when this runs, so whatever goes wrong here (an expected or an unexpected error) gives a fixed line, never the exception's text, and the command goes on
    exactly as without it."""
    try:
        names = [n for n in fs.listdir(secrets) if KEY_FILE_RE.fullmatch(n)]
    except FileNotFoundError:
        return []  # no keys folder: no key file to judge
    except Exception:  # noqa: BLE001 - any failure of the listing: the fixed line, without names
        return [NOT_LISTED]
    if not names:
        return []
    try:
        return _compared(fs, db, secrets, replaced_db, restored_db, names)
    except Exception:  # noqa: BLE001 - any failure of the comparison: the fixed line with the names it has
        return [_not_compared(names)]


def _compared(fs, db, secrets: Path, replaced_db: Path, restored_db: Path, names: list[str]) -> list[str]:  # noqa: ANN001
    items = []
    host_id = _host_id(fs, secrets)
    for filename in names:
        match = KEY_FILE_RE.fullmatch(filename)
        assert match is not None
        scope, name = match.group(1), match.group(2)
        items.append((filename, scope, host_id if scope == "host" else name))
    words = db.keys_known(replaced_db, restored_db, items) if fs.exists(replaced_db) else {f: "unknown_before" for f, _s, _n in items}
    if words is None:
        return [_not_compared(names)]
    unknown = [f for f in names if words.get(f) == "unknown"]
    before = [f for f in names if words.get(f) == "unknown_before"]
    lines = []
    if unknown:
        lines.append(f"keys: the restored database does not know these key files of this computer: {', '.join(unknown)}. Stop and ask before you start the service; remove nothing ({KEYS_DOC})")
    if before:
        lines.append(f"keys: these key files were not known to the database before the restore either: {', '.join(before)}. Stop and ask before you start the service; remove nothing ({KEYS_DOC})")
    return lines


def mounted_at(place: Path) -> bool:
    """Whether a disk is mounted exactly there, by the list of Linux. The device number does not tell: a btrfs subvolume has one of its own and can be moved. No list (a Mac): the move is
    tried, and `_mounted` judges it."""
    try:
        points = {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]) for line in MOUNTS.read_text(encoding="latin-1").splitlines() if line.count(" ") > 4}
        return os.fsencode(os.path.realpath(place.parent) + "/" + place.name).decode("latin-1") in points
    except OSError:
        return False


def _mounted(fs, xs: Path, error: Exception) -> bool:  # noqa: ANN001
    """Whether the uploads folder could not be moved because a disk is mounted there."""
    code = getattr(error, "errno", None)
    if code != errno.EXDEV:
        return code == errno.EBUSY
    own, there, backup = (getattr(fs.lstat(path), "dev", None) for path in (xs, xs / "uploads", xs / "backup"))
    return there != own == backup


def apply(fs, db, xs: Path, src: Source, *, now: float | None = None, checkpoint: Callable[[str], None] = lambda _n: None, staged: Callable[[], None] = lambda: None) -> Path:  # noqa: ANN001
    """Do the restore (see the module docstring). Returns the `replaced-<UTC>` folder that now holds everything that was replaced. `staged` is called once everything new is on this
    disk and verified, before the first live file moves: what must only happen when the backup fits."""
    backup, state, uploads = xs / "backup", xs / "state", xs / "uploads"
    if src.has_uploads and (target := fs.readlink(uploads)):  # a link is never moved
        raise RestoreRefused(f"the uploads folder is a link to {target}, and a restore cannot move that: nothing was replaced")
    if src.has_uploads and mounted_at(uploads):  # before the copy: each try would leave a whole one on this disk
        raise UploadsMounted(MOUNTED)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    aside, n = backup / f"replaced-{stamp}", 0
    while fs.exists(aside):
        n += 1
        aside = backup / f"replaced-{stamp}-{n}"
    service_fs.d_mkdir(fs, aside)
    service_fs.d_create(fs, aside / "RESTORED-FROM", f"restored from {src.path.name} ({src.kind}) at {stamp}; what it replaced is in this folder\n".encode())
    checkpoint("restore-aside-made")
    for stale_dir, stale in ((state, "crewhub.db.restoring"), (xs, "uploads.restoring"), (xs, "uploads.tar.restoring")):  # left by a cut run: moved aside, never trusted, never deleted
        if fs.exists(stale_dir / stale):
            service_fs.d_move(fs, stale_dir / stale, aside / f"stale-{stale}")
    # CL-650, THE INVARIANT: nothing live moves until EVERYTHING new is staged and verified. Both the database and the uploads are staged first (hashed while copied, checked, the uploads
    # extracted), and only then is the first live file moved. A damaged or hand-made source (a duplicate name, a name that is a file and a folder, a source that changed since the
    # inspection) is refused here, with nothing replaced; the staged leftovers are moved aside, never deleted.
    new_db = state / "crewhub.db.restoring"
    new_tar, new_up = xs / "uploads.tar.restoring", xs / "uploads.restoring"
    made: list[Path] = []
    if src.has_db:
        try:
            sha = _stage_db(fs, src, new_db)
        except (tarfile.TarError, service_fs.UnsafePath, OSError, KeyError):
            raise RestoreRefused("the backup could not be read while it was applied") from None
        fs.fsync_file(new_db)
        fs.fsync_dir(state)
        if sha != src.db_sha or db.schema(new_db) != src.schema or not db.integrity_ok(new_db):
            service_fs.d_move(fs, new_db, aside / "failed-restore.db")
            raise RestoreRefused("the bytes applied are not the bytes that were verified, or fail the database's own check: they are moved aside and nothing was replaced")
    if src.has_uploads:
        try:
            sha = _stage_uploads_tar(fs, src, new_tar)  # the bytes that were verified: copied once into a private file while hashed
            fs.fsync_file(new_tar)
            fs.fsync_dir(xs)
            if sha != src.uploads_sha:
                raise RestoreRefused("the uploads applied are not the bytes that were verified: they are moved aside and nothing was replaced")
            made = _stage_uploads(fs, new_tar, new_up)  # and THAT copy is what is extracted
        except (RestoreRefused, tarfile.TarError, service_fs.UnsafePath, OSError, KeyError) as exc:
            for left, name in ((new_tar, "failed-uploads.tar"), (new_up, "failed-uploads"), (new_db, "unused-restore.db")):  # the database staged above is good, but nothing is replaced: it goes aside too
                if fs.exists(left):
                    service_fs.d_move(fs, left, aside / name)
            if isinstance(exc, RestoreRefused):
                raise
            raise RestoreRefused("the uploads could not be read while they were applied") from None
        for item in made:
            service_fs.d_sync(fs, item)
    moved: list[tuple[Path, Path]] = []

    def move(old: Path, new: Path) -> None:
        moved.append((old, new))
        service_fs.d_move(fs, old, new)

    staged()
    try:
        _replace(fs, src, state, uploads, aside, (new_db, new_up), move, checkpoint)
    except (OSError, service_fs.UnsafePath) as exc:  # one that cannot be moved: all of them go back, never the one without the other
        for old, new in reversed(moved):
            if fs.exists(new) and not fs.exists(old):
                service_fs.d_move(fs, new, old)
        _clear(fs, (new_db, new_tar, new_up), aside)
        if moved and moved[-1][0] == uploads and _mounted(fs, xs, exc):
            raise UploadsMounted(MOUNTED) from None
        raise RestoreRefused("a file or folder could not be moved, so everything stands where it stood: nothing was replaced") from None
    if src.has_uploads:
        service_fs.d_move(fs, new_tar, aside / "uploads-source.tar")  # the staged copy is kept with the rest, never deleted
    return aside


def _clear(fs, made: tuple[Path, ...], aside: Path) -> None:  # noqa: ANN001
    """Every original is back: the copies THIS run made go away, or each try would leave a whole one. What an earlier run left was moved into `aside`, and then that folder stays."""
    try:
        for path in made:
            if fs.is_dir(path):
                fs.rmtree(path)
            elif fs.exists(path):
                service_fs.d_unlink(fs, path)
        if fs.listdir(aside) == ["RESTORED-FROM"]:
            service_fs.d_unlink(fs, aside / "RESTORED-FROM")
            fs.rmdir(aside)
            fs.fsync_dir(aside.parent)
    except (OSError, service_fs.UnsafePath):
        pass  # the refusal is what the person has to read; the next run moves a leftover aside


def _replace(fs, src: Source, state: Path, uploads: Path, aside: Path, new: tuple[Path, Path], move: Callable[[Path, Path], None], checkpoint: Callable[[str], None]) -> None:  # noqa: ANN001
    new_db, new_up = new
    if src.has_db:
        checkpoint("restore-new-written")  # every new part is staged and verified; nothing live has moved yet
        for name in (DB, DB + "-journal", DB + "-wal", DB + "-shm"):  # CL-962: an old -journal damages the one that comes
            if fs.exists(state / name):
                move(state / name, aside / name)
        checkpoint("restore-db-moved")
        move(new_db, state / DB)
        checkpoint("restore-db-placed")
    if src.has_uploads:
        if fs.exists(uploads):
            move(uploads, aside / "uploads")
        checkpoint("restore-uploads-moved")
        move(new_up, uploads)
        checkpoint("restore-uploads-placed")
