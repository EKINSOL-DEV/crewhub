"""CL-865: the roles shadow, off the request path. One observer; it enforces and changes nothing.

For every real write request it records ONE judgement: what today's guard did (from the response
status), what the catalogue says (`permission_check.decide`) and what the PROPOSED standard roles
would say (`permission_check.decide_by_roles`, the function step 8 enforces). A difference between
the guard and the catalogue is a finding. The worker stores `judge`'s own verdict (`delta`,
`finding`); the read side only sums what was stored, it never re-derives a rule.

The request only builds a small `Event` (attribute reads and two length caps: no lookup, no
database) and calls `Observer.submit`. `submit` takes NO lock: it checks `len` of a deque, appends
(both atomic) and bumps a counter that only the event-loop thread writes. Locks the request thread
can touch through the observer: none. The worker polls the deque every 100 ms, so nothing signals
it. A full deque drops the event and counts it; nothing ever waits.

ONE worker thread, started and stopped by the app's lifespan, judges the event and writes it into
its OWN file (`<state>/permission-observer.db`, its own connection). It shares no queue, thread,
lock, counter or file with the CL-315 write-boundary record. Its machinery follows
`write_boundary_record.Recorder` (CL-315); keep the two in step until step 7 extracts one worker.
The file is never the main database or the boundary file: identity (resolved path, then inode) is
compared, for the base files and their `-wal`, `-shm` and `-journal` side files, from the configured
and the resolved path, before anything is opened or chmodded, and again before every read of the
report; on a collision the observer is off (`failed`).

The worker reads the main database ONLY through its own read-only connection (`mode=ro`,
`query_only`, 50 ms busy timeout), one narrow query at a time, never retried. The main database
runs in WAL mode (`db/connection.py`, `PRAGMA journal_mode = WAL`), where a reader never blocks the
writer; the reader refuses to open when the file is not in WAL mode. A lookup that fails is
`unknown`, never a refusal, for every agent whose kind depends on its standing in the project.

NOT observed: writes that do not come through a request (the postman, the watchdog, scheduled
runs, the `system` actor); an indirect transition shows only as the request that caused it. The
standing is read after the response, so a request that itself changes a lead or a membership is
judged against the new state. A 403 is "a 403, for any reason", not always the permission guard.

NOT VERIFIED: the counts never claim to be verified; `VERIFIED` is a literal, changed by hand
together with `NOTE` when the owner accepts the roles.

The observer is a LEAF: it is deleted one observation window after the step 8 switch (the roles
then enforce, and guard against proposed would compare one function with itself).

the deploy lead must know: a new file in the data folder (with its `-wal` and `-shm`), not in the
backup's must-have list, safe to delete at any time (the counts start empty again); rows older than
30 days are removed once a day.
"""

from __future__ import annotations

import collections
import logging
import os
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check, permission_roles
from crewhub_loops.auth.deps import Principal
from crewhub_loops.ids import PROJECT_SLUG_RE, parse_ticket_ref

log = logging.getLogger(__name__)

FILE_NAME = "permission-observer.db"
QUEUE_MAX = 1000  # events waiting for the worker; a full queue drops and counts
KEY_CAP = 20_000  # rows of `counts`; above it the OLDEST day goes first
FINDINGS_CAP = 50  # the sample of findings: the newest are kept, the oldest are dropped
RETENTION_DAYS = 30
RETENTION_SECONDS = 24 * 60 * 60
FLUSH_SECONDS = 60  # the worker logs its drops at most this often
READ_TIMEOUT_MS = 50  # the worker's read of the main database
POLL_SECONDS = 0.1  # the worker's wait when the queue is empty
MAX_SEGMENT = 64  # a path segment longer than this is not looked up
TICKET_ROAD = "/api/tickets/{ref}"  # the core family whose `{ref}` is a ticket reference

