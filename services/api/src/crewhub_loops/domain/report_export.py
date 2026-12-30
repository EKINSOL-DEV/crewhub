"""CL-498 S9: the export of a project's reports: ONE zip, written ENTRY BY ENTRY to a temporary
file.

Layout (format `crewhub-reports`, version 1): `manifest.json`; per report
`reports/<n>/report.json`, one `reports/<n>/comments/<comment id>.json` per comment and one
`reports/<n>/revisions/<revision id>.json` per earlier version; and `images/<attachment
id>.<ext>`. Every JSON entry is made from the STORED text as it is (the rich envelope is
embedded as stored: no parse, no re-indent) and is written to the zip before the next row is
read: nothing accumulates across reports, so the memory of an export is one page of rows,
whatever the size of the project. The temporary file lives in the uploads store's own temp
folder and is bounded by the preflight; the route streams it out and removes it. At most ONE
export runs at a time per install.

Who may ask is who may read the reports (`require_member`; builder and reader keys have no route
to it). What goes in: every report of the project that is not deleted (the archived ones too,
marked by `archivedAt`), its comments that are not deleted, its edit history (the previous
values) and the files bound to the report or to a live comment. A deleted report or comment is
NOT exported. Over a cap (`MAX_REPORTS`, `MAX_ROWS`, `MAX_ZIP_BYTES` of text and files together,
counted by SQL BEFORE anything is read) the answer is a 413, never a truncated archive. Names
inside the zip are made from ids and numbers only."""

import json
import logging
import os
import secrets
import shutil
import sqlite3
import stat
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project
from crewhub_loops.fault_record import outside
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from crewhub_loops.uploads import store

log = logging.getLogger(__name__)

FORMAT = "crewhub-reports"
VERSION = 1
MAX_REPORTS = 5000
MAX_ROWS = 50_000  # comments, and edit revisions, in one export
MAX_ZIP_BYTES = 50 * 1024 * 1024  # the text of the JSON and the files together, in bytes
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}


def _member(reader: Reader, project_id: str, principal: Principal) -> None:
    """The export rule: a project's reports are exported by a person (every signed-in person is a
    member), or by an agent that is a member of the project, its lead or an operator
    (`write_boundary.judge`, the one rule), WHATEVER the mode of the write boundary is.
    Anyone else gets the answer for a missing project."""
    if principal.kind != "agent":
        return
    from crewhub_loops.auth.write_boundary import (
        judge,  # noqa: PLC0415 - the auth layer imports the domain
    )

    if not judge(reader, principal, project_id, None, comment_only=False).allowed:
        raise ApiError("not_found", "Project not found")


# One definition of "the files of a live report": its own files and those of its LIVE comments,
# never of a deleted report or comment (the attachment read answers 404 for those too). Used by
# the preflight and by the load.
_FILES_FROM = (
    "FROM attachments a JOIN reports r ON r.id = a.report_id"
    " LEFT JOIN report_comments c ON c.id = a.report_comment_id"
    " WHERE r.project_id = ? AND r.deleted_at IS NULL AND a.deleted_at IS NULL"
    " AND (a.report_comment_id IS NULL OR c.deleted_at IS NULL)"
)


def _too_many() -> ApiError:
    return ApiError(
        "payload_too_large",
        "Too many reports, comments or earlier versions for one export: remove some first",
        status=413,
    )


def _too_big() -> ApiError:
    return ApiError(
        "payload_too_large",
        "The text and the files are over the size of one export: remove some first",
        status=413,
    )


# THE RULE OF THE CAPS: the preflight is an EARLY refusal for the clear cases, an ESTIMATE of
# what an export will write, so that a project far over the cap is refused before anything is
# read. It is not an upper bound and does not try to be (a worst-case 6x for every string would
# refuse honest exports far below the cap). The HARD bound is the running check while writing
# (`check()` in `build_to_file`): it counts the bytes really written and the rows really read
# against the same caps, and over a cap it stops, deletes the file, releases the lease and
# refuses with the same sentence.
# The estimate: the stored rich envelope is embedded as stored (counted once); the plain text
# fields are JSON-escaped on the way out (counted `ESCAPING` times); every entry has keys and
# metadata (`OVERHEAD` bytes); an attachment's entry is its real filename length (x `ESCAPING`)
# plus `OVERHEAD`.
ESCAPING = 2
OVERHEAD = 600


