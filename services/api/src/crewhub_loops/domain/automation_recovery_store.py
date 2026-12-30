"""The append-only record of automation events that could not be planned, and how each one ended.

An event waits here with references only: ids, versions and names of labels, never a text of a
ticket or a rule. It ends once: it ran, there was nothing to do, it was missed because something
changed, it expired, or an admin dismissed it."""

from dataclasses import dataclass
from datetime import timedelta

from pydantic import TypeAdapter

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import automation_replay as replay
from crewhub_loops.domain import automation_run
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

_REFS = TypeAdapter(replay.MissedEvent)
_WINDOW = timedelta(days=7)


@dataclass(frozen=True, repr=False)
class OpenRecord:
    """`event` is None when this version cannot read what was kept of it: it never runs."""

    project: str
    sequence: int
    event: replay.MissedEvent | None
    event_at: str
    result: str

    def expired(self, threshold: str | None = None) -> bool:
        return self.result == "expired" or self.event_at <= (threshold or cutoff())


def cutoff() -> str:
    """As for release reports, the instant seven days after the event is already too late."""
    return to_iso(utcnow() - _WINDOW)


def revision(reader: Reader, project: str) -> int:
    row = reader.query_one(
        "SELECT max(revision) AS rev FROM automation_recovery WHERE project_id = ?", (project,)
    )
    return int(row["rev"] or 0) if row else 0


def _append(
    tx: Tx,
    project: str,
    sequence: int,
    result: str,
    *,
    actor: str = automation_run.SYSTEM,
    event_at: str | None = None,
    refs: str | None = None,
    run_at: str | None = None,
) -> None:
    rev = revision(tx, project) + 1
    actions = ("project.automations",)
    entry = Entry(
        "automation_recovery",
        "insert",
        project,
        key=str(rev),
        value=result,
        required_actions=actions,
    )
    with authorize(tx, actions, (entry,)):
        tx.execute(
            "INSERT INTO automation_recovery"
            " (project_id,revision,event_seq,event_at,event_refs,result,actor_id,saved_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project,
                rev,
                sequence,
                event_at,
                refs,
                result,
                actor,
                run_at or to_iso(utcnow()),
            ),
        )


def retain(tx: Tx, event: replay.MissedEvent) -> None:
    """Only keep an original host event. Never serialize the candidate or its actions."""
    if tx.query_one(
        "SELECT 1 FROM automation_recovery WHERE project_id = ? AND event_seq = ?",
        (event.project, event.sequence),
    ):
        return
    row = tx.query_one(
        "SELECT ts FROM events WHERE project_id = ? AND seq = ?", (event.project, event.sequence)
    )
    if row is None or replay.admission(tx, event, available=True) != "eligible":
        return
    # Store canonical host time once. Neither retention nor reactivation resets it.
    stamp = row["ts"]
    if to_iso(parse_iso(stamp)) != stamp:
        raise ApiError("unavailable", "Invalid automation event time")
    refs = _REFS.dump_json(event, warnings="error")
    if len(refs) > 65536:
        raise ApiError("unavailable", "Automation recovery references exceed the size limit")
    _append(tx, event.project, event.sequence, "waiting", event_at=stamp, refs=refs.decode())


# A host reservation may precede reconciliation. The read-only projection (`_UNRESERVED`) and the
# writer (`_RESERVED`) use the same project, ticket and originally enabled rule IDs. Before
# reconciliation the opening revision is the history cursor. The run time is stable.
# A rule another version kept in another way is no rule here, and never an error for the rest.
_RESERVED = (
    "SELECT a.revision, a.event_seq,"
    " CASE WHEN max(r.outcome = 'failed') THEN 'failed'"
    " WHEN max(r.outcome = 'partial') THEN 'partial' ELSE 'ran' END AS result,"
    " a.actor_id, max(r.ts) AS saved_at"
    " FROM automation_recovery a JOIN json_each(a.event_refs, '$.rules') rule"
    " JOIN automation_runs r ON r.automation_id ="
    " json_extract(CASE rule.type WHEN 'array' THEN rule.value ELSE '[]' END, '$[0]')"
    " AND r.event_seq = a.event_seq AND r.project_id = a.project_id"
    " AND r.ticket_id = json_extract(a.event_refs, '$.ticket')"
    " WHERE a.project_id = ? AND a.result = 'waiting' AND"
    " json_extract(CASE rule.type WHEN 'array' THEN rule.value ELSE '[]' END, '$[3]') = 'on'"
    " AND NOT EXISTS (SELECT 1 FROM automation_recovery more"
    " WHERE more.project_id = a.project_id AND more.event_seq = a.event_seq"
    " AND more.revision > a.revision)"
)
# Asked for every open row, so it starts at that row and never reads the others again.
_UNRESERVED = (
    " (last.result <> 'waiting' OR NOT EXISTS ("
    "SELECT 1 FROM json_each(first.event_refs, '$.rules') rule"
    " JOIN automation_runs r ON r.automation_id ="
    " json_extract(CASE rule.type WHEN 'array' THEN rule.value ELSE '[]' END, '$[0]')"
    " AND r.event_seq = first.event_seq AND r.project_id = first.project_id"
    " AND r.ticket_id = json_extract(first.event_refs, '$.ticket')"
    " WHERE json_extract(CASE rule.type WHEN 'array' THEN rule.value ELSE '[]' END, '$[3]')"
    " = 'on'))"
)