VERIFIED = False  # a literal: changed by hand with NOTE when the owner accepts the roles
NOTE = (
    "Not verified: the catalogue and the proposed roles are still typed by hand and the parity "
    "test lists cells it could not probe. Only writes that came through a request are observed: "
    "not the postman, the watchdog, scheduled runs or the system actor, and an indirect "
    "transition shows only as the request that caused it. A refusal is a 403 for any reason. "
    "Nothing here enforces anything."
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
    delta     TEXT NOT NULL,
    finding   TEXT NOT NULL,
    n         INTEGER NOT NULL,
    PRIMARY KEY (day, project, actor, kind, action, guard, catalogue, proposed, delta, finding)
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

# The no-role kinds: their verdict never depends on a role in a project. Used only for agents (the
# keys, the builder, the readers, the services), whose key alone fixes it; the human admin, also a
# no-role kind since CL-853 S1, is a user and never reaches that use.
_FIXED_KINDS = permission_check.NO_ROLE_KINDS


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
    at_ns: int  # `time.time_ns()` at the request: no conversion, no lock on the request path
    method: str
    template: str  # the ROUTE template, never the real path
    status: int
    who: Who
    # raw path segments, capped in length, in memory only: the worker validates them before a
    # lookup and NEVER stores them (the file holds the canonical slug of a project row, or `-`)
    slug: str | None
    ref: str | None

    @property
    def day(self) -> str:
        """The UTC date of the request, derived here, in the worker, never on the request path."""
        return datetime.fromtimestamp(self.at_ns // 1_000_000_000, tz=UTC).strftime("%Y-%m-%d")


@dataclass(frozen=True)
class Judged:
    day: str
    project: str
    actor: str
    kind: str
    action: str  # one action id, or the road (`METHOD template`) when a road has several actions
    guard: str  # allowed | refused | not_found | other
    catalogue: str  # allow | deny | conditional | unknown
    proposed: str  # allow | deny | conditional | unknown
    delta: str  # lose | gain | conditional | undetermined | none
    finding: str  # the guard and the catalogue disagree: the sentence; otherwise empty


@dataclass(frozen=True)
class Standing:
    project: str  # the canonical slug of a project row, or `-`
    member: bool | None  # None: unknown
    lead: bool | None
    admin_right: bool | None

    @property
    def resolved(self) -> bool:
        return None not in (self.member, self.lead, self.admin_right)


UNKNOWN = Standing("-", None, None, None)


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


def classify(method: str, template: str) -> tuple[str, ...] | None:
    """The catalogue actions of a road: `()` out of scope (a read-only or exempt road, a plugin's
    own write), None unclassified. Asked before any database read."""
    found = catalogue.actions_for(method, template)
    if found is None:  # a plugin's own routes sit under an exemption pattern of the catalogue
        found = catalogue.actions_for(method, template, plugin_route=True)
    return found


def _delta(guard: str, cat: str, prop: str) -> str:
    if "unknown" in (cat, prop):
        return "undetermined"
    if guard == "allowed" and prop == "deny":
        return "lose"
    if guard == "refused" and prop == "allow":
        return "gain"
    if prop == "conditional":
        return "conditional"
    return "none"


# The `Y` actions (for an ordinary agent and a router) where a guard answers a NON-MEMBER caller
# with a 403 for its membership: a refusal there is today's rule, not a finding. The one guard:
# a scheduled run's output is counted in its own transaction (`domain/scheduled_tasks.py:1798`
# `account_output` -> `_own_run`, 1665-1668), which refuses with 403 an agent that is no longer an
# enabled lead of the project (`lead_problem` = `domain/automations.py:276-304`, membership or
# lead). Its callers: `POST /api/projects/{slug}/reports` (`api/routers/reports.py:230-233`) and
# `POST /api/tickets` (`api/routers/tickets.py:218`). The run's own start and finish roads are
# exempt from the catalogue (`system_role`). Every other caller-membership 403 is on a `C` row (the
# wait withdraw, `domain/waits.py:327,338`; an automation proposal, `domain/automations.py:1978`),
# and the membership rule itself (`auth/write_boundary.py`) is a 404 in `on`, nothing in `log`.
MEMBERSHIP_403_ACTIONS = frozenset({"project.reports", "ticket.create"})


def _finding(guard: str, outcome: str, action: str, kinds: tuple[str, ...], member: bool) -> str:
    if outcome == "deny" and guard == "allowed":
        return "allowed beyond the catalogue ceiling"
    outside = not member and kinds[0] in ("agent", "router") and action in MEMBERSHIP_403_ACTIONS
    if outcome == "allow" and guard == "refused" and not outside:
        return "refused (a 403, any reason) within the catalogue ceiling"
    return ""


def judge(event: Event, standing: Standing) -> Judged | None:
    """ONE judgement per request. Pure: no database, no clock. A road with several actions gets a
    finding, a loss or a gain only when EVERY action gives the same answer; otherwise it is
    `undetermined`, stored under the road."""
    actions = classify(event.method, event.template)
    if actions == ():
        return None
    principal = _principal(event.who)
    guard = guard_of(event.status)
    road = f"{event.method} {event.template}"

    def row(kind: str, action: str, cat: str, prop: str, finding: str = "") -> Judged:
        return Judged(
            event.day,
            standing.project,
            event.who.id,
            kind,
            action,
            guard,
            cat,
            prop,
            _delta(guard, cat, prop),
            finding,
        )

    base = permission_check.caller_kinds(principal)
    if actions is None:
        return row(base[0], "(unclassified)", "unknown", "unknown")
    label = actions[0] if len(actions) == 1 else road
    depends_on_standing = principal.kind == "agent" and base[0] not in _FIXED_KINDS
    needs_standing = depends_on_standing and any(
        catalogue.action(a).scope != catalogue.INSTALLATION for a in actions
    )
    if needs_standing and not standing.resolved:
        return row(f"{base[0]}?", label, "unknown", "unknown")
    kinds = permission_check.caller_kinds(principal, designated_lead=bool(standing.lead))
    member = bool(standing.member or standing.lead)

    def roles_of(kind: str) -> tuple[permission_roles.Role, ...]:
        return permission_roles.roles_for(
            kind, member=member, admin_right=bool(standing.admin_right)
        )

    verdicts = set()
    for action_id in actions:
        cat = permission_check.decide(action_id, kinds).outcome
        prop = permission_check.decide_by_roles(action_id, kinds, roles_of).outcome
        verdicts.add((cat, prop, _finding(guard, cat, action_id, kinds, member)))
    if len(verdicts) != 1:
        return row(kinds[0], label, "unknown", "unknown")
    cat, prop, finding = verdicts.pop()
    return row(kinds[0], label, cat, prop, finding)


@dataclass
class Counts:
    """The cached sizes of the file, published to the observer only AFTER a commit."""

    keys: int
    findings: int
    capped: int = 0


def write_row(conn: sqlite3.Connection, row: Judged, counts: Counts) -> bool:
    """One judgement into `counts` (and the findings sample), inside the caller's transaction.
    False: the count row was refused at the cap (every key is from today); its finding is still
    kept in the sample, which has its own cap."""
    key = (
        row.day,
        row.project,
        row.actor,
        row.kind,
        row.action,
        row.guard,
        row.catalogue,
        row.proposed,
        row.delta,
        row.finding,
    )
    known = conn.execute(
        "UPDATE counts SET n = n + 1 WHERE day = ? AND project = ? AND actor = ? AND kind = ?"
        " AND action = ? AND guard = ? AND catalogue = ? AND proposed = ? AND delta = ?"
        " AND finding = ?",
        key,
    ).rowcount
    if not known:
        if counts.keys >= KEY_CAP:
            oldest = conn.execute("SELECT min(day) FROM counts").fetchone()[0]
            counts.capped += 1
            if oldest is None or oldest >= row.day:
                _write_finding(conn, row, counts)
                return False  # all keys are from today: refuse the new key, never delete today
            conn.execute("DELETE FROM counts WHERE day = ?", (oldest,))
            conn.execute(
                "DELETE FROM findings WHERE day = ?", (oldest,)
            )  # a finding with its counts
            counts.keys = int(conn.execute("SELECT count(*) FROM counts").fetchone()[0])
            counts.findings = int(conn.execute("SELECT count(*) FROM findings").fetchone()[0])
        conn.execute("INSERT INTO counts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)", key)
        counts.keys += 1
    _write_finding(conn, row, counts)
    return True


def _write_finding(conn: sqlite3.Connection, row: Judged, counts: Counts) -> None:
    if row.finding:
        if counts.findings >= FINDINGS_CAP:  # rotate: the newest stay, the oldest go
            conn.execute("DELETE FROM findings WHERE id = (SELECT min(id) FROM findings)")
            counts.findings -= 1
        conn.execute(
            "INSERT INTO findings (day, action, kind, guard, catalogue, problem)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (row.day, row.action, row.kind, row.guard, row.catalogue, row.finding),
        )
        counts.findings += 1


def _same_file(first: Path | None, second: Path) -> bool:
    """Fail closed: the same resolved path, the same inode, or a doubt, is a collision."""
    if first is None:
        return False
    try:
        if first.resolve() == second.resolve():
            return True
        return first.exists() and second.exists() and os.path.samefile(first, second)
    except OSError:
        return True


def _family(base: Path) -> list[Path]:
    """The file and the side files SQLite makes for it, from BOTH the configured and the resolved
    base path: SQLite opens the resolved file, so a symlink moves where its side files are."""
    bases = [base]
    try:
        resolved = base.resolve()
        if resolved != base:
            bases.append(resolved)
    except OSError:
        pass  # a doubt is handled by `_same_file`, which fails closed
    return [
        Path(f"{each}{suffix}") for each in bases for suffix in ("", "-wal", "-shm", "-journal")
    ]


def collision(path: Path, main_db: Path | None, boundary: Path | None) -> str:
    """Why `path` may not be the observer's file: its base file or any side file is, resolved or by
    inode, the base file or any side file of the main database or the boundary file. Empty: free."""
    for other, name in ((main_db, "the main database"), (boundary, "the boundary file")):
        if other is None:
            continue
        for mine in _family(path):
            if any(_same_file(mine, theirs) for theirs in _family(other)):
                return f"its file (or a side file) is {name} (or a side file of it)"
    return ""


class Observer:
    """A bounded in-memory queue drained by ONE thread that owns the observer's file.

    The request path only calls `submit` (no lock, no wait, no raise). A full queue drops the event
    and counts it; a worker that is gone counts what it was sent; a failed judgement or write drops
    that event and counts it; nothing is retried in a loop. At shutdown the queue is lost."""

    def __init__(
        self, path: Path, main_db: Path | None = None, boundary: Path | None = None
    ) -> None:
        self.path = path
        self.main_db = main_db
        self.boundary = boundary
        self._dq: collections.deque[Event] = collections.deque()
        # written by the event-loop thread ONLY (submit): no lock needed
        self._dropped_full = 0
        self._dropped_off = 0
        # written by the worker thread only
        self._dropped_failed = 0
        self._written = 0
        self._capped = 0
        self._logged_drops = 0
        self._busy = False
        self.state = "not started"  # not started | ok | failed
        self.reason = ""
        self._off = False  # set when no worker will ever drain the queue
        self._stop = threading.Event()
        self._conn: sqlite3.Connection | None = None
        self._reader: sqlite3.Connection | None = None
        self._keys = 0
        self._findings = 0
        self._thread: threading.Thread | None = None
        self._last_log = time.monotonic()
        self._last_retention = float("-inf")

    # request side ----------------------------------------------------------------------------
    def submit(self, event: Event) -> None:
        """The ONLY call on the request path: no lock, never waits, never raises."""
        try:
            if self._off:
                self._dropped_off += 1
            elif len(self._dq) >= QUEUE_MAX:
                self._dropped_full += 1
            else:
                self._dq.append(event)
        except Exception:  # noqa: BLE001, S110 - the observer never touches a request
            pass

    # lifecycle: the app's lifespan, nowhere else ---------------------------------------------
    def _fail(self, reason: str) -> None:
        self.state = "failed"
        self.reason = reason
        log.warning("permission observer: %s", reason)

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self._start()
        except Exception:  # noqa: BLE001 - the app still starts, the observer is off
            self._close()
            self._off = True
            self._fail("it could not start")

    def _start(self) -> None:
        why = collision(self.path, self.main_db, self.boundary)
        if why:
            self._off = True
            self._fail(f"{why}: the observer is off")
            return
        try:
            self._conn = self._open()
            self._keys = int(self._conn.execute("SELECT count(*) FROM counts").fetchone()[0])
            self._findings = int(self._conn.execute("SELECT count(*) FROM findings").fetchone()[0])
            self.state = "ok"
        except Exception:  # noqa: BLE001 - a file that cannot be opened: drop, count, say so
            self._close()
            self._fail("its file cannot be opened")
        self._reader = self._open_reader()
        self._stop.clear()
        thread = threading.Thread(target=self._run, name="permission-observer", daemon=True)
        thread.start()
        self._thread = thread

    def stop(self, timeout: float = 2.0) -> None:
        thread = self._thread
        if thread is None:
            return
        self._stop.set()  # an independent signal: a full queue cannot hide it
        thread.join(timeout)
        if not thread.is_alive():  # else the worker closes both connections when it leaves
            self._close()
            self._thread = None
            self.state = "not started"

    def _close(self) -> None:
        conn, reader = self._conn, self._reader
        self._conn = self._reader = None
        for c in (conn, reader):
            if c is not None:
                try:
                    c.close()
                except sqlite3.Error:
                    pass

    def health(self) -> dict[str, Any]:
        thread = self._thread
        alive = thread is not None and thread.is_alive()
        state = "failed" if self._off or (thread is not None and not alive) else self.state
        return {
            "state": state,
            "reason": self.reason,
            "workerAlive": alive,
            "queued": len(self._dq),
            "mainReads": "wal" if self._reader is not None else "unavailable",
            "written": self._written,
            "droppedQueueFull": self._dropped_full,
            "droppedFailed": self._dropped_failed + self._dropped_off,
            "capped": self._capped,
        }

    def wait_idle(self, timeout: float = 5.0) -> None:
        """For tests: until the worker has handled everything submitted so far."""
        deadline = time.monotonic() + timeout
        while (self._dq or self._busy) and time.monotonic() < deadline:
            time.sleep(0.005)

    # worker side -----------------------------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_BINARY | os.O_NOINHERIT))  # type: ignore[attr-defined]
        else:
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
        mode (a reader then never blocks the writer). Else: no reader, every lookup `unknown`.
        The whole sequence is guarded: it never stops the start."""
        conn: sqlite3.Connection | None = None
        try:
            if self.main_db is None or not self.main_db.is_file():
                return None
            conn = sqlite3.connect(
                f"{self.main_db.resolve().as_uri()}?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=READ_TIMEOUT_MS / 1000,
                check_same_thread=False,
            )
            conn.execute(f"PRAGMA busy_timeout = {READ_TIMEOUT_MS}")
            conn.execute("PRAGMA query_only = ON")
            if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
                conn.close()
                return None
            return conn
        except Exception:  # noqa: BLE001 - no reader: every lookup is `unknown`
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            return None

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    event = self._dq.popleft()
                except IndexError:
                    self._tick()
                    self._stop.wait(POLL_SECONDS)
                    continue
                self._busy = True
                try:
                    self._handle(event)
                except Exception:  # noqa: BLE001 - one event never ends the worker
                    self._dropped_failed += 1
                finally:
                    self._busy = False
                self._tick()
        finally:
            if not self._stop.is_set():  # the worker ended by itself: nothing drains the queue now
                self._off = True
                self.state = "failed"
            self._close()

    def _standing(self, event: Event) -> Standing:
        """Project, membership, lead and project-admin right: ONE narrow read, never retried. Only
        the canonical slug of a project row is ever returned as the project."""
        reader = self._reader
        if reader is None:
            return UNKNOWN
        who = event.who.id
        try:
            if event.slug is not None and PROJECT_SLUG_RE.fullmatch(event.slug):
                source, where, arg = "projects p", "p.slug = ?", event.slug
            elif (
                event.ref is not None
                and len(event.ref) <= MAX_SEGMENT
                and (
                    event.template == TICKET_ROAD
                    or event.template.startswith(TICKET_ROAD + "/")
                    or (event.method, event.template) == catalogue.HELLO_COMMENT_ROAD
                )
            ):
                parsed = parse_ticket_ref(event.ref)
                if parsed is None:
                    return UNKNOWN
                source = "tickets t JOIN projects p ON p.id = t.project_id"
                where, arg = ("t.id = ?" if parsed[0] == "id" else "t.key = ?"), parsed[1]
            else:
                return UNKNOWN  # the project is in the body: never judged as an outsider
            row = reader.execute(
                "SELECT p.slug, p.lead_id,"  # noqa: S608 - `source` and `where` are constants above
                " EXISTS(SELECT 1 FROM agent_projects m"
                " WHERE m.agent_id = ? AND m.project_id = p.id),"
                # An installation lead needs a delegation even when a right remains on file.
                " EXISTS(SELECT 1 FROM agent_rights r JOIN agents a ON a.principal_id = r.agent_id"
                " WHERE r.agent_id = ? AND a.is_crewhub_lead = 0"
                " AND r.\"right\" = 'project_admin' AND r.revoked_at IS NULL"
                " AND (r.project_id IS NULL OR r.project_id = p.id))"
                f" FROM {source} WHERE {where}",
                (who, who, arg),
            ).fetchone()
        except Exception:  # noqa: BLE001 - a failed read is unknown, never a refusal
            return UNKNOWN
        if row is None:
            return UNKNOWN
        lead = row[1] is not None and str(row[1]) == who
        return Standing(str(row[0]), bool(row[2]), lead, bool(row[3]))

    def _handle(self, event: Event) -> None:
        conn = self._conn
        if conn is None:  # the file never opened: the event is dropped and counted
            self._dropped_failed += 1
            return
        if classify(event.method, event.template) == ():
            return  # out of scope (a plugin's own write, a read-only road): no database read
        row = judge(event, self._standing(event))
        if row is None:
            return
        counts = Counts(self._keys, self._findings)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                stored = write_row(conn, row, counts)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except Exception:  # noqa: BLE001 - dropped and counted, never retried in a loop
            self._dropped_failed += 1
            self.state = "failed"
            return
        self._keys, self._findings = counts.keys, counts.findings  # only after the commit
        self._capped += counts.capped
        if stored:  # `written` is what the file holds: a key refused at the cap is only `capped`
            self._written += 1
        self.state = "ok"

    def _tick(self) -> None:
        now = time.monotonic()
        if now - self._last_log >= FLUSH_SECONDS:
            self._last_log = now
            failed = self._dropped_failed + self._dropped_off
            drops = self._dropped_full + failed
            if drops != self._logged_drops:
                log.warning(
                    "permission observer: %d events dropped (queue full %d, failed %d)",
                    drops,
                    self._dropped_full,
                    failed,
                )
                self._logged_drops = drops
        if self._conn is not None and now - self._last_retention >= RETENTION_SECONDS:
            self._last_retention = now
            self._retention(self._conn)

    def _retention(self, conn: sqlite3.Connection) -> None:
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - RETENTION_DAYS * 86400))
        try:
            conn.execute("BEGIN IMMEDIATE")  # both deletes or neither
            try:
                conn.execute("DELETE FROM counts WHERE day < ?", (cutoff,))
                conn.execute("DELETE FROM findings WHERE day < ?", (cutoff,))
                keys = int(conn.execute("SELECT count(*) FROM counts").fetchone()[0])
                findings = int(conn.execute("SELECT count(*) FROM findings").fetchone()[0])
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            self._keys, self._findings = keys, findings  # only after the commit
        except sqlite3.Error:
            log.warning("permission observer: the retention delete failed", exc_info=True)


def _group(conn: sqlite3.Connection, since_day: str, columns: str) -> list[dict[str, Any]]:
    """Sums of what the worker stored: no rule is decided here."""
    rows = conn.execute(
        f"SELECT {columns}, sum(n) AS writes,"  # noqa: S608 - `columns` is one of our own constants
        " sum(CASE WHEN guard = 'allowed' THEN n ELSE 0 END) AS allowed,"
        " sum(CASE WHEN guard = 'refused' THEN n ELSE 0 END) AS refused,"
        " sum(CASE WHEN guard = 'not_found' THEN n ELSE 0 END) AS notFound,"
        " sum(CASE WHEN delta = 'lose' THEN n ELSE 0 END) AS wouldLose,"
        " sum(CASE WHEN delta = 'gain' THEN n ELSE 0 END) AS wouldGain,"
        " sum(CASE WHEN delta = 'conditional' THEN n ELSE 0 END) AS conditional,"
        " sum(CASE WHEN delta = 'undetermined' THEN n ELSE 0 END) AS undetermined,"
        " sum(CASE WHEN finding != '' THEN n ELSE 0 END) AS mismatches"
        f" FROM counts WHERE day >= ? GROUP BY {columns} ORDER BY writes DESC, {columns}",
        (since_day,),
    ).fetchall()
    return [dict(zip(r.keys(), tuple(r), strict=True)) for r in rows]


def aggregate(conn: sqlite3.Connection, since_day: str) -> dict[str, Any]:
    """The counts per project, per principal and per action, from an open connection."""
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN")  # ONE read snapshot: the four answers agree with each other
    try:
        return {
            "perProject": _group(conn, since_day, "project"),
            "perPrincipal": _group(conn, since_day, "actor, kind"),
            "perAction": _group(conn, since_day, "action"),
            "findings": [
                dict(zip(r.keys(), tuple(r), strict=True))
                for r in conn.execute(
                    "SELECT day, action, kind, guard, catalogue, problem FROM findings"
                    " WHERE day >= ? ORDER BY id DESC LIMIT ?",
                    (since_day, FINDINGS_CAP),
                ).fetchall()
            ],
        }
    finally:
        if conn.in_transaction:  # a failed query keeps its own error, not "no transaction"
            conn.execute("COMMIT")


def read_observed(
    path: Path,
    since_day: str,
    live: Observer | None,
    main_db: Path | None = None,
    boundary: Path | None = None,
) -> dict[str, Any]:
    """The counts, read through a READ-ONLY connection of the observer's file. Every failure to
    open or read is `readFailed`, never a 500."""
    body: dict[str, Any] = {
        "verified": VERIFIED,
        "note": NOTE,
        "health": None if live is None else live.health(),
        "perProject": [],
        "perPrincipal": [],
        "perAction": [],
        "findings": [],
    }
    conn: sqlite3.Connection | None = None
    try:
        why = collision(path, main_db, boundary)
        if why:  # the same identity check as the writer's, before EVERY open
            body["health"] = {**(body["health"] or {}), "state": "failed", "reason": why}
            return body
        if not path.is_file():
            return body
        conn = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0, isolation_level=None
        )
        body.update(aggregate(conn, since_day))
    except Exception:  # noqa: BLE001 - any failure to open or read is `readFailed`, never a 500
        body["readFailed"] = True
    finally:
        if conn is not None:
            conn.close()
    return body
