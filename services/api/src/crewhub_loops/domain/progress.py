"""Ticket progress (CL-8): short status lines an agent shows on its ticket.

Two sources, one storage and one rate rule:
- `herdr`: the team probe's snapshot already carries every agent's status line (`contextLine`);
  on each snapshot, in the same transaction, `record_from_snapshot` maps a line to a ticket and
  stores it when it changed. No extra tokens: nothing is asked of the agents.
- `cli`: `POST /api/tickets/{ref}/progress` (`crewhub ticket progress`) for an explicit milestone.

Workers: the real work is done by short-lived workers (`dev-2`, `design-7`) that are not
registered agents. A worker is an agent named `<stem>-<something>` in the same herdr session as a
registered lead `<stem>-lead` (`worker_leads`; registered agents are never workers). It makes its
lead's ticket show as working, and a status line of a worker that names one of its lead's tickets is
stored on that ticket as the lead with the worker's name in `ticket_progress.worker` (shown as
`<worker>: <line>`), with the rate rule applied per worker. Lines without a key are ignored.

Rule per (agent, ticket): a line equal to the last entry is not stored; otherwise at most one entry
per `RATE_SECONDS`, the latest line winning at the next slot (the comparison is with the last
*entry*, so a suppressed change is picked up by a later snapshot). A `done` or `question` entry
skips that delay only when its kind differs from the last entry's kind (so twenty questions in a
row are not twenty entries), and even then there is a floor of `FLOOR_SECONDS`.

Known limits, on purpose: a change that is still waiting for its slot is lost when the agent
moves on to another ticket (only the latest line per agent exists in a snapshot, and nothing is
queued). And the first entry for a pair whose ticket was picked without a key in the line (the
agent's only `in_progress` ticket) is stored only if the line changed since the agent's previous
snapshot, so a stale line such as `klaar: AP-1` is not stamped on the next ticket assigned.
"""

import json
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.progress import PROGRESS_TEXT_MAX
from crewhub_loops.domain import role_asks, waits
from crewhub_loops.domain.common import Reader, clip, decode_cursor, encode_cursor
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.subtasks import open_children
from crewhub_loops.domain.tickets import get_ticket, require_active
from crewhub_loops.domain.tx import Tx
from crewhub_loops.settings import Settings
from crewhub_loops.textsafe import clean_text
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

# An archived project takes no progress, from the CLI (409) or from a snapshot (skipped).
_ACTIVE_PROJECT = " AND project_id IN (SELECT id FROM projects WHERE archived_at IS NULL)"

RATE_SECONDS = 180
# The least gap between two entries of one pair, whatever their kind.
FLOOR_SECONDS = 60


def snapshot_max_age() -> timedelta:
    """A snapshot older than this says nothing about who is working now (the probe runs every 30 s);
    `CHL_SNAPSHOT_MAX_AGE_S`, default 300."""
    return timedelta(seconds=Settings().snapshot_max_age_s)


def snapshot_is_fresh(age: timedelta, max_age: timedelta) -> bool:
    """A negative age (a snapshot from the future, a clock that jumped back) is stale too."""
    return timedelta(0) <= age <= max_age


# Kinds that may follow a different kind after only `FLOOR_SECONDS`.
UNDELAYED = ("done", "question")

# The kind rules, in one table. A leading `word:` (the lanes write `bezig: …`, `klaar: …`,
# `wacht: …`) decides first; then the first table row with a matching word among the first two
# words (a word later in the line, as in `fixing the live preview`, says nothing); then a
# trailing `?`; else `update` (or `start` for the first entry of a pair).
PREFIX_KINDS: dict[str, str] = {
    "start": "start",
    "begin": "start",
    "bezig": "update",
    "busy": "update",
    "working": "update",
    "klaar": "done",
    "done": "done",
    "vraag": "question",
    "wacht": "question",
    "waiting": "question",
    "blocked": "question",
    "question": "question",
}
KIND_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("done", ("klaar", "done", "merged", "gemerged", "live", "finished", "afgerond", "shipped")),
    (
        "question",
        ("vraag", "wacht", "wachten", "waiting", "blocked", "geblokkeerd", "question", "stuck"),
    ),
    ("start", ("start", "starting", "started", "begin", "begonnen", "gestart")),
)
_PUNCT = ".,;:!?()[]\"'"
_FIRST_WORDS = 2
_KIND_SETS = tuple((kind, frozenset(words)) for kind, words in KIND_WORDS)
_PREFIX = re.compile(r"^\s*([^\W\d_]+)\s*:")