def _preflight(reader: Reader, project_id: str) -> None:
    """Count BEFORE anything is loaded: rows (each kind against its own cap, as the writing
    counts them)
    and the bytes an export would write, text and files together; over a cap is a 413."""

    def one(sql: str) -> sqlite3.Row:
        found = reader.query_one(sql, (project_id,))
        assert found is not None
        return found

    def size(columns: str) -> str:
        return " + ".join(f"COALESCE(length(CAST({c} AS BLOB)), 0)" for c in columns.split(","))

    def estimate(raw: str, plain: str) -> str:
        return f"COALESCE(sum({size(raw)} + {ESCAPING} * ({size(plain)}) + {OVERHEAD}), 0)"

    reports = one(
        f"SELECT count(*) AS n, {estimate('body_json', 'title,summary,body_text')} AS b"  # noqa: S608
        " FROM reports WHERE project_id = ? AND deleted_at IS NULL"
    )
    comments = one(
        f"SELECT count(*) AS n, {estimate('c.body_json', 'c.body_text')} AS b"  # noqa: S608
        " FROM report_comments c JOIN reports r ON r.id = c.report_id"
        " WHERE r.project_id = ? AND r.deleted_at IS NULL AND c.deleted_at IS NULL"
    )
    revisions = one(
        f"SELECT count(*) AS n, {estimate('v.body_json', 'v.title,v.summary,v.body_text')} AS b"  # noqa: S608
        " FROM report_revisions v JOIN reports r ON r.id = v.report_id"
        " WHERE r.project_id = ? AND r.deleted_at IS NULL"
    )
    files = one(
        "SELECT count(*) AS n,"  # noqa: S608
        f" COALESCE(sum(a.size + {ESCAPING} * length(CAST(a.filename AS BLOB)) + {OVERHEAD}),"
        " 0) AS b"
        f" {_FILES_FROM}"
    )
    if (
        int(reports["n"]) > MAX_REPORTS
        or int(comments["n"]) > MAX_ROWS
        or int(revisions["n"]) > MAX_ROWS
    ):
        raise _too_many()
    total = int(reports["b"]) + int(comments["b"]) + int(revisions["b"]) + int(files["b"])
    if total > MAX_ZIP_BYTES:
        raise _too_big()


LEASE_KEY = "report_export_lease"
LEASE_SECONDS = 600  # a request that dies while building holds the lease for this long at most


def _lease_of(row: Any) -> Any:
    """The lease a `meta` row holds ({holder, until}), or None (no row, or not JSON)."""
    try:
        return json.loads(str(row["value"])) if row is not None else None
    except ValueError:
        return None


def acquire(db: Database, now: datetime | None = None) -> str:
    """The install's ONE export at a time: a lease row in `meta` ({holder, until}), taken by
    compare-and-swap inside one write transaction and held ONLY while the zip is built (the
    streaming does not hold it). A lease that expired is taken over. Returns the holder token;
    a second export gets 429."""
    moment = now or utcnow()
    holder = secrets.token_hex(8)
    with db.write() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (LEASE_KEY,)).fetchone()
        held = _lease_of(row)
        if isinstance(held, dict) and str(held.get("until", "")) > to_iso(moment):
            raise ApiError(
                "too_many_requests", "An export is running: try again in a minute", status=429
            )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (
                LEASE_KEY,
                json.dumps(
                    {"holder": holder, "until": to_iso(moment + timedelta(seconds=LEASE_SECONDS))}
                ),
                to_iso(moment),
            ),
        )
    return holder


