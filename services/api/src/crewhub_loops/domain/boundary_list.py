"""CL-315: the agents that write in a project they are not a member of, shown to the owner BEFORE
the write boundary goes to `on`.

It reads the tickets and comments themselves (nothing deletes their rows) and, for every other
change, the events; not the record in `write-boundary.db`, which keeps 30 days.

Two steps, because everybody waits for a write:
* `read` counts everything of 60 days. It uses a read-only connection of its own on the database
  file (WAL), so it holds up nobody: `Database` itself has one connection behind one lock.
* `Check.in_write` runs inside the transaction that turns it on. It looks only at the events after
  the count, found by their number, and at who is a member, a lead or an operator NOW.

`on` is bound to the MARK of what the owner saw: the pairs of agent and project, and nothing else.
One more comment on a line that is there does not change it."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.timeutil import iso_after, now_iso, parse_iso, to_iso

log = logging.getLogger(__name__)

DAYS = 60
READ_TIMEOUT_MS = 2000
Pair = tuple[str, str]  # agent id, project id
Why = Literal["agent_off", "agent_removed", "project_archived"]

# What an agent's write leaves behind beside a new ticket or comment, on the roads that the
# boundary judges (`auth/write_boundary.COVERED`). One write can leave more than one.
OTHER_CHANGES = (
    "attachment.added", "comment.deleted", "comment.updated", "link.added", "link.removed",
    "link.updated", "milestone.tickets_attached", "milestone.tickets_detached",
    "release.deleted", "release.published", "release.updated", "report.archived",
    "report.comment_deleted", "report.comment_updated", "report.commented", "report.created",
    "report.deleted", "report.restored", "report.updated", "ticket.archived", "ticket.moved",
    "ticket.progress", "ticket.unarchived", "ticket.updated",
)  # fmt: skip
_OTHER = ", ".join(f"'{name}'" for name in OTHER_CHANGES)
_COUNTED = f"'ticket.created', 'comment.created', {_OTHER}"

_WRITES = (
    "SELECT t.created_by AS actor, t.project_id AS project,"  # noqa: S608
    " 'tickets' AS what, t.created_at AS at"
    " FROM tickets t WHERE t.created_at >= :since"
    " UNION ALL SELECT c.author_id, t.project_id, 'comments', c.created_at"
    " FROM comments c JOIN tickets t ON t.id = c.ticket_id"
    " WHERE c.kind = 'normal' AND c.created_at >= :since"
    " UNION ALL SELECT e.actor_id, e.project_id, 'other', e.ts FROM events e"
    f" WHERE e.type IN ({_OTHER}) AND e.ts >= :since AND e.project_id IS NOT NULL"
)


def _refused(code: str, reason: str, message: str) -> ApiError:
    """Never a name in it, nor in the detail: the page fetches the list again itself."""
    return ApiError(code, message, {"reason": reason}, status=409)


def list_needed() -> ApiError:
    return _refused("conflict", "list_needed", "Look at the list of agents first")


def list_unreadable() -> ApiError:
    return _refused(
        "conflict",
        "list_unreadable",
        "The list of agents cannot be read now, so the write boundary stays as it is",
    )


def list_changed() -> ApiError:
    return _refused("stale", "list_changed", "The list of agents changed: look at it again")


# -- who is outside now ------------------------------------------------------------------------


@dataclass(frozen=True)
class _Now:
    """The accounts as they are: small tables, read whole."""

    agents: dict[str, sqlite3.Row]
    projects: dict[str, sqlite3.Row]
    members: frozenset[Pair]

    @classmethod
    def read(cls, reader: Reader) -> _Now:
        return cls(
            {
                str(r["id"]): r
                for r in reader.query(
                    "SELECT p.id, p.display_name, a.disabled, a.is_operator FROM principals p"
                    " LEFT JOIN agents a ON a.principal_id = p.id WHERE p.kind = 'agent'"
                )
            },
            {
                str(r["id"]): r
                for r in reader.query("SELECT id, slug, name, lead_id, archived_at FROM projects")
            },
            frozenset(
                (str(r["agent_id"]), str(r["project_id"]))
                for r in reader.query("SELECT agent_id, project_id FROM agent_projects")
            ),
        )

    def outside(self, pair: Pair) -> bool:
        """The standing legs of `write_boundary.judge`: a member, the lead and the operator flag
        pass in the whole project. What counts on one ticket is not asked here."""
        agent, project = self.agents.get(pair[0]), self.projects.get(pair[1])
        return (
            agent is not None
            and project is not None
            and not agent["is_operator"]
            and pair not in self.members
            and str(project["lead_id"]) != pair[0]
        )

    def why_apart(self, pair: Pair) -> Why | None:
        """Why nobody can write there at this moment, or None."""
        disabled = self.agents[pair[0]]["disabled"]
        if disabled is None:  # its history stays, the agent itself is gone
            return "agent_removed"
        if disabled:
            return "agent_off"
        return "project_archived" if self.projects[pair[1]]["archived_at"] is not None else None

    def mark(self, pairs: set[Pair]) -> str:
        """Of the pairs that can write now and would be refused: nothing else is in it."""
        shown = sorted(p for p in pairs if self.outside(p) and self.why_apart(p) is None)
        return hashlib.sha256(json.dumps(shown).encode()).hexdigest()


# -- the count ---------------------------------------------------------------------------------


@dataclass
class _Line:
    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    last: str = ""
    as_lead: int = 0


@dataclass(frozen=True)
class Counted:
    since: str
    until: str
    now: _Now
    lines: dict[Pair, _Line]  # of everybody, members too: one can stop being a member meanwhile
    seen: int  # the newest event of the count

    def body(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        apart: list[dict[str, Any]] = []
        for pair, line in self.lines.items():
            if not self.now.outside(pair):
                continue
            agent, project = self.now.agents[pair[0]], self.now.projects[pair[1]]
            row = {
                "agentId": pair[0],
                "agentName": str(agent["display_name"]),
                "projectSlug": str(project["slug"]),
                "projectName": str(project["name"]),
                "comments": line.counts["comments"],
                "tickets": line.counts["tickets"],
                "otherChanges": line.counts["other"],
                "asLead": line.as_lead,
                "last": line.last,
            }
            why = self.now.why_apart(pair)
            if why is None:
                rows.append(row)
            else:
                apart.append({**row, "why": why})
        for part in (rows, apart):
            part.sort(key=lambda r: (r["agentName"].casefold(), r["agentId"], r["projectSlug"]))
        return {
            "since": self.since,
            "until": self.until,
            "days": DAYS,
            "mark": self.now.mark(set(self.lines)),
            "rows": rows,
            "apart": apart,
        }


class _Window:
    """A `Reader` on the connection of its own."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        return self._conn.execute(sql, params).fetchall()

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
        return row