def classify(text: str, *, first: bool) -> str:
    """`start` | `update` | `done` | `question` for a line; `first` = the pair's first entry."""
    prefix = _PREFIX.match(text)
    if prefix is not None:
        kind = PREFIX_KINDS.get(prefix.group(1).lower())
        if kind is not None:
            return "start" if kind == "update" and first else kind
    head = {w.strip(_PUNCT).lower() for w in text.split()[:_FIRST_WORDS]}
    for kind, words in _KIND_SETS:
        if head & words:
            return kind
    if text.rstrip().endswith("?"):
        return "question"
    return "start" if first else "update"


def key_pattern(project_keys: Iterable[str]) -> re.Pattern[str] | None:
    """A key from the project keys: `CL-12`, or a subtask `CL-12.3` (what the ticket link plugin
    matches)."""
    keys = sorted({k for k in project_keys if k}, key=lambda k: (-len(k), k))
    if not keys:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(k) for k in keys) + r")-\d+(?:\.\d{1,3})?\b")


def _fresh_sessions(
    reader: Reader, now: datetime | None = None, max_age: timedelta | None = None
) -> list[dict[str, Any]]:
    """The stored snapshot's sessions; empty when there is none or it is stale."""
    row = reader.query_one("SELECT ts, received_at, payload FROM team_snapshot WHERE id = 1")
    if row is None:
        return []
    try:
        # our own receive time, not the probe's clock
        age = (now or utcnow()) - parse_iso(str(row["received_at"] or row["ts"]))
    except ValueError:  # the empty ts of "never reported"
        return []
    if not snapshot_is_fresh(age, max_age or snapshot_max_age()):
        return []
    return list(json.loads(str(row["payload"])).get("sessions", []))


def working_agents(reader: Reader, *, now: datetime | None = None) -> set[str]:
    """Agent names whose status in the stored snapshot is `working`; empty when it is stale."""
    return {
        str(a["name"])
        for s in _fresh_sessions(reader, now)
        for a in s.get("agents", [])
        if a.get("status") == "working"
    }


LEAD_SUFFIX = "-lead"


def worker_lead(name: str, leads: Iterable[str]) -> str | None:
    """The lead `name` works for: a `<stem>-lead` in `leads` with `name` = `<stem>-<something>`
    (the longest stem wins; the part after the stem must not be empty)."""
    lead_set = set(leads)
    if name in lead_set:
        return None
    best: tuple[int, str] | None = None
    for lead in lead_set:
        stem = lead.removesuffix(LEAD_SUFFIX)
        prefix = f"{stem}-"
        if stem and lead != stem and len(name) > len(prefix) and name.startswith(prefix):
            if best is None or len(prefix) > best[0]:
                best = (len(prefix), lead)
    return best[1] if best else None


def worker_leads(reader: Reader, sessions: Iterable[Iterable[str]]) -> list[dict[str, str]]:
    """Per session (same order): worker name -> lead name. A lead is a registered agent of role
    `lead` named `<stem>-lead` in that session; registered agents are never workers. The Team page
    gets the same answer as the `lead` field of each agent in `GET /api/team`."""
    groups = [list(names) for names in sessions]
    every = sorted({n for names in groups for n in names})
    if not every:
        return [{} for _ in groups]
    marks = ", ".join("?" for _ in every)
    registered = {
        str(r["id"]): str(r["role"])
        for r in reader.query(
            "SELECT p.id, a.role FROM principals p LEFT JOIN agents a ON a.principal_id = p.id"  # noqa: S608
            f" WHERE p.kind = 'agent' AND p.id IN ({marks})",
            tuple(every),
        )
    }
    leads = {
        n for n, role in registered.items() if role == "lead" and n.removesuffix(LEAD_SUFFIX) != n
    }
    out: list[dict[str, str]] = []
    for names in groups:
        here = leads.intersection(names)
        found = {n: worker_lead(n, here) for n in names if n not in registered}
        out.append({n: ld for n, ld in found.items() if ld is not None})
    return out


