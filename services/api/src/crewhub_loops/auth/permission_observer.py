"""CL-865: the roles shadow, off the request path. One observer; it enforces and changes nothing.

For every real write request it records what today's guard did (from the response status), what the
catalogue says (`permission_check.decide`) and what the PROPOSED standard roles would say
(`permission_roles`). A difference between the guard and the catalogue is a finding.

The request only builds a small `Event` (attribute reads, no lookup, no regex, no database) and
calls `Observer.submit`, a `put_nowait` on a bounded in-memory queue: a full queue drops the event
and counts it, and nothing ever waits (`api/permission_observer_mw.py` is the one call site, after
the response is sent). ONE worker thread, started and stopped by the app's lifespan, judges the
event and writes it into its OWN file (`<state>/permission-observer.db`, its own connection). It
shares no queue, thread, lock, counter or file with the CL-315 write-boundary record.

The worker reads the main database ONLY through its own read-only connection (`mode=ro`,
`query_only`, 50 ms busy timeout), one narrow query at a time, never retried. The main database
runs in WAL mode (`db/connection.py`, `PRAGMA journal_mode = WAL`), where a reader never blocks the
writer; the reader refuses to open when the file is not in WAL mode, and then those cells are
`unknown`. A lookup that fails is `unknown`, never a refusal.

NOT observed: writes that do not come through a request (the postman, the watchdog, scheduled
runs, the `system` actor); an indirect transition shows only as the request that caused it.

NOT VERIFIED: the counts never claim to be verified (`VERIFIED`) while the parity test lists
cells it could not probe (`permission_check.ENFORCING` stays False exactly then).

the deploy lead must know: a new file in the data folder (with its `-wal` and `-shm`), not in the
backup's must-have list, safe to delete at any time (the counts start empty again); rows older than
30 days are removed once a day.
"""

from __future__ import annotations

import logging
import os
import queue
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check, permission_roles
from crewhub_loops.auth.deps import Principal
from crewhub_loops.ids import parse_ticket_ref

log = logging.getLogger(__name__)

FILE_NAME = "permission-observer.db"
QUEUE_MAX = 1000  # events waiting for the worker; a full queue drops and counts
KEY_CAP = 20_000  # rows of `counts`; above it the OLDEST day goes first
MISMATCH_CAP = 50  # the sample of findings
RETENTION_DAYS = 30
RETENTION_SECONDS = 24 * 60 * 60
FLUSH_SECONDS = 60  # the worker logs its drops at most this often
READ_TIMEOUT_MS = 50  # the worker's read of the main database