def release(db: Database, holder: str) -> None:
    """Give the lease back (only our own: one that expired and was taken over stays the other's)."""
    with db.write() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (LEASE_KEY,)).fetchone()
        held = _lease_of(row)
        if not isinstance(held, dict) or held.get("holder") == holder:
            conn.execute("DELETE FROM meta WHERE key = ?", (LEASE_KEY,))


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _raw(stored: str | None) -> str:
    """A stored JSON text, as it is (the column holds valid JSON by its CHECK), or `null`."""
    return "null" if stored is None else str(stored)


def require_member(reader: Reader, slug: str, principal: Principal) -> None:
    """The route asks this first, and `build_to_file` asks again (nobody can skip it)."""
    _member(reader, str(get_project(reader, slug)["id"]), principal)


class _People:
    """Authors by id, looked up once each (the people of one project are few)."""

    def __init__(self, reader: Reader) -> None:
        self._reader = reader
        self._known: dict[str, str] = {}

    def of(self, ident: str) -> str:
        if ident not in self._known:
            row = self._reader.query_one(
                "SELECT id, kind, display_name FROM principals WHERE id = ?", (ident,)
            )
            self._known[ident] = _j(
                None
                if row is None
                else {
                    "id": str(row["id"]),
                    "kind": str(row["kind"]),
                    "displayName": str(row["display_name"]),
                }
            )
        return self._known[ident]


def exports_dir(root: Path) -> Path:
    """Where the zips are made: a FOLDER of the store's temp folder, which `store.sweep_tmp` (the
    janitor) never touches (it removes files only). The export's own sweep cleans it."""
    return store.tmp_dir(root) / "exports"


# Flags that do not exist on every platform (Windows has none of them): absent = 0.
_DIR_FLAGS = sum(getattr(os, n, 0) for n in ("O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC"))
_FILE_FLAGS = sum(getattr(os, n, 0) for n in ("O_NOFOLLOW", "O_CLOEXEC", "O_BINARY"))


class _ExportsDir:
    """The checked exports folder. Where the platform has directory descriptors (`os.open`
    is in `os.supports_dir_fd`) every call goes through ONE open descriptor, so nothing can
    be swapped under it; where it has none (Windows) the same calls are path-based on the
    folder that was just checked (`lstat` + real path inside the store)."""

    def __init__(self, path: Path, fd: int | None) -> None:
        self.path = path
        self.fd = fd

    def names(self) -> list[str]:
        return os.listdir(self.fd if self.fd is not None else self.path)

    def lstat(self, name: str) -> os.stat_result:
        if self.fd is not None:
            return os.lstat(name, dir_fd=self.fd)
        return os.lstat(self.path / name)

    def unlink(self, name: str) -> None:
        outside()
        if self.fd is not None:
            os.unlink(name, dir_fd=self.fd)
        else:
            os.unlink(self.path / name)

    def create(self, name: str) -> int:
        """A NEW file (`O_EXCL`, 0600, never through a link)."""
        outside()
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | _FILE_FLAGS
        if self.fd is not None:
            return os.open(name, flags, 0o600, dir_fd=self.fd)
        return os.open(self.path / name, flags, 0o600)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)


def _open_exports_dir(root: Path, *, create: bool) -> _ExportsDir | None:
    """The exports folder, or None when it is not there and `create` is False. It is checked
    with `lstat` (a symlink, a non-folder or a folder of somebody else is refused), its real
    path must lie inside the store's real root, it is made 0700 inside the store when it is
    missing, and (with descriptors) opened with `O_DIRECTORY | O_NOFOLLOW`. Any refusal or
    OSError is one log line and the 503."""
    path = exports_dir(root)
    getuid = getattr(os, "getuid", None)  # not on Windows
    try:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            if not create:
                return None
            outside()
            store.ensure_root(root)
            os.mkdir(path, 0o700)
            info = os.lstat(path)
        inside = Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root))
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)
            or (getuid is not None and info.st_uid != getuid())
            or not inside
        ):
            raise PermissionError("a link, not a folder, not ours or outside the store")
        if os.open in os.supports_dir_fd:
            fd = os.open(path, os.O_RDONLY | _DIR_FLAGS)
            os.fchmod(fd, 0o700)
            return _ExportsDir(path, fd)
        return _ExportsDir(path, None)
    except OSError as err:
        log.warning("reports: the exports folder is not used (%s)", type(err).__name__)
        raise ApiError(
            "unavailable", "The export cannot be made on this server just now", status=503
        ) from err