def working_tickets(
    reader: Reader, tickets: Sequence[sqlite3.Row], *, now: datetime | None = None
) -> set[str]:
    """Ids of those `tickets` (`in_progress`, assigned to an agent) whose assignee or one of its
    workers is `working` in the fresh snapshot. A working worker whose line names tickets counts
    for the ones of its lead only (naming none of them: for no ticket at all); a line without a
    key counts for all of the lead's tickets."""
    sessions = _fresh_sessions(reader, now)
    if not sessions:
        return set()
    maps = worker_leads(reader, ([str(a["name"]) for a in s.get("agents", [])] for s in sessions))
    pattern = key_pattern(str(r["key"]) for r in reader.query("SELECT key FROM projects"))
    direct: set[str] = set()
    hits: list[tuple[str, list[str]]] = []  # (lead, ticket keys named in the worker's line)
    for s, lead_of in zip(sessions, maps, strict=True):
        for a in s.get("agents", []):
            name = str(a["name"])
            if a.get("status") != "working":
                continue
            direct.add(name)
            if name in lead_of:
                line = str(a.get("contextLine") or "")
                hits.append((lead_of[name], pattern.findall(line) if pattern else []))
    named = sorted({k for _, keys in hits for k in keys})
    owner: dict[str, str] = {}
    if named:
        marks = ", ".join("?" for _ in named)
        owner = {
            str(r["key"]): str(r["assignee_id"])
            for r in reader.query(
                f"SELECT key, assignee_id FROM tickets WHERE key IN ({marks})"  # noqa: S608
                " AND archived_at IS NULL AND assignee_id IS NOT NULL"
                f"{_ACTIVE_PROJECT}",
                tuple(named),
            )
        }
    out: set[str] = set()
    for t in tickets:
        lead = str(t["assignee_id"])
        if lead in direct or any(
            hit_lead == lead and (not keys or t["key"] in [k for k in keys if owner.get(k) == lead])
            for hit_lead, keys in hits
        ):
            out.add(str(t["id"]))
    return out


def display_text(row: sqlite3.Row) -> str:
    """What a reader sees: a worker's line is shown as `<worker>: <line>`."""
    return f"{row['worker']}: {row['text']}" if row["worker"] else str(row["text"])


@dataclass(frozen=True)
class Recorded:
    """Outcome of `record`: a new `row`, the `same` last row (a repeated line), or `wait` s."""

    row: sqlite3.Row | None = None
    same: sqlite3.Row | None = None
    wait: int = 0
    wait_changed: bool = False  # a question card parked the ticket on a person (CL-134)
    waiting_on_id: str | None = None  # a question card: who the ticket waits on after it


def _last(tx: Tx, ticket_id: str, agent_id: str, worker: str | None = None) -> sqlite3.Row | None:
    """The last entry of a pair: the agent's own (`worker` NULL) or one worker's."""
    return tx.query_one(
        "SELECT * FROM ticket_progress WHERE ticket_id = ? AND agent_id = ? AND worker IS ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id, agent_id, worker),
    )


def record(
    tx: Tx,
    *,
    ticket_id: str,
    agent_id: str,
    text: str,
    source: str,
    kind: str | None = None,
    worker: str | None = None,
    now: datetime | None = None,
) -> Recorded:
    """Store one entry unless the rule says otherwise; emits `ticket.progress` when stored.
    `worker`: the line is a worker's, stored for its lead `agent_id` with the worker's name beside
    the text and rated on its own."""
    now = now or utcnow()
    last = _last(tx, ticket_id, agent_id, worker)
    if last is not None and last["text"] == text:
        return Recorded(same=last)
    kind = kind or classify(text, first=last is None)
    if last is not None:
        undelayed = kind in UNDELAYED and kind != last["kind"]
        window = FLOOR_SECONDS if undelayed else RATE_SECONDS
        wait = window - (now - parse_iso(str(last["created_at"]))).total_seconds()
        if wait > 0:
            return Recorded(wait=int(wait) + 1)
    cur = tx.execute(
        "INSERT INTO ticket_progress (ticket_id, agent_id, kind, text, source, worker, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (ticket_id, agent_id, kind, text, source, worker, to_iso(now)),
    )
    ticket = tx.query_one("SELECT key FROM tickets WHERE id = ?", (ticket_id,))
    assert ticket is not None
    tx.emit(
        "ticket.progress",
        actor_id=agent_id,
        ticket_id=ticket_id,
        payload={
            "ticket": ticket["key"],
            "agent": agent_id,
            "kind": kind,
            "text": f"{worker}: {text}" if worker else text,
        },
    )
    row = tx.query_one("SELECT * FROM ticket_progress WHERE id = ?", (cur.lastrowid,))
    assert row is not None
    return Recorded(row=row)