# never claimed while the parity test lists unprobed cells (ENFORCING is False then)
VERIFIED = permission_check.ENFORCING
NOTE = (
    "Not verified: the catalogue and the proposed roles are still typed by hand and the parity "
    "test lists cells it could not probe. Only writes that came through a request are observed: "
    "not the postman, the watchdog, scheduled runs or the system actor, and an indirect "
    "transition shows only as the request that caused it. Nothing here enforces anything."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS counts (
    day       TEXT NOT NULL,
    project   TEXT NOT NULL,
    actor     TEXT NOT NULL,
    kind      TEXT NOT NULL,
    action    TEXT NOT NULL,
    guard     TEXT NOT NULL,
    catalogue TEXT NOT NULL,
    proposed  TEXT NOT NULL,
    n         INTEGER NOT NULL,
    PRIMARY KEY (day, project, actor, kind, action, guard, catalogue, proposed)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS findings (
    id        INTEGER PRIMARY KEY,
    day       TEXT NOT NULL,
    action    TEXT NOT NULL,
    kind      TEXT NOT NULL,
    guard     TEXT NOT NULL,
    catalogue TEXT NOT NULL,
    problem   TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Who:
    """The principal's facts the judgement needs; no name, no message, no key."""

    id: str
    kind: str
    role: str | None
    agent_role: str | None
    key_scope: str
    operator: bool
    builder_reader: bool
    reader: bool
    viewer: bool


@dataclass(frozen=True)
class Event:
    day: str
    method: str
    template: str  # the ROUTE template, never the real path
    status: int
    who: Who
    slug: str | None  # the project slug of the path, when the route has one
    ref: str | None  # the ticket reference of the path, only to find its project


@dataclass(frozen=True)
class Judged:
    day: str
    project: str
    actor: str
    kind: str
    action: str
    guard: str  # allowed | refused | not_found | other
    catalogue: str  # allow | deny | conditional | unknown
    proposed: str  # allow | deny | conditional | unknown
    problem: str | None  # a finding: the catalogue and the guard disagree


def guard_of(status: int) -> str:
    """What today's guard did, from the response status alone."""
    if 200 <= status < 300:
        return "allowed"
    if status == 403:
        return "refused"
    if status == 404:
        return "not_found"  # never a refusal: a missing target says nothing about the rights
    return "other"


def who_of(principal: Any) -> Who:
    return Who(
        id=str(getattr(principal, "id", "")),
        kind=str(getattr(principal, "kind", "")),
        role=getattr(principal, "role", None),
        agent_role=getattr(principal, "agent_role", None),
        key_scope=str(getattr(principal, "key_scope", "agent")),
        operator=bool(getattr(principal, "operator", False)),
        builder_reader=bool(getattr(principal, "builder_reader", False)),
        reader=bool(getattr(principal, "reader", False)),
        viewer=bool(getattr(principal, "viewer", False)),
    )


def _principal(who: Who) -> Principal:
    return Principal(
        id=who.id,
        kind=who.kind,  # type: ignore[arg-type]
        display_name="",
        via="key",
        role=who.role,  # type: ignore[arg-type]
        agent_role=who.agent_role,  # type: ignore[arg-type]
        key_scope=who.key_scope,  # type: ignore[arg-type]
        operator=who.operator,
        builder_reader=who.builder_reader,
        reader=who.reader,
        viewer=who.viewer,
    )


@dataclass(frozen=True)
class Standing:
    project: str  # the slug, or `-` when the route names no project
    member: bool | None  # None: unknown
    lead: bool | None


UNKNOWN = Standing("-", None, None)


def _proposed(action_id: str, kinds: tuple[str, ...], *, member: bool) -> str:
    """allow / conditional / deny from the proposed roles, cut to the kind's ceiling."""
    best = "deny"
    for kind in kinds:
        try:
            letter = catalogue.ceiling(action_id, kind)
        except KeyError:
            continue
        if letter == "-":
            continue
        held = any(
            action_id in role.actions for role in permission_roles.roles_for(kind, member=member)
        )
        if not held:
            continue
        if letter == "Y":
            return "allow"
        best = "conditional"  # C and O stay conditional, never allow
    return best


def judge(event: Event, standing: Standing) -> list[Judged]:
    """One row per catalogue action of the road. Pure: no database, no clock."""
    actions = catalogue.actions_for(event.method, event.template)
    if actions == ():
        return []  # out of scope (a read-only or exempt road)
    principal = _principal(event.who)
    guard = guard_of(event.status)
    plain_agent = principal.kind == "agent" and permission_check.caller_kinds(principal) == (
        "agent",
    )
    undetermined = plain_agent and (standing.member is None or standing.lead is None)
    kinds = permission_check.caller_kinds(principal, designated_lead=bool(standing.lead))
    label = "agent?" if undetermined else kinds[0]
    member = bool(standing.member or standing.lead)
    rows: list[Judged] = []
    for action_id in actions if actions is not None else ("(unclassified)",):
        if actions is None or undetermined:
            cat = prop = "unknown"
            problem = None
        else:
            cat = permission_check.decide(action_id, kinds).outcome
            prop = _proposed(action_id, kinds, member=member)
            problem = None
            if cat == "deny" and guard == "allowed":
                problem = "allowed beyond the catalogue ceiling"
            elif cat == "allow" and guard == "refused" and (member or kinds[0] != "agent"):
                problem = "refused within the catalogue ceiling"
        rows.append(
            Judged(
                event.day,
                standing.project,
                event.who.id,
                label,
                action_id,
                guard,
                cat,
                prop,
                problem,
            )
        )
    return rows


class Observer:
    """A bounded in-memory queue drained by ONE thread that owns the observer's file.

    The request path only calls `submit` (a `put_nowait`): it never opens a file, never starts a
    thread and never waits. A full queue drops the event and counts it; a failed judgement or write
    drops that event and counts it; nothing is retried in a loop. At shutdown the queue is lost."""

    def __init__(self, path: Path, main_db: Path | None = None) -> None:
        self.path = path
        self.main_db = main_db
        self.queue: queue.Queue[Event | None] = queue.Queue(maxsize=QUEUE_MAX)
        self._lock = threading.Lock()  # the counters and `state`
        self._dropped_full = 0
        self._dropped_failed = 0
        self._written = 0
        self._capped = 0
        self._logged_drops = 0
        self.state = "not started"  # not started | ok | failed
        self._conn: sqlite3.Connection | None = None
        self._reader: sqlite3.Connection | None = None
        self._keys = 0
        self._findings = 0
        self._close_on_exit = False
        self._thread: threading.Thread | None = None
        self._last_log = time.monotonic()
        self._last_retention = 0.0

    # request side ----------------------------------------------------------------------------
    def submit(self, event: Event) -> None:
        """The ONLY call on the request path: never waits, never raises."""
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            with self._lock:
                self._dropped_full += 1
        except Exception:  # noqa: BLE001, S110 - the observer never touches a request
            pass

    # lifecycle: the app's lifespan, nowhere else ---------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self._conn = self._open()
            self._keys = int(self._conn.execute("SELECT count(*) FROM counts").fetchone()[0])
            self._findings = int(self._conn.execute("SELECT count(*) FROM findings").fetchone()[0])
            with self._lock:
                self.state = "ok"
        except Exception:  # noqa: BLE001 - a file that cannot be opened: drop, count, say so
            self._conn = None
            with self._lock:
                self.state = "failed"
            log.warning("permission observer: the file cannot be opened: %s", self.path)
        self._reader = self._open_reader()
        try:
            thread = threading.Thread(target=self._run, name="permission-observer", daemon=True)
            thread.start()
            self._thread = thread
        except Exception:  # noqa: BLE001 - no thread: the app still starts, the observer is off
            self._close()
            with self._lock:
                self.state = "failed"
            log.warning("permission observer: the worker could not be started")

    def stop(self, timeout: float = 2.0) -> None:
        thread = self._thread
        if thread is None:
            return
        try:
            self.queue.put_nowait(None)  # the sentinel
        except queue.Full:
            pass  # the worker reads the flag when its loop ends
        thread.join(timeout)
        if thread.is_alive():
            self._close_on_exit = True
            if not thread.is_alive():
                self._close()
        else:
            self._close()

    def _close(self) -> None:
        for name in ("_conn", "_reader"):
            conn = getattr(self, name)
            setattr(self, name, None)
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def health(self) -> dict[str, Any]:
        with self._lock:
            state = self.state
            counts = {
                "written": self._written,
                "droppedQueueFull": self._dropped_full,
                "droppedFailed": self._dropped_failed,
                "capped": self._capped,
            }
        alive = self._thread is not None and self._thread.is_alive()
        if self._thread is not None and not alive:
            state = "failed"  # the worker died: only the next start of the app restarts it
        return {
            "state": state,
            "workerAlive": alive,
            "queued": self.queue.qsize(),
            "mainReads": "wal" if self._reader is not None else "unavailable",
            **counts,
        }

    def wait_idle(self, timeout: float = 5.0) -> None:
        """For tests: until the worker has handled everything submitted so far."""
        deadline = time.monotonic() + timeout
        while self.queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.005)

    # worker side -----------------------------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        if sys.platform == "win32":
            self.path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_BINARY | os.O_NOINHERIT))  # type: ignore[attr-defined]
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        conn = sqlite3.connect(
            self.path, isolation_level=None, timeout=1.0, check_same_thread=False
        )
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(_SCHEMA)
        return conn

    def _open_reader(self) -> sqlite3.Connection | None:
        """The worker's own read-only view of the main database, only when that file is in WAL
        mode (a reader then never blocks the writer). Else: no reader, every lookup `unknown`."""
        if self.main_db is None or not self.main_db.is_file():
            return None
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(
                f"file:{self.main_db}?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=READ_TIMEOUT_MS / 1000,
                check_same_thread=False,
            )
            conn.execute(f"PRAGMA busy_timeout = {READ_TIMEOUT_MS}")
            conn.execute("PRAGMA query_only = ON")
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if str(mode).lower() != "wal":
                conn.close()
                return None
            return conn
        except sqlite3.Error:
            if conn is not None:
                conn.close()
            return None

    def _run(self) -> None:
        while True:
            try:
                event = self.queue.get(timeout=FLUSH_SECONDS)
            except queue.Empty:
                self._tick()
                continue
            try:
                if event is None:
                    break
                self._handle(event)
            except Exception:  # noqa: BLE001 - one event never ends the worker
                with self._lock:
                    self._dropped_failed += 1
            finally:
                self.queue.task_done()
            self._tick()
        if self._close_on_exit:
            self._close()

    def _standing(self, event: Event) -> Standing:
        """Project, membership and lead: at most two narrow reads, never retried."""
        reader = self._reader
        if reader is None:
            return Standing(event.slug or "-", None, None)
        try:
            if event.slug is not None:
                row = reader.execute(
                    "SELECT id, slug, lead_id FROM projects WHERE slug = ?", (event.slug,)
                ).fetchone()
            elif event.ref is not None:
                parsed = parse_ticket_ref(event.ref)
                if parsed is None:
                    return UNKNOWN
                column = "id" if parsed[0] == "id" else "key"
                row = reader.execute(
                    "SELECT p.id, p.slug, p.lead_id FROM tickets t"  # noqa: S608
                    f" JOIN projects p ON p.id = t.project_id WHERE t.{column} = ?",
                    (parsed[1],),
                ).fetchone()
            else:
                return UNKNOWN  # the project is in the body: not resolved, never judged as outside
            if row is None:
                return Standing(event.slug or "-", None, None)
            project_id, slug, lead_id = row[0], str(row[1]), row[2]
            lead = lead_id is not None and str(lead_id) == event.who.id
            member = (
                reader.execute(
                    "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
                    (event.who.id, project_id),
                ).fetchone()
                is not None
            )
            return Standing(slug, member, lead)
        except sqlite3.Error:
            return Standing(event.slug or "-", None, None)

    def _handle(self, event: Event) -> None:
        conn = self._conn
        if conn is None:  # the file never opened: the event is dropped and counted
            with self._lock:
                self._dropped_failed += 1
            return
        rows = judge(event, self._standing(event))
        if not rows:
            return
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for row in rows:
                    self._write(conn, row)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            with self._lock:
                self._written += 1
                self.state = "ok"
        except Exception:  # noqa: BLE001 - dropped and counted, never retried in a loop
            with self._lock:
                self._dropped_failed += 1
                self.state = "failed"

    def _write(self, conn: sqlite3.Connection, row: Judged) -> None:
        key = (
            row.day,
            row.project,
            row.actor,
            row.kind,
            row.action,
            row.guard,
            row.catalogue,
            row.proposed,
        )
        known = conn.execute(
            "UPDATE counts SET n = n + 1 WHERE day = ? AND project = ? AND actor = ? AND kind = ?"
            " AND action = ? AND guard = ? AND catalogue = ? AND proposed = ?",
            key,
        ).rowcount
        if not known:
            if self._keys >= KEY_CAP:
                # the OLDEST day goes first, so the newest days are never the ones that go missing
                oldest = conn.execute("SELECT min(day) FROM counts").fetchone()[0]
                if oldest is not None:
                    conn.execute("DELETE FROM counts WHERE day = ?", (oldest,))
                    self._keys = int(conn.execute("SELECT count(*) FROM counts").fetchone()[0])
                    with self._lock:
                        self._capped += 1
            conn.execute("INSERT INTO counts VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)", key)
            self._keys += 1
        if row.problem is not None and self._findings < MISMATCH_CAP:
            conn.execute(
                "INSERT INTO findings (day, action, kind, guard, catalogue, problem)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (row.day, row.action, row.kind, row.guard, row.catalogue, row.problem),
            )
            self._findings += 1

    def _tick(self) -> None:
        now = time.monotonic()
        if now - self._last_log >= FLUSH_SECONDS:
            self._last_log = now
            with self._lock:
                drops = self._dropped_full + self._dropped_failed
                detail = (self._dropped_full, self._dropped_failed)
            if drops != self._logged_drops:
                log.warning(
                    "permission observer: %d events dropped (queue full %d, failed %d)",
                    drops,
                    *detail,
                )
                self._logged_drops = drops
        if self._conn is not None and now - self._last_retention >= RETENTION_SECONDS:
            self._last_retention = now
            self._retention(self._conn)

    def _retention(self, conn: sqlite3.Connection) -> None:
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - RETENTION_DAYS * 86400))
        try:
            conn.execute("DELETE FROM counts WHERE day < ?", (cutoff,))
            conn.execute("DELETE FROM findings WHERE day < ?", (cutoff,))
            self._keys = int(conn.execute("SELECT count(*) FROM counts").fetchone()[0])
            self._findings = int(conn.execute("SELECT count(*) FROM findings").fetchone()[0])
        except sqlite3.Error:
            log.warning("permission observer: the retention delete failed", exc_info=True)


