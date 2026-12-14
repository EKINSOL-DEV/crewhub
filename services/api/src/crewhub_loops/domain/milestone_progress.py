"""Milestone progress counts (CL-37 M2c, PLAN-crewhub-loops-milestones §3.1): scope, started,
completed, held and the breakdowns. Counts only: the burn-up (a history replay) is M3.

The list of a project is **one grouped statement** over `tickets` for every milestone, however
many there are (`progress_of_project`); a milestone's own breakdowns are one statement each. A
ticket is in scope while it is attached, archived Done tickets included; a release's carrier
ticket is never counted."""

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

from crewhub_loops.contracts.common import STATUSES, Status
from crewhub_loops.contracts.milestones import MilestoneCounts
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import MILESTONES, require_feature
from crewhub_loops.domain.milestones import get_active_milestone
from crewhub_loops.domain.projects import get_project

_NOT_A_CARRIER = "NOT EXISTS (SELECT 1 FROM releases r WHERE r.ticket_id = t.id)"
# CL-89: a rejected ticket (Done, won't do) is not scope or completed: counted apart as `rejected`.
_STATUS = "CASE WHEN t.resolution IS NOT NULL THEN 'rejected' ELSE t.status END"


def counts_of(rows: Iterable[tuple[str, int, int]]) -> MilestoneCounts:
    """`(status, tickets, held)` rows to the counts (an absent status is 0)."""
    by_status: dict[Status, int] = dict.fromkeys(STATUSES, 0)
    held = rejected = 0
    for status, n, prepared in rows:
        if status == "rejected":
            rejected += n
            continue
        by_status[status] += n  # type: ignore[index]
        held += prepared
    scope = sum(by_status.values())
    in_flight = by_status["in_progress"] + by_status["review"]
    completed = by_status["done"]
    return MilestoneCounts(
        scope=scope,
        by_status=by_status,
        in_flight=in_flight,
        started=in_flight + completed,
        completed=completed,
        percent=0 if scope == 0 else (100 * completed) // scope,
        held=held,
        rejected=rejected,
    )


@contextmanager
def _one_snapshot(reader: Reader) -> Iterator[None]:
    """Every read inside is one consistent snapshot: on the shared connection a write of another
    request cannot land between two statements while the lock is held (a `Tx` is inside a write
    already, which holds it)."""
    lock = getattr(reader, "lock", None)
    with lock if lock is not None else nullcontext():
        yield


def progress_of_project(
    reader: Reader, slug: str, *, archived: bool = False
) -> dict[str, MilestoneCounts]:
    """Every milestone of the project (unarchived ones, or the archived ones) with its counts, in
    position order: ONE grouped outer-join statement over `milestones` and `tickets`, so a
    milestone with no tickets is kept ("0% of 0") and no restore, archive or delete can fall
    between two reads."""
    with _one_snapshot(reader):
        project = get_project(reader, slug)
        require_feature(reader, str(project["id"]), MILESTONES)
        grouped: dict[str, list[tuple[str, int, int]]] = {}
        for r in reader.query(
            f"SELECT m.id AS mid, {_STATUS} AS status, count(t.id) AS n,"  # noqa: S608
            " coalesce(sum(CASE WHEN t.held_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS held"
            " FROM milestones m LEFT JOIN tickets t ON t.milestone_id = m.id"
            f" AND {_NOT_A_CARRIER}"
            " WHERE m.project_id = ? AND (m.archived_at IS NOT NULL) = ?"
            " GROUP BY m.id, 2 ORDER BY m.position, m.id",
            (project["id"], 1 if archived else 0),
        ):
            rows = grouped.setdefault(str(r["mid"]), [])
            if r["status"] is not None:  # an empty milestone: the outer join's one null row
                rows.append((str(r["status"]), int(r["n"]), int(r["held"])))
    return {mid: counts_of(rows) for mid, rows in grouped.items()}


def _breakdown(
    rows: Iterable[sqlite3.Row], key: str
) -> dict[str | None, list[tuple[str, int, int]]]:
    grouped: dict[str | None, list[tuple[str, int, int]]] = {}
    for r in rows:
        grouped.setdefault(r[key], []).append((str(r["status"]), int(r["n"]), int(r["held"])))
    return grouped


def _ordered(
    grouped: dict[str | None, list[tuple[str, int, int]]], names: dict[str, str]
) -> list[tuple[str | None, MilestoneCounts]]:
    """Biggest scope first, then by name; the null row (no assignee, no label) last."""
    counted = [(who, counts_of(rows)) for who, rows in grouped.items()]
    return sorted(
        counted,
        key=lambda item: (
            item[0] is None,
            -item[1].scope,
            names.get(item[0] or "", "").casefold(),
            item[0] or "",
        ),
    )


def progress_of_milestone(
    reader: Reader, ref: str
) -> tuple[
    sqlite3.Row,
    MilestoneCounts,
    list[tuple[str | None, MilestoneCounts]],
    list[tuple[str | None, MilestoneCounts]],
    dict[str, Any],
]:
    """`(milestone, counts, by assignee, by label, names)` of the current scope. `names` maps an
    assignee or label id to its display name, for the ordering; the serializer resolves the people
    and labels."""
    with _one_snapshot(reader):  # the milestone, the totals and both breakdowns: one snapshot
        milestone = get_active_milestone(reader, ref)
        mid = str(milestone["id"])
        total = reader.query(
            f"SELECT {_STATUS} AS status, count(*) AS n,"  # noqa: S608
            " sum(CASE WHEN t.held_at IS NOT NULL THEN 1 ELSE 0 END) AS held FROM tickets t"
            f" WHERE t.milestone_id = ? AND {_NOT_A_CARRIER} GROUP BY 1",
            (mid,),
        )
        by_person = reader.query(
            f"SELECT t.assignee_id AS who, {_STATUS} AS status, count(*) AS n,"  # noqa: S608
            " sum(CASE WHEN t.held_at IS NOT NULL THEN 1 ELSE 0 END) AS held FROM tickets t"
            f" WHERE t.milestone_id = ? AND {_NOT_A_CARRIER} GROUP BY t.assignee_id, 2",
            (mid,),
        )
        by_label = reader.query(
            f"SELECT tl.label_id AS who, {_STATUS} AS status, count(*) AS n,"  # noqa: S608
            " sum(CASE WHEN t.held_at IS NOT NULL THEN 1 ELSE 0 END) AS held FROM tickets t"
            " LEFT JOIN ticket_labels tl ON tl.ticket_id = t.id"
            f" WHERE t.milestone_id = ? AND {_NOT_A_CARRIER} GROUP BY tl.label_id, 2",
            (mid,),
        )
        people = _breakdown(by_person, "who")
        labels = _breakdown(by_label, "who")
        names: dict[str, str] = {}
        for table, column, grouped in (
            ("principals", "display_name", people),
            ("labels", "name", labels),
        ):
            wanted = [k for k in grouped if k is not None]
            if wanted:
                marks = ", ".join("?" for _ in wanted)
                for r in reader.query(
                    f"SELECT id, {column} AS name FROM {table} WHERE id IN ({marks})",  # noqa: S608
                    tuple(wanted),
                ):
                    names[str(r["id"])] = str(r["name"])
    return (
        milestone,
        counts_of((str(r["status"]), int(r["n"]), int(r["held"])) for r in total),
        _ordered(people, names),
        _ordered(labels, names),
        names,
    )