def record_explicit(
    tx: Tx,
    ref: str,
    agent_id: str,
    text: str,
    kind: str | None,
    *,
    addressee: str | None = None,
    now: datetime | None = None,
) -> Recorded:
    """The `cli` path: an agent posts a milestone on a ticket it names.

    A `question` card also asks a person (CL-134, `domain/waits.py`): `addressee`, else the
    ticket's creator when that is a person, else 400; everything is checked before the line is
    stored, and the ticket then waits on that person."""
    ticket = get_ticket(tx, ref)
    require_active_project(tx, str(ticket["project_id"]))
    require_active(ticket)  # 409 `ticket_archived`
    person: str | None = None
    if kind == "question":
        person = waits.ask_with_card(tx, ticket, agent_id, addressee)
    elif addressee is not None:
        raise ApiError(
            "validation_error", "An addressee needs kind question", {"field": "addressee"}
        )
    result = record(
        tx,
        ticket_id=str(ticket["id"]),
        agent_id=agent_id,
        text=text,
        source="cli",
        kind=kind,
        now=now,
    )
    if person is not None or result.row is not None:
        role_asks.ask(
            tx,
            agent_id,
            "ticket.progress",
            str(ticket["project_id"]),
            on=("ticket", str(ticket["id"])),
        )
    if person is not None:
        # the ask stands even when the status line is rate limited (an agent's `start` a few
        # seconds before its question must not lose the question): the caller commits it and
        # then answers `progress_rate` itself (`rate_limited`)
        changed = waits.park_for_progress(tx, ticket, agent_id, person)
        held = tx.query_one("SELECT waiting_on_id FROM tickets WHERE id = ?", (ticket["id"],))
        return replace(
            result,
            wait_changed=changed,
            waiting_on_id=None if held is None else held["waiting_on_id"],
        )
    if result.wait:
        raise rate_limited(result.wait)
    return result


def rate_limited(
    wait: int, *, waiting_on: str | None = None, wait_changed: bool = False
) -> ApiError:
    """The line was not stored. Only a new wait confirms an ask, even for the same recipient."""
    detail: dict[str, Any] = {"retryAfter": wait}
    note = ""
    if waiting_on is not None:
        detail.update(asked=wait_changed, waitingOn=waiting_on)
        if wait_changed:
            note = f"; the question was asked: the ticket waits on {waiting_on}"
        else:
            note = f". No new question was recorded. The ticket still waits on {waiting_on}."
    return ApiError(
        "progress_rate",
        f"One progress update per ticket every {RATE_SECONDS // 60} minutes "
        f"(a done or question of a new kind: every minute){note}",
        detail,
        headers={"Retry-After": str(wait)},
    )


def _pick_ticket(
    tx: Tx,
    agent_id: str,
    text: str,
    pattern: re.Pattern[str] | None,
    assigned: dict[str, list[str]],
) -> tuple[str, bool] | None:
    """(ticket id, whether the line named it): a key in the line wins; else the agent's only
    `in_progress` ticket; else none."""
    if pattern is not None:
        for key in dict.fromkeys(pattern.findall(text)):
            row = tx.query_one(
                f"SELECT id FROM tickets WHERE key = ? AND archived_at IS NULL{_ACTIVE_PROJECT}",  # noqa: S608
                (key,),
            )
            if row is not None:
                return str(row["id"]), True
    mine = assigned.get(agent_id, [])
    return (mine[0], False) if len(mine) == 1 else None


