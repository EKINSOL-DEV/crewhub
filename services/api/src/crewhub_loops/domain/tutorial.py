"""The tutorial (CL-43 O8a, PLAN-onboarding §5): a sample project the admin plays in and removes.

A run owns one project (`projects.tutorial_run_id`). Its tickets reach no agent and no notification,
whatever made them: `Tx.add_delivery` answers None for them and the `trg_tutorial_*` triggers of
migration 040 are the backstop for every other writer. A ticket of a run never leaves its project
and a real ticket never enters one (409 `tutorial_locked`; the trigger says it for raw SQL too).

The five lines of the checklist are derived from the `events` of the run's tickets made by the
person who started it (line 1, "seen", is the one stored timestamp). Removing a run
archives only the rows the run owns (its tickets, its project); nothing outside it is touched.
One open run at a time (a unique index); a removed run stays as a record, which is what lets the
onboarding step stay done.
"""

import sqlite3
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.common import Kind, Priority, Status
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, lead_triage, request_ends
from crewhub_loops.domain.archive import TutorialRemoval, archive_ticket_tx
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import (
    CREATE_ARCHIVE,
    all_keys,
    create_project_tx,
    project_busy,
)
from crewhub_loops.domain.rights import require_human
from crewhub_loops.domain.tickets import create_ticket_in_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.write_journal import OWN_STATE
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

SAMPLE_FILE = "seed/sample.yaml"
SEED_ACTOR = "system"
# The checklist, in order: each step is a fact about the events of the run's tickets.
STEPS = ("seen", "planned", "comment", "create", "done")