_OPEN = (
    " FROM automation_recovery first JOIN automation_recovery last"
    " ON last.project_id = first.project_id AND last.revision = ("
    " SELECT max(revision) FROM automation_recovery"
    " WHERE project_id = first.project_id AND event_seq = first.event_seq)"
    " WHERE first.project_id = ? AND first.result = 'waiting'"
    " AND last.result IN ('waiting','missed','expired')"
)


def waiting(reader: Reader, project: str, threshold: str) -> tuple[int, str | None]:
    """How many events wait, and when the first of them is too old to run."""
    row = reader.query_one(
        "SELECT count(*) AS n, min(first.event_at) AS oldest"
        + _OPEN
        + " AND last.result = 'waiting' AND first.event_at > ? AND "
        + _UNRESERVED,
        (project, threshold),
    )
    if row is None or row["oldest"] is None:
        return 0, None
    return int(row["n"]), to_iso(parse_iso(row["oldest"]) + _WINDOW)


def records(
    reader: Reader,
    project: str,
    *,
    missed_by: str | None = None,
    after: int = 0,
    sequence: int | None = None,
) -> list[OpenRecord]:
    """Waiting events in original order, or the missed and expired ones at a given cutoff."""
    rows = reader.query(
        "SELECT first.event_seq, first.event_refs, first.event_at, last.result"
        + _OPEN
        + " AND first.event_seq > ? AND (? IS NULL OR first.event_seq = ?)"
        " AND CASE WHEN ? IS NULL THEN last.result = 'waiting'"
        " ELSE last.result <> 'waiting' OR first.event_at <= ? END"
        # A writer looking for one event still needs to reconcile a stale dismissal.
        " AND (? IS NULL OR ? IS NOT NULL OR " + _UNRESERVED + ")"
        " ORDER BY first.event_seq LIMIT ?",
        (
            project,
            after,
            sequence,
            sequence,
            missed_by,
            missed_by,
            missed_by,
            sequence,
            automation_run.MAX_EVENTS,
        ),
    )
    return [
        OpenRecord(
            project,
            int(row["event_seq"]),
            _event(project, int(row["event_seq"]), row["event_refs"]),
            row["event_at"],
            row["result"],
        )
        for row in rows
    ]


def in_turn(reader: Reader, project: str, after: int) -> list[OpenRecord]:
    """The waiting events whose turn it is: those after `after`, then from the oldest again."""
    found = records(reader, project, after=after)
    if after and len(found) < automation_run.MAX_EVENTS:
        found += [record for record in records(reader, project) if record.sequence <= after]
    return found[: automation_run.MAX_EVENTS]


def _event(project: str, sequence: int, refs: str) -> replay.MissedEvent | None:
    try:
        event = _REFS.validate_json(refs, strict=True)
    except ValueError:
        return None
    ours = event.project == project and event.sequence == sequence
    return (
        event if ours and event.kind in automation_run.WHEN_OF.keys() - {"ticket.quiet"} else None
    )


def projects(reader: Reader) -> list[str]:
    """The projects in use with a waiting event, the oldest event first."""
    rows = reader.query(
        "SELECT r.project_id FROM automation_recovery r JOIN projects p ON p.id = r.project_id"
        " WHERE p.archived_at IS NULL AND r.result = 'waiting' AND NOT EXISTS ("
        " SELECT 1 FROM automation_recovery more WHERE more.project_id = r.project_id"
        " AND more.event_seq = r.event_seq AND more.revision > r.revision)"
        " GROUP BY r.project_id ORDER BY min(r.event_seq)"
    )
    return [str(r["project_id"]) for r in rows]


def dismiss(tx: Tx, record: OpenRecord, actor: str) -> None:
    if record.result == "waiting" and record.expired():
        if confirm_reservation(tx, record.project, record.sequence) is not None:
            return
        _append(tx, record.project, record.sequence, "expired")
    _append(tx, record.project, record.sequence, "dismissed", actor=actor)


def no_action(tx: Tx, record: OpenRecord) -> None:
    """No rule had anything to do for it."""
    _append(tx, record.project, record.sequence, "no_action")


def confirm_reservation(tx: Tx, project: str, sequence: int) -> str | None:
    """Close only a waiting record with a confirmed host result, even after expiry."""
    row = tx.query_one(_RESERVED + " AND a.event_seq = ? GROUP BY a.revision", (project, sequence))
    if row is None:
        return None
    outcome = str(row["result"])
    _append(tx, project, sequence, outcome, run_at=row["saved_at"])
    return outcome


def reconcile(tx: Tx, record: OpenRecord) -> str:
    """Reconcile a waiting event without asking the package or starting any work."""
    saved = record.event
    result = confirm_reservation(tx, record.project, record.sequence)
    if result is not None:
        return result
    if record.expired():
        result = "expired"
    elif saved is None or not tx.query_one(
        "SELECT 1 FROM events e JOIN tickets t ON t.id = e.ticket_id"
        " WHERE e.seq = ? AND e.project_id = ? AND e.ts = ?"
        " AND t.project_id = e.project_id AND t.held_at IS NULL",
        (saved.sequence, saved.project, record.event_at),
    ):
        result = "missed"
    else:
        status = replay.admission(tx, saved, available=True)
        if status != "missed":
            return status
        result = "missed"
    _append(tx, record.project, record.sequence, result)
    return result