def record_from_snapshot(
    tx: Tx,
    lines: Sequence[tuple[str, str | None]],
    *,
    previous: Mapping[str, str | None] | None = None,
    workers: Sequence[tuple[str, str, str | None]] = (),
    now: datetime | None = None,
) -> int:
    """`lines` = (agent name, contextLine) of a snapshot, `previous` the same from the snapshot it
    replaces, `workers` = (worker, lead, contextLine) per session (`worker_leads`). Returns how
    many entries were stored. Names that are neither registered agents nor workers of a
    registered lead are skipped (an entry needs a principal)."""
    before = {name: clean_text(line) for name, line in (previous or {}).items() if line}
    wanted = {name: clean_text(line) for name, line in lines if line and clean_text(line)}
    if not wanted:
        return 0
    marks = ", ".join("?" for _ in wanted)
    known = {
        str(r["id"])
        for r in tx.query(
            f"SELECT id FROM principals WHERE kind = 'agent' AND id IN ({marks})",  # noqa: S608
            tuple(wanted),
        )
    }
    if not known and not any(line for _, _, line in workers):
        return 0
    pattern = key_pattern(str(r["key"]) for r in tx.query("SELECT key FROM projects"))
    assigned: dict[str, list[str]] = {}
    known_marks = ", ".join("?" for _ in known)
    for r in tx.query(
        "SELECT assignee_id, id FROM tickets WHERE status = 'in_progress' AND archived_at IS NULL"  # noqa: S608
        f"{_ACTIVE_PROJECT} AND assignee_id IN ({known_marks})",
        tuple(known),
    ):
        assigned.setdefault(str(r["assignee_id"]), []).append(str(r["id"]))
    stored = 0
    for name in sorted(known):
        text = clip(wanted[name], PROGRESS_TEXT_MAX)
        picked = _pick_ticket(tx, name, text, pattern, assigned)
        if picked is None:
            continue
        ticket_id, keyed = picked
        if not keyed and before.get(name) == text and _last(tx, ticket_id, name) is None:
            continue  # an old line the agent already had: not about this ticket
        stored += (
            record(tx, ticket_id=ticket_id, agent_id=name, text=text, source="herdr", now=now).row
            is not None
        )
    for worker, lead, line in sorted(workers, key=lambda w: w[:2]):
        if line and clean_text(line):
            stored += _record_worker(
                tx, worker, lead, clip(clean_text(line), PROGRESS_TEXT_MAX), pattern, now
            )
    return stored


def _record_worker(
    tx: Tx,
    worker: str,
    lead: str,
    text: str,
    pattern: re.Pattern[str] | None,
    now: datetime | None,
) -> int:
    """A worker's line goes to the first ticket of its lead that it names; no key, no entry."""
    if pattern is None:
        return 0
    for key in dict.fromkeys(pattern.findall(text)):
        row = tx.query_one(
            f"SELECT id FROM tickets WHERE key = ? AND archived_at IS NULL{_ACTIVE_PROJECT}"  # noqa: S608
            " AND assignee_id = ?",
            (key, lead),
        )
        if row is not None:
            result = record(
                tx,
                ticket_id=str(row["id"]),
                agent_id=lead,
                text=text,
                source="herdr",
                worker=worker,
                now=now,
            )
            return int(result.row is not None)
    return 0


def list_progress(
    reader: Reader, ref: str, *, limit: int = 50, cursor: str | None = None
) -> tuple[list[sqlite3.Row], str | None]:
    """Newest first, paged by `id`. A parent's page also holds its open subtasks' lines (CL-111
    S3), each with its `ticket_key`; a ticket's own lines have none."""
    ticket = get_ticket(reader, ref)
    after = decode_cursor(cursor, 1)
    ids = [str(ticket["id"])]
    if ticket["parent_id"] is None:
        ids += [str(c["id"]) for c in open_children(reader, [str(ticket["id"])]).get(ids[0], [])]
    params: list[object] = [ids[0], json.dumps(ids)]
    where = "p.ticket_id IN (SELECT value FROM json_each(?))"
    if after is not None:
        where += " AND p.id < ?"
        params.append(int(after[0]))
    rows = reader.query(
        "SELECT p.*, CASE WHEN p.ticket_id = ? THEN NULL ELSE t.key END AS ticket_key"  # noqa: S608
        f" FROM ticket_progress p JOIN tickets t ON t.id = p.ticket_id WHERE {where}"
        " ORDER BY p.id DESC LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    return page, encode_cursor([page[-1]["id"]]) if len(rows) > limit else None