class SampleTicket(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    seed_id: str = Field(alias="seedId", pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$")
    title: str = Field(min_length=1, max_length=200)
    body: str = ""
    status: Status = "backlog"
    kind: Kind = "task"
    priority: Priority = "normal"


def load_sample(config_dir: Path) -> list[SampleTicket]:
    """The sample tickets of `config/<profile>/seed/sample.yaml`; 409 `step_not_ready` when the file
    is missing or malformed (the message never quotes it)."""
    path = config_dir / SAMPLE_FILE
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        items = raw["tickets"]
        tickets = [SampleTicket.model_validate(item) for item in items]
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValidationError):
        raise ApiError(
            "step_not_ready", "The sample tickets are not available", {"missing": ["no_sample"]}
        ) from None
    if not tickets or len({t.seed_id for t in tickets}) != len(tickets):
        raise ApiError(
            "step_not_ready", "The sample tickets are not available", {"missing": ["no_sample"]}
        )
    return tickets


# -- reads ---------------------------------------------------------------------------------------


def _run_row(reader: Reader, run_id: str | None = None) -> sqlite3.Row | None:
    """The given run, else the open one, else the latest removed one."""
    if run_id is not None:
        return reader.query_one("SELECT * FROM tutorial_runs WHERE id = ?", (run_id,))
    return reader.query_one(
        "SELECT * FROM tutorial_runs ORDER BY archived_at IS NOT NULL, started_at DESC, rowid DESC"
        " LIMIT 1"
    )


def sample_ticket_id(reader: Reader, run_id: str) -> str | None:
    """The run's sample ticket: the first one its seed made."""
    row = reader.query_one(
        "SELECT t.id FROM tutorial_run_tickets rt JOIN tickets t ON t.id = rt.ticket_id"
        " WHERE rt.run_id = ? AND rt.seeded = 1 ORDER BY t.number LIMIT 1",
        (run_id,),
    )
    return None if row is None else str(row["id"])


def steps_done(reader: Reader, run: sqlite3.Row) -> dict[str, bool]:
    """Which lines of the checklist the server has seen, from the events of the run's tickets made
    by the person who started it (an agent's, an import's or another person's change nothing)."""
    run_id, who = str(run["id"]), str(run["started_by"])
    sample = sample_ticket_id(reader, run_id)

    def moved(to: str, after: int = 0) -> int | None:
        """The first `ticket.moved` of the sample ticket `to` a column, after event `after`."""
        row = reader.query_one(
            "SELECT min(seq) AS seq FROM events WHERE ticket_id = ? AND type = 'ticket.moved'"
            " AND actor_id = ? AND json_extract(payload, '$.to') = ? AND seq > ?",
            (sample, who, to, after),
        )
        return None if row is None or row["seq"] is None else int(row["seq"])

    def own(event_type: str) -> bool:
        return (
            reader.query_one(
                "SELECT 1 FROM events e JOIN tutorial_run_tickets rt ON rt.ticket_id = e.ticket_id"
                " WHERE rt.run_id = ? AND e.type = ? AND e.actor_id = ? LIMIT 1",
                (run_id, event_type, who),
            )
            is not None
        )

    created = reader.query_one(
        "SELECT 1 FROM events e JOIN tutorial_run_tickets rt ON rt.ticket_id = e.ticket_id"
        " JOIN tickets t ON t.id = e.ticket_id"
        " WHERE rt.run_id = ? AND rt.seeded = 0 AND e.type = 'ticket.created' AND e.actor_id = ?"
        " AND t.created_by = ? LIMIT 1",
        (run_id, who, who),
    )
    review = moved("review") if sample else None
    return {
        "seen": run["seen_at"] is not None,
        "planned": sample is not None and moved("planned") is not None,
        "comment": own("comment.created"),
        "create": created is not None,
        "done": review is not None and moved("done", review) is not None,
    }


def view(reader: Reader) -> dict[str, Any]:
    """`{run}`: null before the first run, else the open run, else the latest removed one."""
    row = _run_row(reader)
    if row is None:
        return {"run": None}
    project = reader.query_one(
        "SELECT slug, key, name FROM projects WHERE id = ?", (row["project_id"],)
    )
    assert project is not None
    count = reader.query_one(
        "SELECT count(*) AS n FROM tutorial_run_tickets WHERE run_id = ?", (row["id"],)
    )
    sample = sample_ticket_id(reader, str(row["id"]))
    key = reader.query_one("SELECT key FROM tickets WHERE id = ?", (sample,)) if sample else None
    done = steps_done(reader, row)
    return {
        "run": {
            "id": row["id"],
            "projectSlug": project["slug"],
            "projectKey": project["key"],
            "sampleKey": None if key is None else key["key"],
            "startedAt": row["started_at"],
            "removedAt": row["archived_at"],
            "tickets": 0 if count is None else int(count["n"]),
            "complete": all(done.values()),
            "steps": [{"id": step, "done": done[step]} for step in STEPS],
        }
    }


def fact(reader: Reader) -> list[str]:
    """The onboarding step is ready once a run has all its lines done (a removed run still counts:
    its events are kept)."""
    runs = reader.query("SELECT * FROM tutorial_runs")
    if not runs:
        return ["no_run"]
    if any(all(steps_done(reader, run).values()) for run in runs):
        return []
    return ["not_finished"]


# -- writes --------------------------------------------------------------------------------------


def _lead_id(tx: Any) -> str:
    """The crewhub lead agent, else the Inbox's lead; never a name."""
    row = tx.query_one(
        "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
        " AND successor_id IS NULL"
    )
    if row is not None:
        return str(row["principal_id"])
    inbox = tx.query_one("SELECT lead_id FROM projects WHERE slug = 'inbox'")
    if inbox is None:
        raise ApiError("step_not_ready", "No lead for the sample project", {"missing": ["no_lead"]})
    return str(inbox["lead_id"])


def _free_names(tx: Any) -> tuple[str, str]:
    taken_slugs = {str(r["slug"]) for r in tx.query("SELECT slug FROM projects")}
    keys = all_keys(tx)
    for n in range(1, 1000):
        slug = "tutorial" if n == 1 else f"tutorial-{n}"
        key = "TUT" if n == 1 else f"TUT{n}"
        if slug not in taken_slugs and key not in keys:
            return slug, key
    raise ApiError("exists", "No free name for the sample project")


def start(db: Database, bus: Bus | None, *, actor_id: str, config_dir: Path) -> dict[str, Any]:
    """Make the sample project and its tickets in one transaction. 409 `exists` while a run is
    open."""
    sample = load_sample(config_dir)
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True)
        if tx.query_one("SELECT 1 FROM tutorial_runs WHERE archived_at IS NULL"):
            raise ApiError("exists", "A tutorial is already running")
        slug, key = _free_names(tx)
        run_id = new_id(PREFIXES["tutorial_run"])
        project_id = create_project_tx(
            tx,
            action=OWN_STATE,  # the tutorial is somebody's own, its tickets too
            slug=slug,
            key=key,
            name="Tutorial",
            lead_id=_lead_id(tx),
            actor_id=actor_id,
            description="A sample project to try the board. It can be removed again.",
        )
        now = now_iso()
        tx.execute(
            "INSERT INTO tutorial_runs (id, project_id, started_by, started_at)"
            " VALUES (?, ?, ?, ?)",
            (run_id, project_id, actor_id, now),
        )
        # From here every ticket of the project is a run ticket: the trigger joins it.
        tx.execute("UPDATE projects SET tutorial_run_id = ? WHERE id = ?", (run_id, project_id))
        for item in sample:
            ticket = create_ticket_in_tx(
                tx,
                actor_id=SEED_ACTOR,
                project=slug,
                title=item.title,
                body_text=item.body,
                kind=item.kind,
                priority=item.priority,
                status=item.status,
                seed_id=item.seed_id,
                creation_road="tutorial",
            )
            tx.execute(
                "UPDATE tutorial_run_tickets SET seeded = 1 WHERE run_id = ? AND ticket_id = ?",
                (run_id, ticket["id"]),
            )
    return view(db)