def _group(conn: sqlite3.Connection, since_day: str, columns: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT {columns}, sum(n) AS writes,"  # noqa: S608 - `columns` is one of our own constants
        " sum(CASE WHEN guard = 'allowed' THEN n ELSE 0 END) AS allowed,"
        " sum(CASE WHEN guard = 'refused' THEN n ELSE 0 END) AS refused,"
        " sum(CASE WHEN guard = 'not_found' THEN n ELSE 0 END) AS notFound,"
        " sum(CASE WHEN guard = 'allowed' AND proposed = 'deny' THEN n ELSE 0 END) AS wouldLose,"
        " sum(CASE WHEN guard = 'refused' AND proposed = 'allow' THEN n ELSE 0 END) AS wouldGain,"
        " sum(CASE WHEN proposed = 'conditional' THEN n ELSE 0 END) AS conditional,"
        " sum(CASE WHEN proposed = 'unknown' OR catalogue = 'unknown' THEN n ELSE 0 END)"
        " AS undetermined,"
        " sum(CASE WHEN (catalogue = 'deny' AND guard = 'allowed')"
        " OR (catalogue = 'allow' AND guard = 'refused' AND kind != 'agent?')"
        " THEN n ELSE 0 END) AS mismatches"
        f" FROM counts WHERE day >= ? GROUP BY {columns} ORDER BY writes DESC, {columns}",
        (since_day,),
    ).fetchall()
    return [dict(zip(r.keys(), tuple(r), strict=True)) for r in rows]


def read_observed(path: Path, since_day: str, live: Observer | None) -> dict[str, Any]:
    """The counts per project, per principal and per action, read through a READ-ONLY connection."""
    body: dict[str, Any] = {
        "verified": VERIFIED,
        "note": NOTE,
        "health": None if live is None else live.health(),
        "perProject": [],
        "perPrincipal": [],
        "perAction": [],
        "findings": [],
    }
    if not path.is_file():
        return body
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    try:
        body["perProject"] = _group(conn, since_day, "project")
        body["perPrincipal"] = _group(conn, since_day, "actor, kind")
        body["perAction"] = _group(conn, since_day, "action")
        body["findings"] = [
            dict(zip(r.keys(), tuple(r), strict=True))
            for r in conn.execute(
                "SELECT day, action, kind, guard, catalogue, problem FROM findings"
                " WHERE day >= ? ORDER BY id DESC LIMIT ?",
                (since_day, MISMATCH_CAP),
            ).fetchall()
        ]
    except sqlite3.Error:
        body["readFailed"] = True
    finally:
        conn.close()
    return body
