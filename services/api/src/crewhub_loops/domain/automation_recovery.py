"""Automation events that waited for the plugin. They run once, when nothing changed since. An admin
sees the ones that were missed and dismisses them."""

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_access,
    audit,
    automation_decider,
    automation_run,
    automations,
    role_asks,
)
from crewhub_loops.domain import automation_recovery_store as store
from crewhub_loops.domain import automation_replay as replay
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, write_tx

logger = logging.getLogger(__name__)
BUDGET_S = 1.0  # per tick; the rest waits for the next one


@dataclass
class _Turn:
    """Where the last round stopped. In memory: after a restart the oldest begin again."""

    project: str = ""  # the last one that had a turn
    after: dict[str, int] = field(default_factory=dict)  # per project its last event


_turns: WeakKeyDictionary[Database, _Turn] = WeakKeyDictionary()


def _waiting(db: Database, project: str, after: int) -> list[store.OpenRecord]:
    try:
        return store.in_turn(db, project, after)
    except sqlite3.ProgrammingError:  # the database closed: the server stops
        raise
    except Exception:
        logger.exception("automations: the waiting events of a project could not be read")
        return []


def tick(db: Database, bus: Bus | None) -> None:
    """The watchdog's call. Each event in a transaction of its own, so one that fails holds up no
    other. The projects go by turns, one event each, and the next round goes on where this one
    stopped: an event that keeps waiting never keeps the turn of another."""
    decider = automation_decider.of(db)
    if decider is not None:
        decider.report()
    if automation_decider.paused(db) or (decider is not None and decider.resting):
        return
    until = time.monotonic() + BUDGET_S
    turn = _turns.setdefault(db, _Turn())
    projects = store.projects(db)
    turn.after = {project: turn.after.get(project, 0) for project in projects}
    at = projects.index(turn.project) + 1 if turn.project in projects else 0
    going = [
        (project, iter(_waiting(db, project, turn.after[project])))
        for project in projects[at:] + projects[:at]
    ]
    while going:
        for one in list(going):
            project, records = one
            if (record := next(records, None)) is None:
                going.remove(one)
                continue
            if time.monotonic() >= until or (decider is not None and decider.resting):
                return
            turn.project, turn.after[project] = project, record.sequence
            try:
                with write_tx(db, bus) as tx:
                    tx.automation_decider = decider
                    _again(tx, record)
            except sqlite3.ProgrammingError:  # the database closed: the server stops
                raise
            except Exception:
                logger.exception("automations: a waiting event could not be handled")


def _again(tx: Tx, record: store.OpenRecord) -> None:
    if store.reconcile(tx, record) != "eligible" or record.event is None:
        return
    _, candidate = replay.recover(tx, record.event, available=True)
    if candidate is None or not automation_run.run_again(tx, candidate):
        return  # it goes on waiting, at most seven days after the event
    if store.reconcile(tx, record) == "eligible":  # no rule has a run row for it
        store.no_action(tx, record)


def _why(record: store.OpenRecord, threshold: str) -> str:
    if record.event is None:
        return "unreadable"
    return "expired" if record.expired(threshold) else "changed"


def view(reader: Reader, project_id: str, *, paused: bool) -> dict[str, Any]:
    threshold = store.cutoff()
    missed = []
    for record in store.records(reader, project_id, missed_by=threshold):
        event = record.event
        row = reader.query_one(
            "SELECT t.key, e.type FROM events e LEFT JOIN tickets t ON t.id = e.ticket_id"
            " AND t.project_id = e.project_id AND t.held_at IS NULL WHERE e.seq = ?",
            (record.sequence,),
        )
        # an assignment is kept as `ticket.updated`; one that can be read says its own moment
        kind = event.kind if event else "" if row is None else str(row["type"])
        missed.append(
            {
                "sequence": record.sequence,
                "ticket": None if row is None or row["key"] is None else str(row["key"]),
                "moment": automation_run.WHEN_OF.get(kind, "assigned"),
                "reason": _why(record, threshold),
            }
        )
    waiting, first_expires = store.waiting(reader, project_id, threshold)
    return {
        "paused": paused,
        "waiting": waiting,
        "first_expires": first_expires,
        "missed": missed,
        "revision": store.revision(reader, project_id),
    }


def read(db: Database, slug: str) -> dict[str, Any]:
    with db.reading() as reader:
        project = automations.get_project(reader, slug)
        return view(reader, str(project["id"]), paused=automation_decider.paused(db))


def dismiss(
    db: Database, bus: Bus | None, *, principal: Principal, slug: str, sequence: int, revision: int
) -> dict[str, Any]:
    """An admin takes a missed event off the list. It never runs."""
    with write_tx(db, bus) as tx:
        automations._require_admin(principal)
        agent_access.require_human_admin(tx, principal.id)
        project = automations.get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        if revision != store.revision(tx, str(project["id"])):
            raise ApiError(
                "version_conflict", "The missed events changed. Refresh and try again.", status=409
            )
        found = store.records(tx, str(project["id"]), missed_by=store.cutoff(), sequence=sequence)
        if not found:
            raise ApiError("not_found", "Missed event not found")
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        store.dismiss(tx, found[0], principal.id)
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.dismiss_missed",
            target_id=str(project["id"]),
            evidence={"sequence": sequence},
            outcome="dismissed",
        )
        return view(tx, str(project["id"]), paused=automation_decider.paused(db))