def seen(db: Database, bus: Bus | None, *, actor_id: str) -> dict[str, Any]:
    """The person who started the open run opened its sample ticket: line 1. Anybody else's call,
    and a second call, change nothing. 404 without an open run."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True)
        row = tx.query_one("SELECT * FROM tutorial_runs WHERE archived_at IS NULL")
        if row is None:
            raise ApiError("not_found", "There is no open tutorial")
        if row["seen_at"] is None and str(row["started_by"]) == actor_id:
            tx.execute("UPDATE tutorial_runs SET seen_at = ? WHERE id = ?", (now_iso(), row["id"]))
    return view(db)


def remove(db: Database, bus: Bus | None, *, actor_id: str) -> dict[str, Any]:
    """Archive the open run's tickets and project, and nothing else. 404 without an open run."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True)
        row = tx.query_one("SELECT * FROM tutorial_runs WHERE archived_at IS NULL")
        if row is None:
            raise ApiError("not_found", "There is no open tutorial")
        run_id = str(row["id"])
        project_id = str(row["project_id"])
        tickets = tx.query(
            "SELECT t.* FROM tickets t JOIN tutorial_run_tickets rt ON rt.ticket_id = t.id"
            " WHERE rt.run_id = ? AND t.archived_at IS NULL AND t.project_id = ?"
            " AND t.parent_id IS NULL",  # a parent archives its subtasks with it (CL-111)
            (run_id, project_id),
        )
        removal = TutorialRemoval(tx, actor_id, run_id, project_id)
        batch = new_id(PREFIXES["ticket"])
        for ticket in tickets:
            archive_ticket_tx(
                tx,
                ticket,
                actor_id,
                reason="tutorial_removed",
                batch_id=batch,
                batch_size=len(tickets),
                tutorial_removal=removal,
            )
        busy = project_busy(tx, project_id)
        if busy["draftRelease"] is not None:
            raise ApiError("project_busy", "The project still has work in flight", busy)
        now = now_iso()
        # the run closes first: only then may the project be archived (trg_tutorial_project_stays)
        tx.execute("UPDATE tutorial_runs SET archived_at = ? WHERE id = ?", (now, run_id))
        tx.execute(
            "UPDATE projects SET archived_at = ?, archived_by = ?, revision = revision + 1,"
            " updated_at = ? WHERE id = ?",
            (now, actor_id, now, project_id),
        )
        request_ends.project_switched(tx, project_id, on=False)
        # as for every archive (`projects.archive_in_tx`): the lead's triage role ends with it
        lead_triage.follow(
            tx, project_id, actor_id=actor_id, trigger="archive", action=CREATE_ARCHIVE
        )
        delegations.emit(
            tx,
            "project.archived",
            actor_id=actor_id,
            project_id=project_id,
            payload={
                "changed": ["archivedAt"],
                "old": {"archivedAt": None},
                "new": {"archivedAt": now},
            },
        )
    return view(db)