def sweep_stale(db: Database, root: Path, *, older_than: float = 3600.0) -> int:
    """Remove zips of dead exports: REGULAR files of the exports folder older than `older_than`
    seconds, except the file of the export that holds the lease now (it is building). A
    finished file that is being sent is young; the response deletes it itself. Returns how
    many were removed."""
    row = db.query_one("SELECT value FROM meta WHERE key = ?", (LEASE_KEY,))
    held = _lease_of(row)
    holder = str(held.get("holder")) if isinstance(held, dict) else ""
    folder = _open_exports_dir(root, create=False)
    if folder is None:
        return 0
    removed = 0
    try:
        for name in folder.names():
            try:
                if holder and name.startswith(f"{holder}-"):
                    continue
                info = folder.lstat(name)
                if not stat.S_ISREG(info.st_mode):
                    continue  # a folder, a link or anything else is never touched
                if time.time() - info.st_mtime > older_than:
                    outside()
                    folder.unlink(name)
                    removed += 1
            except FileNotFoundError:
                continue
    finally:
        folder.close()
    return removed


def build_to_file(
    reader: Reader, slug: str, root: Path, principal: Principal, holder: str
) -> tuple[Path, int, int]:
    """Write the export of `slug` to a new file in `exports_dir` (named with the lease
    `holder`) and return (its
    path, how many reports it holds, its size). The caller sends it and removes it
    (`discard`); on a refusal or
    a failure nothing is left behind."""
    project = get_project(reader, slug)
    project_id = str(project["id"])
    _member(reader, project_id, principal)
    _preflight(reader, project_id)

    folder = _open_exports_dir(root, create=True)
    assert folder is not None
    name = f"{holder}-{secrets.token_hex(4)}.zip"
    path = folder.path / name
    try:
        fd = folder.create(name)
    finally:
        folder.close()
    spent = 0  # bytes of files copied
    text_bytes = 0  # bytes of JSON written
    written: set[str] = set()
    people = _People(reader)
    count = 0
    comments_n = 0
    revisions_n = 0
    try:
        with (
            os.fdopen(fd, "w+b") as handle,
            zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as zf,
        ):

            def check() -> None:
                """The running totals against the SAME caps as the preflight
                (each kind of row its own,
                the bytes WRITTEN): over a cap is stop, delete, refuse with the same sentence."""
                if count > MAX_REPORTS or comments_n > MAX_ROWS or revisions_n > MAX_ROWS:
                    raise _too_many()
                if text_bytes + spent > MAX_ZIP_BYTES:
                    raise _too_big()

            def put(name: str, text: str) -> None:
                nonlocal text_bytes
                data = text.encode("utf-8")
                text_bytes += len(data)
                check()
                zf.writestr(name, data)

            def file_entry(a: sqlite3.Row) -> str:
                """Copy one attachment into the zip in chunks; its JSON description."""
                nonlocal spent
                name: str | None = None
                opened = store.open_read(root, str(a["storage_key"]))
                if opened is not None:
                    fd2, size = opened
                    try:
                        spent += size
                        check()
                        name = f"images/{a['id']}.{_EXT.get(str(a['mime']), 'bin')}"
                        if name not in written:
                            outside()
                            with os.fdopen(fd2, "rb", closefd=False) as source:
                                with zf.open(name, "w", force_zip64=True) as target:
                                    shutil.copyfileobj(source, target, 65536)
                            written.add(name)
                    finally:
                        os.close(fd2)
                return _j(
                    {
                        "id": a["id"],
                        "filename": a["filename"],
                        "mime": a["mime"],
                        "size": a["size"],
                        "file": name,
                        "commentId": a["report_comment_id"],
                    }
                )

            put(
                "manifest.json",
                _j(
                    {
                        "format": FORMAT,
                        "version": VERSION,
                        "exportedAt": now_iso(),
                        "project": {"slug": project["slug"], "key": project["key"]},
                    }
                ),
            )
            after = 0
            while True:
                row = reader.query_one(
                    "SELECT * FROM reports WHERE project_id = ? AND deleted_at IS NULL"
                    " AND number > ? ORDER BY number LIMIT 1",
                    (project_id, after),
                )
                if row is None:
                    break
                after = int(row["number"])
                count += 1
                check()
                base = f"reports/{row['number']}"
                put(
                    f"{base}/report.json",
                    "{"
                    f'"number":{int(row["number"])},"title":{_j(row["title"])},'
                    f'"summary":{_j(row["summary"])},"source":{_j(row["source"])},'
                    f'"sourceRef":{_j(row["source_ref"])},"author":{people.of(str(row["author_id"]))},'
                    f'"version":{int(row["version"])},"createdAt":{_j(row["created_at"])},'
                    f'"editedAt":{_j(row["edited_at"])},"archivedAt":{_j(row["archived_at"])},'
                    f'"body":{_raw(row["body_json"])},"bodyText":{_j(row["body_text"])}'
                    "}",
                )
                last = 0
                # the files of the report and of its live comments: ONE row at a time, own entry
                while True:
                    a = reader.query_one(
                        f"SELECT a.rowid AS n, a.* {_FILES_FROM} AND r.id = ? AND a.rowid > ?"  # noqa: S608
                        " ORDER BY a.rowid LIMIT 1",
                        (project_id, row["id"], last),
                    )
                    if a is None:
                        break
                    last = int(a["n"])
                    put(f"{base}/attachments/{a['id']}.json", file_entry(a))
                last = 0
                while True:  # the live comments, one row at a time, each its own entry
                    c = reader.query_one(
                        "SELECT rowid AS n, * FROM report_comments WHERE report_id = ?"
                        " AND deleted_at IS NULL AND rowid > ? ORDER BY rowid LIMIT 1",
                        (row["id"], last),
                    )
                    if c is None:
                        break
                    last = int(c["n"])
                    comments_n += 1
                    put(
                        f"{base}/comments/{c['id']}.json",
                        "{"
                        f'"id":{_j(c["id"])},"parentId":{_j(c["parent_id"])},'
                        f'"rootId":{_j(c["root_id"])},"author":{people.of(str(c["author_id"]))},'
                        f'"createdAt":{_j(c["created_at"])},"editedAt":{_j(c["edited_at"])},'
                        f'"body":{_raw(c["body_json"])},"bodyText":{_j(c["body_text"])}'
                        "}",
                    )
                last = 0
                while True:  # the earlier versions, the same way
                    v = reader.query_one(
                        "SELECT * FROM report_revisions WHERE report_id = ? AND id > ?"
                        " ORDER BY id LIMIT 1",
                        (row["id"], last),
                    )
                    if v is None:
                        break
                    last = int(v["id"])
                    revisions_n += 1
                    put(
                        f"{base}/revisions/{v['id']}.json",
                        "{"
                        f'"version":{int(v["version"])},"actor":{people.of(str(v["actor_id"]))},'
                        f'"ts":{_j(v["ts"])},"title":{_j(v["title"])},"summary":{_j(v["summary"])},'
                        f'"body":{_raw(v["body_json"])},"bodyText":{_j(v["body_text"])}'
                        "}",
                    )
        return path, count, path.stat().st_size
    except BaseException:
        store.discard(path)
        raise


def discard(path: Path) -> None:
    store.discard(path)