@contextmanager
def _beside(db: Database) -> Iterator[Reader]:
    """One moment of the database, read beside the writers. An in-memory database has no file, so
    there it is read behind the lock."""
    if db.path == ":memory:":
        with db.reading() as reader:
            yield reader
        return
    conn = sqlite3.connect(
        f"{Path(db.path).resolve().as_uri()}?mode=ro",
        uri=True,
        isolation_level=None,
        timeout=READ_TIMEOUT_MS / 1000,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")  # every statement sees the same moment
        yield _Window(conn)
    finally:
        conn.close()


def _led(reader: Reader, now: _Now) -> dict[Pair, list[tuple[str, str]]]:
    """Per pair the times that this agent was the lead before: (from, until). Walked back from the
    lead of now over the project's own events; before the first change nothing is known, so the
    lead that it names then counts from the beginning."""
    until = {pid: "~" for pid in now.projects}
    led: dict[Pair, list[tuple[str, str]]] = defaultdict(list)
    first: dict[str, str] = {}
    for row in reader.query(
        "SELECT project_id, ts, json_extract(payload, '$.old.leadId') AS old,"
        " json_extract(payload, '$.new.leadId') AS new FROM events"
        " WHERE type = 'project.updated' AND json_extract(payload, '$.new.leadId') IS NOT NULL"
        " ORDER BY seq DESC"
    ):
        pid = str(row["project_id"])
        if pid not in until:
            continue
        led[str(row["new"]), pid].append((str(row["ts"]), until[pid]))
        until[pid] = str(row["ts"])
        first[pid] = str(row["old"])
    for pid, lead in first.items():
        led[lead, pid].append(("", until[pid]))
    return led


def _count(db: Database, since: str) -> Counted:
    with _beside(db) as reader:
        now = _Now.read(reader)
        newest = reader.query_one("SELECT max(seq) AS seq FROM events")
        lines: dict[Pair, _Line] = defaultdict(_Line)
        for row in reader.query(
            "SELECT w.actor, w.project, w.what, count(*) AS n, max(w.at) AS last"  # noqa: S608
            f" FROM ({_WRITES}) w JOIN principals p ON p.id = w.actor AND p.kind = 'agent'"
            " GROUP BY w.actor, w.project, w.what",
            {"since": since},
        ):
            line = lines[str(row["actor"]), str(row["project"])]
            line.counts[str(row["what"])] += int(row["n"])
            line.last = max(line.last, str(row["last"]))
        led = _led(reader, now)
        once = {pair for pair in lines if pair in led and now.outside(pair)}
        if once:  # seldom: only then every write is looked at by its time
            for row in reader.query(
                f"SELECT w.actor, w.project, w.at FROM ({_WRITES}) w"  # noqa: S608
                " WHERE w.actor IN (SELECT value FROM json_each(:who))",
                {"since": since, "who": json.dumps(sorted({a for a, _ in once}))},
            ):
                pair = (str(row["actor"]), str(row["project"]))
                if pair in once and any(a <= str(row["at"]) < b for a, b in led[pair]):
                    lines[pair].as_lead += 1
        seen = 0 if newest is None or newest["seq"] is None else int(newest["seq"])
    return Counted(since, now_iso(), now, dict(lines), seen)


def read(db: Database, since: str | None = None) -> Counted:
    try:
        return _count(db, since or iso_after(-DAYS * 86400))
    except (sqlite3.Error, ValueError):
        log.exception("The list before the write boundary cannot be read")
        raise list_unreadable() from None


# -- what it refused ---------------------------------------------------------------------------


def refused(
    db: Database, now: _Now, *, owner_user_id: str, path: Path, recording: bool
) -> dict[str, Any] | None:
    """The refusals since the boundary went on, per agent and project; None while it is not on.

    The record does not say in which mode a line was written, so it is read from the moment that the
    setting was last saved: what stood in it before was not refused. While the project roles hold it
    on, from the moment that those went on, or the setting if that was earlier. It keeps 30 days."""
    from crewhub_loops.auth.write_boundary_record import RETENTION_DAYS, read_record
    from crewhub_loops.domain.features import (
        AGENT_WRITE_BOUNDARY,
        global_feature_mode,
        write_boundary_held,
    )
    from crewhub_loops.domain.project_access import ENFORCED_KEY

    keys = [
        key
        for key, on in (
            (
                AGENT_WRITE_BOUNDARY,
                global_feature_mode(db, AGENT_WRITE_BOUNDARY, owner_user_id=owner_user_id) == "on",
            ),
            (ENFORCED_KEY, write_boundary_held(db) == "roles"),
        )
        if on
    ]
    if not keys:
        return None
    saved = db.query_one(
        "SELECT min(updated_at) AS updated_at FROM global_features"
        " WHERE key IN (SELECT value FROM json_each(?))",
        (json.dumps(keys),),
    )
    since = max(iso_after(-RETENTION_DAYS * 86400), str(saved["updated_at"]) if saved else "")
    data = read_record(path, since)
    by_slug = {str(p["slug"]): p for p in now.projects.values()}
    rows: dict[Pair, dict[str, Any]] = {}
    for hit in data["rows"]:
        who, slug = str(hit["actor"]), str(hit["project"])
        agent, project = now.agents.get(who), by_slug.get(slug)
        pair = (who, "" if project is None else str(project["id"]))
        row = rows.setdefault(
            (who, slug),
            {
                "agentId": who,
                "agentName": who if agent is None else str(agent["display_name"]),
                "projectSlug": slug,
                "projectName": slug if project is None else str(project["name"]),
                "refusals": 0,
                "last": "",
                "canJoin": now.outside(pair) and now.why_apart(pair) is None,
            },
        )
        row["refusals"] += int(hit["hits"])
        row["last"] = max(row["last"], str(hit["last"]))
    return {
        "since": since,
        "rows": sorted(
            rows.values(), key=lambda r: (-r["refusals"], r["agentId"], r["projectSlug"])
        ),
        "more": data["cappedHits"],
        "complete": recording and not data.get("readFailed"),
    }


# -- turning it on -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Shown:
    """What the owner had on the page."""

    since: str
    mark: str


@dataclass(frozen=True)
class Check:
    mark: str
    counted: Counted

    def in_write(self, reader: Reader) -> None:
        """Raises when another pair than was shown would be refused from now on."""
        try:
            pairs = set(self.counted.lines) | {
                (str(r["actor_id"]), str(r["project_id"]))
                for r in reader.query(
                    "SELECT DISTINCT actor_id, project_id FROM events"  # noqa: S608
                    f" WHERE seq > ? AND type IN ({_COUNTED}) AND project_id IS NOT NULL",
                    (self.counted.seen,),
                )
            }
            mark = _Now.read(reader).mark(pairs)
        except sqlite3.Error:
            log.exception("The list before the write boundary cannot be looked at again")
            raise list_unreadable() from None
        if mark != self.mark:
            raise list_changed()


def _sixty_days_ago(since: str) -> bool:
    """Only as the server writes it: the queries compare it as text, so the same moment in another
    notation would count something else, or nothing."""
    try:
        at = parse_iso(since)
    except (ValueError, OverflowError):
        return False
    if to_iso(at) != since:
        return False
    start = datetime.now(UTC) - timedelta(days=DAYS)
    return start - timedelta(days=1) <= at <= start + timedelta(minutes=1)


def before_on(db: Database, shown: Shown | None) -> Check:
    """Outside the write: the count again, from the same day as the one that was shown."""
    if shown is None or not _sixty_days_ago(shown.since):
        raise list_needed()
    return Check(shown.mark, read(db, shown.since))
