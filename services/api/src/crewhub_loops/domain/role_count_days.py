"""CL-853: which days on Log prove something, from the counts in `auth/role_counts.py`.

A day (UTC) counts when all of this holds:
* the owner had put the roles on Log before it began, and they stayed on Log or on since;
* the write journal watched it from midnight to midnight (its own rule, `journal_days.why_not`);
* every stretch of the counter ended with a row, kept all it was asked, and joins up with the one
  before and after it: the last event at the end of one is the last event at the start of the next;
* agents asked the roles at least `ENOUGH` questions.

A day with fewer questions is skipped. A day that is not whole breaks the row, and says why."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_roles, role_counts
from crewhub_loops.domain import audit, journal_days, project_access, role_asks
from crewhub_loops.domain.common import Reader

NEEDED, WITHIN = journal_days.NEEDED, journal_days.WITHIN
# A day with fewer says too little. Fixed once, before Log goes on, and not moved after that.
ENOUGH = 150
PEOPLE = frozenset({"member", "admin", "intake_person"})


@dataclass
class Day:
    name: str
    state: str  # counts | quiet | broken | before | running
    why: str | None = None
    questions: int = 0  # of agents: yes by a role, by a tie, or no
    refused: int = 0
    tied: int = 0
    faults: int = 0


@dataclass
class Judged:
    since: str | None  # when the owner put the roles on Log
    good: int
    days: list[Day]  # the newest first
    counted: list[str] = field(default_factory=list)  # the days that count


def on_log_since(reader: Reader) -> datetime | None:
    """The owner's click, from the audit log. None when the roles are off, when the switch cannot
    be read, or when its value is not that of the newest click: one written by hand is no proof.
    The first start of an empty database turned the roles on without Log, so it is no click."""
    if project_access.position_or_none(reader) not in ("log", "on"):
        return None
    now = reader.query_one(
        "SELECT revision FROM global_features WHERE key = ?", (project_access.ENFORCED_KEY,)
    )
    since: str | None = None
    for row in reader.query(
        "SELECT ts, evidence FROM audit_entries WHERE target_id = ? AND action = ?"
        " ORDER BY id DESC",
        (project_access.ENFORCED_KEY, audit.GLOBAL_FEATURE_SET),
    ):
        said = json.loads(row["evidence"])
        if since is None and (now is None or said.get("revision") != now["revision"]):
            return None
        if said.get("value") not in ("log", True) or said.get("firstStart"):
            break
        since = str(row["ts"])
    return None if since is None else datetime.fromisoformat(since).astimezone(UTC)


def _joins(before: sqlite3.Row | None, after: sqlite3.Row | None) -> bool:
    """The one ended well, nothing happened until the other began, and that was soon: a run that
    could not write a row leaves only the time that is missing."""
    if before is None or after is None or before["why"] == role_counts.OPEN or before["event"] < 0:
        return False
    away = datetime.fromisoformat(after["begin_at"]) - datetime.fromisoformat(before["end_at"])
    if not timedelta(0) <= away <= journal_days.HOLE:
        return False
    return (before["event"], before["event_ts"]) == (after["from_event"], after["from_ts"])


def _broken(rows: list[sqlite3.Row]) -> dict[str, str]:
    """Per day that has a stretch, why the counter was not there all day; not in it: it was. Only
    a finished row says that: a stretch without one breaks its day, whoever started after it."""
    out: dict[str, str] = {}
    before: sqlite3.Row | None = None
    for i, row in enumerate(rows):
        day = date.fromisoformat(row["day"])
        joined = _joins(before, row)
        first = before is None or before["day"] != row["day"]
        after = rows[i + 1] if i + 1 < len(rows) else None
        last = after is None or after["day"] != row["day"]
        good = joined or (first and row["begin_at"] == role_counts.iso(_midnight(day)))
        if last and row["end_at"] != role_counts.iso(_midnight(day + timedelta(days=1))):
            good = good and _joins(row, after)
        why = row["why"] or ("lost" if row["asked"] != row["kept"] else "")
        if why == role_counts.OPEN:
            why = "not_running"
        if why or not good:
            out.setdefault(row["day"], why or "not_running")
        if row["why"] == "older_copy":
            out |= {r["day"]: "older_copy" for r in rows[: i + 1]}
        before = row
    return out


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _is_question(row: sqlite3.Row) -> bool:
    """Of an agent, about what it did itself: a fault is no answer, what the owner confirmed needs
    no role, and a case apart is no question."""
    return (
        row["kind"] not in PEOPLE and not row["apart"] and row["why"] in ("role", "tie", "no role")
    )


def judge(
    kept: role_counts.Kept,
    journal: Callable[[list[str]], dict[str, str | None]],
    since: datetime | None,
    today: date,
    *,
    broken_now: str | None = None,
) -> Judged:
    """Pure: no clock and no file. `journal`: why it did not watch these days whole."""
    names = [(today - timedelta(days=n)).isoformat() for n in range(WITHIN + 1)]
    watched, broken = journal(names), _broken(kept.stretches)
    seen = {row["day"] for row in kept.stretches}
    days: dict[str, Day] = {}
    for name in names:
        rows = [r for r in kept.counts if r["day"] == name]
        day = days[name] = Day(name, "counts")
        for r in rows:
            if r["why"] == "fault":
                day.faults += r["n"]
            elif _is_question(r):
                day.questions += r["n"]
                day.refused += r["n"] if r["answer"] == "no" else 0
                day.tied += r["n"] if r["why"] == "tie" else 0
        why = broken.get(name)
        if name == names[0]:  # not over yet: it only can be broken already
            why = broken_now or (why if why != "not_running" else None)
            if why is None and watched[name] not in (None, "no_proof"):
                why = f"journal_{watched[name]}"
            day.state, day.why = ("running", None) if why is None else ("broken", why)
        elif since is None or name <= since.date().isoformat():
            day.state = "before"
        elif why is None and name not in seen:
            day.state, day.why = "broken", "not_running"
        elif why is not None or watched[name] is not None:
            day.state, day.why = "broken", why or f"journal_{watched[name]}"
        elif day.questions < ENOUGH:
            day.state = "quiet"
    counted: list[str] = []
    for day in days.values():
        if day.state in ("broken", "before") or len(counted) == NEEDED:
            break
        if day.state == "counts":
            counted.append(day.name)
    return Judged(
        None if since is None else role_counts.iso(since),
        len(counted),
        list(days.values()),
        counted,
    )


def _asked_somewhere() -> set[str]:
    """The actions of a project that some road of crewhub asks the roles about."""
    return {
        a
        for road, actions in catalogue.ROADS.items()
        if role_asks.must_ask(*road)
        for a in actions
        if catalogue.action(a).scope == catalogue.PROJECT
    }


def _named(reader: Reader, table: str, column: str) -> dict[str, str]:
    return {
        str(r["id"]): str(r["name"])
        for r in reader.query(f"SELECT id, {column} AS name FROM {table}")  # noqa: S608 - our names
    }


def _action(action_id: str) -> str:
    try:
        return catalogue.action(action_id).name
    except KeyError:  # an action of an earlier version
        return action_id


def look(
    reader: Reader,
    path: Path,
    today: date,
    live: dict[str, object] | None,
    *,
    sums: bool = False,
) -> tuple[role_counts.Kept | None, Judged]:
    """What the page shows and what the switch asks, both from here: what the file kept (None: it
    cannot be read) and the judgment. A counter that does not count now breaks today."""
    first = (today - timedelta(days=WITHIN)).isoformat()
    kept = role_counts.read_counts(path, first, sums=sums)
    broken_now = "not_running" if live is None else live["why"]
    if live is not None and not live["counting"]:
        broken_now = broken_now or "not_running"
    return kept, judge(
        kept or role_counts.Kept([], []),
        lambda names: journal_days.why_not(reader, names),
        on_log_since(reader),
        today,
        broken_now=None if broken_now is None else str(broken_now),
    )


def shown(
    reader: Reader, path: Path, today: date, live: dict[str, object] | None
) -> dict[str, object]:
    """For the page of an admin."""
    read, found = look(reader, path, today, live)
    unread = read is None
    kept = read or role_counts.Kept([], [])
    projects, people = (
        _named(reader, "projects", "name"),
        _named(reader, "principals", "display_name"),
    )
    groups: dict[str, Counter[tuple[str, ...]]] = defaultdict(Counter)
    held: set[str] = set()
    actions: set[str] = set()
    for r in kept.counts:
        # an ordinary yes stands in the numbers of its day only
        group = "apart" if r["apart"] else "no" if r["why"] in ("no role", "fault") else r["why"]
        if group in ("apart", "no", "tie"):
            key = (r["project"], r["action"], r["account"], r["kind"], r["roles"], r["answer"])
            groups[group][(*key, r["why"], r["apart"], r["tie"], r["almost"])] += r["n"]
        if r["day"] in found.counted and not r["apart"]:
            held |= set(filter(None, r["roles"].split(",")))
            actions.add(r["action"])

    def rows(group: str) -> list[dict[str, object]]:
        return [
            {
                "project": projects.get(k[0], k[0]),
                "action": _action(k[1]),
                "account": people.get(k[2], k[2]),
                "roles": [x for x in k[4].split(",") if x],
                "allowed": k[5] == "yes",
                "fault": k[6] == "fault",
                "apart": k[7] or None,
                "tie": k[8] or None,
                "almost": k[9] or None,
                "times": n,
            }
            for k, n in sorted(groups[group].items(), key=lambda x: (-x[1], x[0]))
        ]

    return {
        "since": found.since,
        "counting": bool(live and live["counting"]),
        "unreadable": unread,
        "good": found.good,
        "needed": NEEDED,
        "enough": ENOUGH,
        "days": [
            {
                "day": d.name,
                "state": d.state,
                "why": d.why,
                "questions": d.questions,
                "refused": d.refused,
                "tied": d.tied,
                "faults": d.faults,
            }
            for d in found.days
        ],
        "refused": rows("no"),
        "tied": rows("tie"),
        "apart": rows("apart"),
        "rolesNotSeen": [r.id for r in permission_roles.ROLES if r.actions and r.id not in held]
        if found.counted
        else [],
        "actionsNotSeen": sorted(_action(a) for a in _asked_somewhere() - actions)
        if found.counted
        else [],
    }
