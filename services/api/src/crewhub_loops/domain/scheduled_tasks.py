"""Scheduled tasks (CL-497 S2, S3): per project, "run this instruction on this schedule". S2
STORES and SHOWS them, S3 adds the proposal road (a lead proposes, an admin opens or
declines); NOTHING RUNS: there is no sweep, no run and no delivery in this module (slice S4). Note:
`docs/notes/cl497-scheduled-tasks.md`, whose section 0a/0b decisions win.

What is here: ONE validator (`validate`, used by create and update), the store (list, create, update
with a compare-and-swap, soft delete), the per-project switch, the runs list (empty until S4) and
the emergency-brake reading (`features.scheduled_tasks_paused`, consulted by S4). Every change is
ONE transaction: the row, its revision (append-only) and its audit entry (ids, names and small
values, never the instruction).

Who writes: an admin, checked in the route AND again here (`_require_admin`). Others read.
A task's `agent` is a lead of the project (`@lead` or an id) and nothing else: builders have no
identity of their own, only the shared read-only key (CL-120), so they cannot run a task yet (note
4.6, a named follow-up). A task is runnable only through an admin's save: every save here sets
`saved_by`; a lead's proposal (S3) has none.

The caps the validator enforces (note 0b): at most 20 tasks per project, at most 60 runs an hour per
task, and a project whose `on` tasks could together exceed 2000 runs a day is refused. The sweep
enforces the same caps on what ACTUALLY ran (S4).
"""

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, features, removed_agents, role_asks, schedule
from crewhub_loops.domain.automations import Problem, display_name
from crewhub_loops.domain.automations import _agent_problem as lead_problem
from crewhub_loops.domain.automations import _is_plain as is_plain_line
from crewhub_loops.domain.automations import _may_propose as may_propose
from crewhub_loops.domain.beside import Beside, NoAnswerError, Question, known
from crewhub_loops.domain.common import Reader, clip, get_principal
from crewhub_loops.domain.deliveries import (
    PROJECT_ARCHIVED,
    RECIPIENT_INELIGIBLE,
    _lane_seen_fresh,
    _pointer_project,
    lead_ineligible,
    one_line,
    recipient_session,
    settle_obsolete,
)
from crewhub_loops.domain.delivery_kind_base import BaseKind, StartChecks
from crewhub_loops.domain.in_time import InTime
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.reports import refuse_key_like
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

log = logging.getLogger(__name__)

STATES = ("draft", "on", "off")  # `proposed` / `declined` belong to the proposal road (S3)
PRODUCE = ("ticket", "report", "chat")  # what a run may make: accounting and the brief, not a right
NAME_MAX = 60
INSTRUCTION_MAX = 2000
PER_PROJECT = 20
RUNS_PER_HOUR_MAX = 60
RUNS_PER_PROJECT_DAY_MAX = 2000
PROPOSAL_REASON_MAX = 160
PROPOSALS_OPEN_PER_LEAD = 5
PROPOSALS_OPEN_PER_PROJECT = 20  # all leads together
PROPOSALS_PER_DAY = 10
RUNS_LIST_MAX = 50  # the history the tab keeps in view (note 4.5)
LEAD = "@lead"
BUILDER_PREFIX = "builder:"  # CL-497 S5c: `builder:dev-3` runs on a worker lane (note cl497-s5c)
# known looser copy: a lane name up to 40, not the 32 of an agent's name; held by
# test_name_copies_pinned.py. A 33 to 40 character name passes here, then finds no running
# lane (observed names are at most 32): the task is refused with agent_unknown
_LANE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_SKILL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_BODY_KEYS = {
    "name",
    "state",
    "agent",
    "instruction",
    "skill",
    "schedule",
    "mayProduce",
    "mcpNames",
}


@dataclass
class Checked:
    """A validated task body (canonical key order) and every problem found."""

    body: dict[str, Any]
    problems: list[Problem] = field(default_factory=list)


@cache
def zone() -> ZoneInfo:
    """The install's ONE zone (note 3.1), read once."""
    return schedule.install_zone()


def limits() -> dict[str, Any]:
    """The closed vocabulary and the limits: ONE text for the validator and the page."""
    return {
        "version": 1,
        "states": list(STATES),
        "scheduleKinds": list(schedule.KINDS),
        "days": list(schedule.DAYS),
        "produce": list(PRODUCE),
        "nameMax": NAME_MAX,
        "instructionMax": INSTRUCTION_MAX,
        "perProject": PER_PROJECT,
        "runsPerHourMax": RUNS_PER_HOUR_MAX,
        "runsPerProjectDayMax": RUNS_PER_PROJECT_DAY_MAX,
        "zone": str(zone()),
    }


def refusal(problems: list[Problem]) -> ApiError:
    return ApiError(
        "validation_error",
        "The scheduled task cannot be saved: " + "; ".join(p.message for p in problems[:3]),
        {"errors": [p.out() for p in problems]},
    )


# -- the one validator ---------------------------------------------------------------------------


def _is_text(text: str) -> bool:
    """Plain text that may span lines: no control character but a newline or a tab, no NUL."""
    return all(ch.isprintable() or ch in "\n\t" for ch in text)


def builder_principal(reader: Reader) -> str | None:
    """The shared read-only builder agent (CL-120): the recipient of a builder run's delivery."""
    row = reader.query_one(
        "SELECT principal_id FROM agents WHERE is_builder_reader = 1 AND disabled = 0 LIMIT 1"
    )
    return None if row is None else str(row["principal_id"])


_MEMBER_LEAD_SQL = (
    "a.role = 'lead' AND a.disabled = 0 AND a.external = 0 AND (a.principal_id = p.lead_id"
    " OR EXISTS (SELECT 1 FROM agent_projects ap WHERE ap.agent_id = a.principal_id"
    " AND ap.project_id = p.id))"
)  # an enabled lead that leads this project or is a member of it (`p` and `a` in the query)


def _builder_basics(reader: Reader, project_id: str, lane: str) -> tuple[str, str] | None:
    if _LANE.fullmatch(lane) is None:
        return "agent_unknown", f"'{lane}' is not a builder lane name"
    if reader.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (lane,)) is not None:
        return "agent_unknown", f"'{lane}' is an agent, not a builder lane: name a lead as it is"
    builder = builder_principal(reader)
    if builder is None:
        return "agent_unknown", "There is no builder key on this installation"
    member = reader.query_one(
        "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?", (builder, project_id)
    )
    if member is None:
        return "agent_not_in_project", "The builders are not members of this project"
    return None


def builder_lane_target(
    reader: Reader, project_id: str, lane: str, *, strict: bool = True
) -> tuple[str | None, tuple[str, str] | None]:
    """(session, problem) for the worker lane of a builder task in this project: a plain lane name
    that is NOT an agent, the shared builder key a member of the project, and the lane observed in
    the session of an enabled lead of this project. The SESSION is the one the lane was validated
    against: a run stores the (lane, session) pair and routes only on it, so a lane of the same
    name in another project's session is never the target. `strict` (the save) also wants the
    lane not `gone`; the sweep asks non-strictly, because a lane that went away is
    `agent_not_running`, not a changed task."""
    basics = _builder_basics(reader, project_id, lane)
    if basics is not None:
        return None, basics
    seen = reader.query_one(
        "SELECT o.session, o.status FROM lane_observations o JOIN agents a"  # noqa: S608
        " ON a.herdr_session = o.session JOIN projects p ON p.id = ?"
        f" WHERE o.name = ? AND {_MEMBER_LEAD_SQL} ORDER BY o.received_at DESC LIMIT 1",
        (project_id, lane),
    )
    if seen is None or (strict and seen["status"] == "gone"):
        return None, (
            "agent_unknown",
            f"No lane '{lane}' is running in a lead's session of this project",
        )
    return str(seen["session"]), None


def builder_lane_problem(
    reader: Reader, project_id: str, lane: str, *, strict: bool = True
) -> tuple[str, str] | None:
    return builder_lane_target(reader, project_id, lane, strict=strict)[1]


def builder_pair_problem(
    reader: Reader, project_id: str, lane: str, session: str | None
) -> tuple[str, str] | None:
    """The STRICT live check of a run's stored (lane, session) pair, for the claim, `start` and
    `finish`: the builders are still members, the pair has a live (not `gone`) observation, and
    the session still belongs to an enabled lead of this project. `lane_gone` otherwise."""
    basics = _builder_basics(reader, project_id, lane)
    if basics is not None:
        return basics
    seen = (
        None
        if session is None
        else reader.query_one(
            "SELECT o.status FROM lane_observations o JOIN agents a ON a.herdr_session = o.session"  # noqa: S608
            " JOIN projects p ON p.id = ?"
            f" WHERE o.name = ? AND o.session = ? AND {_MEMBER_LEAD_SQL}"
            " ORDER BY o.received_at DESC LIMIT 1",
            (project_id, lane, session),
        )
    )
    if seen is None or seen["status"] == "gone":
        return "lane_gone", f"The lane '{lane}' is no longer in a lead's session of this project"
    return None


def lane_of_task(task: sqlite3.Row) -> str | None:
    agent = str(task["agent"])
    return agent[len(BUILDER_PREFIX) :] if agent.startswith(BUILDER_PREFIX) else None


def _check_agent(reader: Reader, project_id: str, raw: Any, problems: list[Problem]) -> str:
    if not isinstance(raw, str) or not raw:
        problems.append(Problem("agent", "agent_unknown", "Name the agent: a lead, or @lead"))
        return ""
    if raw.startswith(BUILDER_PREFIX):
        found = builder_lane_problem(reader, project_id, raw[len(BUILDER_PREFIX) :])
        if found is not None:
            problems.append(Problem("agent", found[0], found[1]))
        return raw
    if raw != LEAD:
        row = reader.query_one("SELECT role FROM agents WHERE principal_id = ?", (raw,))
        if row is not None and row["role"] != "lead":
            problems.append(
                Problem(
                    "agent",
                    "agent_not_lead",
                    f"{raw} is not a lead: scheduled tasks run on leads for now",
                )
            )
            return raw
    found = lead_problem(reader, project_id, raw)
    if found is not None:
        problems.append(Problem("agent", found[0], found[1]))
    return raw


def _check_produce(raw: Any, problems: list[Problem]) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or any(item not in PRODUCE for item in raw):
        problems.append(
            Problem(
                "mayProduce", "produce_unknown", f"mayProduce lists some of {', '.join(PRODUCE)}"
            )
        )
        return []
    return [kind for kind in PRODUCE if kind in raw]


@dataclass(frozen=True)
class TaskFacts:
    """The lengths and numbers a task is judged by. No name, no instruction, no agent."""

    name_length: int  # without the spaces around it; 0: there is no name
    name_plain: bool
    instruction_length: int  # 0: there is none
    instruction_plain: bool
    on_builder: bool
    may_produce: int
    other_tasks: int
    runs_per_hour: int  # in its busiest hour; 0: the schedule itself is refused
    runs_per_day: int  # with every other task that is on; 0: this one is not on
    name_max: int = NAME_MAX
    instruction_max: int = INSTRUCTION_MAX
    tasks_max: int = PER_PROJECT
    hour_max: int = RUNS_PER_HOUR_MAX
    day_max: int = RUNS_PER_PROJECT_DAY_MAX


@dataclass(frozen=True)
class ProposalFacts:
    open_of_lead: int
    today_of_lead: int
    open_in_project: int
    open_of_lead_max: int = PROPOSALS_OPEN_PER_LEAD
    today_of_lead_max: int = PROPOSALS_PER_DAY
    open_in_project_max: int = PROPOSALS_OPEN_PER_PROJECT


def _task_codes(f: TaskFacts) -> dict[str, bool]:
    return {
        "name_invalid": not (1 <= f.name_length <= f.name_max and f.name_plain),
        "instruction_missing": f.instruction_length == 0,
        "instruction_too_long": f.instruction_length > f.instruction_max,
        "instruction_not_plain": 0 < f.instruction_length <= f.instruction_max
        and not f.instruction_plain,
        "builder_produces_nothing": f.on_builder and f.may_produce > 0,
        "too_many_tasks": f.runs_per_hour > 0 and f.other_tasks >= f.tasks_max,
        "task_hourly_cap": f.runs_per_hour > f.hour_max,
        "project_daily_cap": f.runs_per_hour > 0 and f.runs_per_day > f.day_max,
    }


def task_rules(f: TaskFacts) -> tuple[str, ...]:
    """Every rule of lengths and numbers that a task breaks, by its code. The built-in plugin holds
    the same rules (`plugins/scheduled-tasks`), and is asked at every save (`Decider.ask_rules`)."""
    return tuple(code for code, is_broken in _task_codes(f).items() if is_broken)


def _proposal_codes(f: ProposalFacts) -> dict[str, bool]:
    return {
        "open": f.open_of_lead >= f.open_of_lead_max,
        "day": f.today_of_lead >= f.today_of_lead_max,
        "project": f.open_in_project >= f.open_in_project_max,
    }


def proposal_rules(f: ProposalFacts) -> tuple[str, ...]:
    return tuple(code for code, is_broken in _proposal_codes(f).items() if is_broken)


def _rule_problem(code: str, f: TaskFacts) -> Problem:
    path, text = {
        "name_invalid": ("name", f"A name is 1 to {NAME_MAX} plain characters"),
        "instruction_missing": ("instruction", "Write what the agent must do"),
        "instruction_too_long": (
            "instruction",
            f"The instruction is at most {INSTRUCTION_MAX} characters",
        ),
        "instruction_not_plain": ("instruction", "Write plain text: no control characters"),
        "builder_produces_nothing": (
            "mayProduce",
            "A builder run makes nothing: it reads, then finishes with a summary",
        ),
        "too_many_tasks": ("", f"A project has at most {PER_PROJECT} scheduled tasks"),
        "task_hourly_cap": ("schedule", f"A task runs at most {RUNS_PER_HOUR_MAX} times an hour"),
        "project_daily_cap": (
            "state",
            f"The tasks that are on could run {f.runs_per_day} times a day; a project allows"
            f" {RUNS_PER_PROJECT_DAY_MAX}",
        ),
    }[code]
    return Problem(path, code, text)


def _load(
    reader: Reader, project_id: str, spec: dict[str, Any], state: str, editing: str | None
) -> tuple[int, int, int]:
    """The other tasks of the project, this one's runs in its busiest hour, and the runs a day of
    everything that is on (0 when this one is not)."""
    others = [
        r
        for r in reader.query(
            "SELECT id, state, schedule_json FROM scheduled_tasks WHERE project_id = ?"
            " AND deleted_at IS NULL AND state IN ('draft', 'on', 'off')",
            (project_id,),
        )
        if r["id"] != editing
    ]
    if not spec:
        return len(others), 0, 0
    per_day = 0
    if state == "on":
        per_day = schedule.runs_per_day(spec) + sum(
            schedule.runs_per_day(json.loads(r["schedule_json"]))
            for r in others
            if r["state"] == "on"
        )
    per_hour = -(-3600 // schedule.interval_seconds(spec))  # rounded up
    return len(others), per_hour, per_day


def validate(
    tx: Tx,
    project: sqlite3.Row,
    raw: Any,
    skills_dir: Path,
    *,
    editing: str | None = None,
    decider: "Decider | None" = None,
) -> Checked:
    """The ONE validator for a task body, with its caps. Every problem has a path, a stable code
    and a sentence. Core reads the shape, the agent, the skill and the schedule; the rules of
    lengths and numbers are `task_rules`, which the built-in plugin is asked too."""
    if not isinstance(raw, dict):
        return Checked({}, [Problem("", "body_invalid", "Send the task as an object")])
    unknown = [
        Problem(str(key), "unknown_field", f"'{key}' is not a field of a scheduled task")
        for key in sorted(set(raw) - _BODY_KEYS, key=str)
    ]
    project_id = str(project["id"])
    given = raw.get("name")
    name = given if isinstance(given, str) else ""
    state, of_state = raw.get("state", "draft"), []
    if state not in STATES:
        of_state = [Problem("state", "state_invalid", f"state is one of {', '.join(STATES)}")]
        state = "draft"
    of_agent: list[Problem] = []
    agent = _check_agent(tx, project_id, raw.get("agent"), of_agent)
    instruction = raw.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        instruction = ""
    skill, of_skill = raw.get("skill"), []
    if skill is not None and (
        not isinstance(skill, str)
        or _SKILL.fullmatch(skill) is None
        or not (skills_dir / skill / "skill.json").is_file()
    ):
        of_skill = [Problem("skill", "skill_unknown", f"There is no reviewed skill '{skill}'")]
        skill = None
    spec, spec_problems = schedule.check(raw.get("schedule"))
    of_produce: list[Problem] = []
    produce = _check_produce(raw.get("mayProduce"), of_produce)
    of_mcp = []
    if raw.get("mcpNames") not in (None, []):
        of_mcp = [
            Problem(
                "mcpNames", "mcp_later", "MCP server names are not supported yet (a later slice)"
            )
        ]
    others, per_hour, per_day = _load(tx, project_id, spec, state, editing)
    facts = TaskFacts(
        name_length=len(name.strip()),
        name_plain=name.isprintable(),
        instruction_length=len(instruction),
        instruction_plain=_is_text(instruction),
        on_builder=agent.startswith(BUILDER_PREFIX),
        may_produce=len(produce),
        other_tasks=others,
        runs_per_hour=per_hour,
        runs_per_day=per_day,
    )
    broken = task_rules(facts)
    if decider is not None:
        decider.ask_rules(tx, facts, broken)
    rules = {code: _rule_problem(code, facts) for code in broken}

    def of(*codes: str) -> list[Problem]:
        return [rules[code] for code in codes if code in rules]

    problems = [  # in the order of the form: the first three are the sentence a person reads
        *unknown,
        *of("name_invalid"),
        *of_state,
        *of_agent,
        *of("instruction_missing", "instruction_too_long", "instruction_not_plain"),
        *of_skill,
        *(Problem(*p) for p in spec_problems),
        *of_produce,
        *of("builder_produces_nothing"),
        *of_mcp,
        *of("too_many_tasks", "task_hourly_cap", "project_daily_cap"),
    ]
    body: dict[str, Any] = {
        "name": "" if "name_invalid" in rules else name.strip(),
        "state": state,
        "agent": agent,
        "instruction": instruction.strip(),
        "skill": skill,
        "schedule": spec,
        "mayProduce": produce,
        "mcpNames": [],
    }
    return Checked(body, problems)


# -- reading -------------------------------------------------------------------------------------


def view(row: sqlite3.Row, slug: str) -> dict[str, Any]:
    """ScheduledTaskOut."""
    spec = json.loads(row["schedule_json"])
    return {
        "id": row["id"],
        "projectSlug": slug,
        "name": row["name"],
        "state": row["state"],
        "agent": row["agent"],
        "instruction": row["instruction"],
        "skill": row["skill"],
        "schedule": spec,
        "scheduleText": schedule.describe(spec),
        "mayProduce": json.loads(row["may_produce_json"]),
        "mcpNames": json.loads(row["mcp_names_json"]),
        "fast": bool(row["fast"]),
        "lastRunAt": row["last_run_at"],
        "nextRunAt": row["next_run_at"],
        "version": row["version"],
        "savedBy": row["saved_by"],
        "savedAt": row["saved_at"],
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedBy": row["updated_by"],
        "updatedAt": row["updated_at"],
        "deletedAt": row["deleted_at"],
        "proposedBy": row["proposed_by"],
        "reason": row["proposal_reason"],
        "changeOf": row["change_of"],
    }


def get_project(reader: Reader, slug: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM projects WHERE slug = ?", (slug,))
    if row is None:
        raise ApiError("not_found", "Project not found")
    return row


def _with_removed(reader: Reader, shown: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return removed_agents.with_removed(reader, "scheduled_task_revisions", shown, _agents)


def _agents(shown: dict[str, Any]) -> set[str]:
    return {str(shown["agent"])}


def list_tasks(reader: Reader, project: sqlite3.Row) -> list[dict[str, Any]]:
    rows = reader.query(
        "SELECT * FROM scheduled_tasks WHERE project_id = ? AND deleted_at IS NULL"
        " AND state IN ('draft', 'on', 'off') ORDER BY created_at, id",
        (project["id"],),
    )
    counts = counts_of(reader, [str(r["id"]) for r in rows], utcnow())
    shown = [{**view(r, str(project["slug"])), "counts": counts[str(r["id"])]} for r in rows]
    return _with_removed(reader, shown)


def settings(reader: Reader, project_id: str) -> dict[str, Any]:
    row = reader.query_one(
        "SELECT * FROM scheduled_tasks_settings WHERE project_id = ?", (project_id,)
    )
    if row is None:
        return {"enabled": False, "version": 0, "updatedBy": None, "updatedAt": None}
    return {
        "enabled": bool(row["enabled"]),
        "version": row["version"],
        "updatedBy": row["updated_by"],
        "updatedAt": row["updated_at"],
    }


def runs_of(reader: Reader, project: sqlite3.Row, task_id: str) -> list[dict[str, Any]]:
    """The newest slots of one task (empty until slice S4 writes any)."""
    task = reader.query_one(
        "SELECT id FROM scheduled_tasks WHERE id = ? AND project_id = ? AND deleted_at IS NULL",
        (task_id, project["id"]),
    )
    if task is None:
        raise ApiError("not_found", "Scheduled task not found")
    rows = reader.query(
        "SELECT * FROM scheduled_task_runs WHERE task_id = ? ORDER BY due_at DESC LIMIT ?",
        (task_id, RUNS_LIST_MAX),
    )
    outputs: dict[str, list[dict[str, Any]]] = {}
    if rows:
        marks = ", ".join("?" for _ in rows)
        for o in reader.query(
            "SELECT o.run_id, o.kind, o.ref_id, t.key AS ticket_key,"  # noqa: S608
            " rp.number AS report_number FROM scheduled_run_outputs o"
            " LEFT JOIN tickets t ON o.kind = 'ticket' AND t.id = o.ref_id"
            " LEFT JOIN reports rp ON o.kind = 'report' AND rp.id = o.ref_id"
            f" WHERE o.run_id IN ({marks}) ORDER BY o.created_at",
            tuple(r["id"] for r in rows),
        ):
            outputs.setdefault(str(o["run_id"]), []).append(
                {
                    "kind": o["kind"],
                    "id": o["ref_id"],
                    "key": o["ticket_key"] if o["kind"] == "ticket" else o["report_number"],
                }
            )
    return [
        {
            "id": r["id"],
            "taskId": r["task_id"],
            "dueAt": r["due_at"],
            "state": r["state"],
            "reason": r["reason"],
            "note": r["note"],
            "startedAt": r["started_at"],
            "finishedAt": r["finished_at"],
            "summary": r["summary"],
            "tickets": r["tickets"],
            "reports": r["reports"],
            "chats": r["chats"],
            "outputs": outputs.get(str(r["id"]), []),
        }
        for r in rows
    ]


# -- writing -------------------------------------------------------------------------------------


def _require_admin(principal: Principal) -> None:
    """The route checked it; the domain checks again: a person who is an admin writes."""
    if not principal.is_admin:
        raise ApiError("forbidden", "Admin only")


def _revision(tx: Tx, task_id: str, version: int, actor: str, before: Any, after: Any) -> None:
    tx.execute(
        "INSERT INTO scheduled_task_revisions (task_id, version, actor_id, ts, before_json,"
        " after_json) VALUES (?, ?, ?, ?, ?, ?)",
        (
            task_id,
            version,
            actor,
            now_iso(),
            None if before is None else dumps(before),
            None if after is None else dumps(after),
        ),
    )


def _live(tx: Tx, project_id: str, task_id: str) -> sqlite3.Row:
    row = tx.query_one(
        "SELECT * FROM scheduled_tasks WHERE id = ? AND project_id = ? AND deleted_at IS NULL"
        " AND state IN ('draft', 'on', 'off')",
        (task_id, project_id),
    )
    if row is None:
        raise ApiError("not_found", "Scheduled task not found")
    return row


def _stale(row: sqlite3.Row) -> ApiError:
    return ApiError(
        "version_conflict",
        "The scheduled task changed since it was loaded",
        {"currentVersion": row["version"]},
    )


def _next_run_at(body: dict[str, Any]) -> str | None:
    """The first slot after this save, for a task that is `on`; none otherwise."""
    if body["state"] != "on":
        return None
    moment = utcnow()
    return to_iso(
        schedule.next_run(
            body["schedule"],
            after=moment,
            anchor=moment.replace(second=0, microsecond=0),
            zone=zone(),
        )
    )


def _create_task(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    raw: Any,
    skills_dir: Path,
    decider: "Decider | None" = None,
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        checked = validate(tx, project, raw, skills_dir, decider=decider)
        if checked.problems:
            raise refusal(checked.problems)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        body = checked.body
        task_id = new_id(PREFIXES["scheduled_task"])
        now = now_iso()
        tx.execute(
            "INSERT INTO scheduled_tasks (id, project_id, name, state, agent, instruction, skill,"
            " schedule_json, fast, may_produce_json, mcp_names_json, next_run_at, version,"
            " saved_by, saved_at, created_by, created_at, updated_by, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, 1, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                project["id"],
                body["name"],
                body["state"],
                body["agent"],
                body["instruction"],
                body["skill"],
                dumps(body["schedule"]),
                int(schedule.is_fast(body["schedule"])),
                dumps(body["mayProduce"]),
                _next_run_at(body),
                principal.id,
                now,
                principal.id,
                now,
                principal.id,
                now,
            ),
        )
        row = _live(tx, str(project["id"]), task_id)
        _revision(tx, task_id, 1, principal.id, None, view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="scheduled_tasks.create",
            target_id=task_id,
            evidence={
                "taskId": task_id,
                "name": body["name"],
                "state": body["state"],
                "agent": body["agent"],
                "schedule": schedule.describe(body["schedule"]),
            },
            outcome="created",
        )
        return view(row, slug)


def _update_task(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    task_id: str,
    version: int,
    raw: Any,
    skills_dir: Path,
    decider: "Decider | None" = None,
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _live(tx, str(project["id"]), task_id)
        if old["version"] != version:
            raise _stale(old)
        checked = validate(tx, project, raw, skills_dir, editing=task_id, decider=decider)
        if checked.problems:
            raise refusal(checked.problems)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        body = checked.body
        now = now_iso()
        tx.execute(
            "UPDATE scheduled_tasks SET name = ?, state = ?, agent = ?, instruction = ?,"
            " skill = ?, schedule_json = ?, fast = ?, may_produce_json = ?, next_run_at = ?,"
            " saved_by = ?, saved_at = ?, version = version + 1, updated_by = ?, updated_at = ?"
            " WHERE id = ?",
            (
                body["name"],
                body["state"],
                body["agent"],
                body["instruction"],
                body["skill"],
                dumps(body["schedule"]),
                int(schedule.is_fast(body["schedule"])),
                dumps(body["mayProduce"]),
                _next_run_at(body),
                principal.id,
                now,
                principal.id,
                now,
                task_id,
            ),
        )
        row = _live(tx, str(project["id"]), task_id)
        before, after = view(old, slug), view(row, slug)
        changed = [
            k
            for k in ("name", "state", "agent", "instruction", "skill", "schedule", "mayProduce")
            if before[k] != after[k]
        ]
        _revision(tx, task_id, row["version"], principal.id, before, after)
        small = {"name", "state", "agent", "skill"}
        audit.record(
            tx,
            actor_id=principal.id,
            action="scheduled_tasks.update",
            target_id=task_id,
            evidence={
                "taskId": task_id,
                "name": after["name"],
                "changed": changed,
                "before": {k: before[k] for k in changed if k in small}
                | ({"schedule": before["scheduleText"]} if "schedule" in changed else {}),
                "after": {k: after[k] for k in changed if k in small}
                | ({"schedule": after["scheduleText"]} if "schedule" in changed else {}),
                "version": row["version"],
            },
            outcome="updated",
        )
        return after


def delete_task(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    task_id: str,
    version: int,
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _live(tx, str(project["id"]), task_id)
        if old["version"] != version:
            raise _stale(old)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        now = now_iso()
        tx.execute(
            "UPDATE scheduled_tasks SET deleted_at = ?, next_run_at = NULL, version = version + 1,"
            " updated_by = ?, updated_at = ? WHERE id = ?",
            (now, principal.id, now, task_id),
        )
        row = tx.query_one("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,))
        assert row is not None
        _revision(tx, task_id, row["version"], principal.id, view(old, slug), view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="scheduled_tasks.delete",
            target_id=task_id,
            evidence={"taskId": task_id, "name": old["name"]},
            outcome="deleted",
        )
        return view(row, slug)


def on_for(tx: Reader, name: str) -> list[sqlite3.Row]:
    """The scheduled tasks of an agent that are on, each with its project."""
    return tx.query(
        "SELECT t.*, p.slug FROM scheduled_tasks t JOIN projects p ON p.id = t.project_id"
        " WHERE t.agent = ? AND t.state = 'on' AND t.deleted_at IS NULL ORDER BY p.slug, t.name",
        (name,),
    )


def pause_for_removed_agent(tx: Tx, name: str, *, actor_id: str) -> tuple[list[str], list[str]]:
    """The removal of an agent, in its transaction: each scheduled task of it that is `on` goes
    `off`, and its runs say why; a person chooses who takes it over. The names of these tasks, each
    with its project; and those of the tasks that were not on (off, a draft, a proposal): nothing
    changes there, but they still name the agent."""
    waiting = tx.query(
        "SELECT t.name, p.slug FROM scheduled_tasks t JOIN projects p ON p.id = t.project_id"
        " WHERE t.agent = ? AND t.state IN ('off', 'draft', 'proposed') AND t.deleted_at IS NULL"
        " ORDER BY p.slug, t.name",
        (name,),
    )
    paused = []
    for old in on_for(tx, name):
        _pause(tx, old, name, utcnow(), actor_id)
        paused.append(f"{old['name']} ({old['slug']})")
    return paused, [f"{t['name']} ({t['slug']})" for t in waiting]


def _pause(tx: Tx, old: sqlite3.Row, name: str, now: datetime, actor_id: str) -> None:
    """`old` with the slug of its project; `name` is the agent that was removed."""
    task_id, slug = str(old["id"]), str(old["slug"])
    tx.execute(
        "UPDATE scheduled_tasks SET state = 'off', next_run_at = NULL, version = version + 1,"
        " updated_by = ?, updated_at = ? WHERE id = ?",
        (actor_id, to_iso(now), task_id),
    )
    row = tx.query_one("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,))
    assert row is not None
    _revision(tx, task_id, row["version"], actor_id, view(old, slug), view(row, slug))
    why = f"{name} was removed. Choose who takes this over and switch the task on"
    _write_slot(tx, row, now, "agent_unknown", why, None, now)
    audit.record(
        tx,
        actor_id=actor_id,
        action="scheduled_tasks.update",
        target_id=task_id,
        evidence={
            "taskId": task_id,
            "name": old["name"],
            "changed": ["state"],
            "before": {"state": "on"},
            "after": {"state": "off"},
            "version": row["version"],
        },
        outcome="updated",
    )


def put_settings(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    enabled: bool,
    version: int,
    switch: bool = False,
) -> dict[str, Any]:
    """The per-project switch: CAS on `version` (0 = no row yet). Turning it on runs nothing, and
    never for a slot already past."""
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        current = settings(tx, str(project["id"]))
        if current["version"] != version:
            raise ApiError(
                "version_conflict",
                "The switch changed since it was loaded",
                {"currentVersion": current["version"]},
            )
        if switch:  # by the one switch of a feature
            role_asks.ask(tx, principal.id, "project.feature_switch", str(project["id"]))
        else:
            role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        now = now_iso()
        if current["version"] == 0:
            tx.execute(
                "INSERT INTO scheduled_tasks_settings (project_id, enabled, version, updated_by,"
                " updated_at) VALUES (?, ?, 1, ?, ?)",
                (project["id"], int(enabled), principal.id, now),
            )
        else:
            tx.execute(
                "UPDATE scheduled_tasks_settings SET enabled = ?, version = version + 1,"
                " updated_by = ?, updated_at = ? WHERE project_id = ?",
                (int(enabled), principal.id, now, project["id"]),
            )
        after = settings(tx, str(project["id"]))
        audit.record(
            tx,
            actor_id=principal.id,
            action="scheduled_tasks.switch",
            target_id=f"scheduled-tasks-{slug}",
            evidence={"before": current["enabled"], "after": enabled, "version": after["version"]},
            outcome="switched",
        )
        return after


def create_task(db: Database, bus: Bus | None, **kw: Any) -> dict[str, Any]:
    result = _create_task(db, bus, **kw)
    _wake_fast(result)  # after the commit: the fast loop must see the new row
    return result


def update_task(db: Database, bus: Bus | None, **kw: Any) -> dict[str, Any]:
    result = _update_task(db, bus, **kw)
    decider: Decider | None = kw.get("decider")
    if decider is not None:
        decider.saved(str(result["id"]))
    _wake_fast(result)
    return result


# -- S3: a lead PROPOSES (note section 6.1) ------------------------------------------------------


def list_proposals(reader: Reader, project: sqlite3.Row) -> list[dict[str, Any]]:
    """The OPEN proposals of a project, oldest first (declined ones are never listed)."""
    rows = reader.query(
        "SELECT * FROM scheduled_tasks WHERE project_id = ? AND state = 'proposed'"
        " AND deleted_at IS NULL ORDER BY created_at, id",
        (project["id"],),
    )
    return _with_removed(reader, [view(r, str(project["slug"])) for r in rows])


def propose(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    raw: Any,
    reason: Any,
    change_of: Any,
    skills_dir: Path,
    decider: "Decider | None" = None,
) -> dict[str, Any]:
    """Store a proposal: state `proposed`, never active, no `saved_by`, no `next_run_at`. Order:
    standing (403), archived (409), the ONE validator (400 with paths), a retry of an open
    proposal (the same lead, the same content: it is returned, nothing is written), then the caps
    (429: per lead, per lead per day, per project). A
    proposal is judged as a DRAFT: the load cap of the tasks that are on is judged when an admin
    saves it `on`."""
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        if not may_propose(tx, principal, project):
            raise ApiError("forbidden", "Only a lead of this project proposes scheduled tasks")
        require_active_project(tx, str(project["id"]))
        project_id = str(project["id"])
        problems: list[Problem] = []
        body: dict[str, Any] = {}
        if not isinstance(raw, dict):
            problems.append(Problem("task", "body_invalid", "task is an object"))
        else:
            checked = validate(
                tx,
                project,
                {k: v for k, v in raw.items() if k != "state"},
                skills_dir,
                decider=decider,
            )
            body = checked.body
            for p in checked.problems:
                path = "task" if p.path == "" else f"task.{p.path}"
                problems.append(Problem(path, p.code, p.message))
        if (
            not isinstance(reason, str)
            or not is_plain_line(reason)  # the RAW text: a line break or a tab is refused
            or not 1 <= len(reason.strip()) <= PROPOSAL_REASON_MAX
        ):
            problems.append(
                Problem(
                    "reason",
                    "reason_invalid",
                    f"Say why in 1 to {PROPOSAL_REASON_MAX} plain characters",
                )
            )
        if change_of is not None and (
            not isinstance(change_of, str)
            or tx.query_one(
                "SELECT 1 FROM scheduled_tasks WHERE id = ? AND project_id = ?"
                " AND deleted_at IS NULL AND state IN ('draft', 'on', 'off')",
                (change_of, project_id),
            )
            is None
        ):
            problems.append(
                Problem(
                    "changeOf",
                    "change_of_unknown",
                    "changeOf is the id of a scheduled task of this project",
                )
            )
        if problems:
            raise refusal(problems)
        again = tx.query_one(
            "SELECT * FROM scheduled_tasks WHERE project_id = ? AND proposed_by = ?"
            " AND state = 'proposed' AND deleted_at IS NULL AND name = ? AND agent = ?"
            " AND instruction = ? AND skill IS ? AND schedule_json = ? AND may_produce_json = ?"
            " AND proposal_reason = ? AND change_of IS ?",
            (
                project_id,
                principal.id,
                body["name"],
                body["agent"],
                body["instruction"],
                body["skill"],
                dumps(body["schedule"]),
                dumps(body["mayProduce"]),
                str(reason).strip(),
                change_of,
            ),
        )
        if again is not None:  # a retry (the answer was lost): the open one, no second row or audit
            return view(again, slug)
        opened = tx.query_one(
            "SELECT COUNT(*) AS n FROM scheduled_tasks WHERE project_id = ? AND proposed_by = ?"
            " AND state = 'proposed' AND deleted_at IS NULL",
            (project_id, principal.id),
        )
        since = to_iso(utcnow() - timedelta(hours=24))
        today = tx.query_one(
            "SELECT COUNT(*) AS n FROM scheduled_tasks WHERE proposed_by = ? AND created_at >= ?",
            (principal.id, since),
        )
        in_project = tx.query_one(
            "SELECT COUNT(*) AS n FROM scheduled_tasks WHERE project_id = ? AND state = 'proposed'"
            " AND deleted_at IS NULL",
            (project_id,),
        )
        assert opened is not None and today is not None and in_project is not None
        facts = ProposalFacts(opened["n"], today["n"], in_project["n"])
        full = proposal_rules(facts)
        if decider is not None:
            decider.ask_rules(tx, facts, full)
        for cap in full[:1]:
            limit, text = {
                "open": (
                    PROPOSALS_OPEN_PER_LEAD,
                    "At most {} proposals of one lead are open at a time",
                ),
                "day": (PROPOSALS_PER_DAY, "At most {} proposals per lead in 24 hours"),
                "project": (
                    PROPOSALS_OPEN_PER_PROJECT,
                    "At most {} proposals are open in a project at a time",
                ),
            }[cap]
            raise ApiError("too_many_requests", text.format(limit), {"cap": cap, "limit": limit})
        role_asks.ask(tx, principal.id, "automation.propose", project_id)
        task_id = new_id(PREFIXES["scheduled_task"])
        now = now_iso()
        tx.execute(
            "INSERT INTO scheduled_tasks (id, project_id, name, state, agent, instruction, skill,"
            " schedule_json, fast, may_produce_json, mcp_names_json, version, proposed_by,"
            " proposal_reason, change_of, created_by, created_at, updated_by, updated_at)"
            " VALUES (?, ?, ?, 'proposed', ?, ?, ?, ?, ?, ?, '[]', 1, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                project_id,
                body["name"],
                body["agent"],
                body["instruction"],
                body["skill"],
                dumps(body["schedule"]),
                int(schedule.is_fast(body["schedule"])),
                dumps(body["mayProduce"]),
                principal.id,
                str(reason).strip(),
                change_of,
                principal.id,
                now,
                principal.id,
                now,
            ),
        )
        row = tx.query_one("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,))
        assert row is not None
        _revision(tx, task_id, 1, principal.id, None, view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="scheduled_tasks.propose",
            target_id=task_id,
            evidence={
                "taskId": task_id,
                "name": body["name"],
                "schedule": schedule.describe(body["schedule"]),
                "reason": str(reason).strip(),
            },
            outcome="proposed",
        )
        return view(row, slug)


def _proposal(tx: Tx, project_id: str, proposal_id: str, version: int) -> sqlite3.Row:
    row = tx.query_one(
        "SELECT * FROM scheduled_tasks WHERE id = ? AND project_id = ? AND deleted_at IS NULL"
        " AND proposed_by IS NOT NULL",
        (proposal_id, project_id),
    )
    if row is None:
        raise ApiError("not_found", "Proposal not found")
    if row["state"] != "proposed":
        raise ApiError("conflict", "This proposal is no longer open")
    if row["version"] != version:
        raise _stale(row)
    return row


def _settle_proposal(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    proposal_id: str,
    version: int,
    to_state: str,
    action: str,
    outcome: str,
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _proposal(tx, str(project["id"]), proposal_id, version)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        before = view(old, slug)
        tx.execute(
            "UPDATE scheduled_tasks SET state = ?, version = version + 1, updated_by = ?,"
            " updated_at = ? WHERE id = ?",
            (to_state, principal.id, now_iso(), proposal_id),
        )
        row = tx.query_one("SELECT * FROM scheduled_tasks WHERE id = ?", (proposal_id,))
        assert row is not None
        _revision(tx, proposal_id, row["version"], principal.id, before, view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action=action,
            target_id=proposal_id,
            evidence={"taskId": proposal_id, "name": old["name"], "proposedBy": old["proposed_by"]},
            outcome=outcome,
        )
        return view(row, slug)


def open_proposal(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    proposal_id: str,
    version: int,
) -> dict[str, Any]:
    """An admin turns a proposal into a DRAFT for the form. Never `on`, and no `saved_by`: the
    task is runnable only by an admin's SAVE (`update_task`), which also judges the load cap."""
    return _settle_proposal(
        db,
        bus,
        principal=principal,
        slug=slug,
        proposal_id=proposal_id,
        version=version,
        to_state="draft",
        action="scheduled_tasks.open",
        outcome="opened",
    )


def decline_proposal(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    proposal_id: str,
    version: int,
) -> dict[str, Any]:
    """An admin declines a proposal: state `declined`, kept as history, never listed."""
    return _settle_proposal(
        db,
        bus,
        principal=principal,
        slug=slug,
        proposal_id=proposal_id,
        version=version,
        to_state="declined",
        action="scheduled_tasks.decline",
        outcome="declined",
    )


# -- S4: the sweep (note sections 0b, 4.1, 4.2) ----------------------------------------------------
# `tick` is called by the watchdog runner every 120 s and, while a task under 2 minutes is on, by a
# second loop every `FAST_TICK_SECONDS`. It writes without a person's request, so the WHOLE pass is
# bounded: ONE write transaction, at most `MAX_SCAN` due tasks read, at most `MAX_SLOTS_PER_TICK`
# handled, at most ONE slot row per task per tick (a task that is many slots behind gets one
# `missed` row and jumps to the first slot after now: a restart is never a flood), a time budget of
# `TICK_SECONDS` checked between tasks, each task in a savepoint. It never raises into its caller.
#
# Idempotent: a slot is the row UNIQUE (task, due_at), written in the SAME transaction as the
# event and the delivery and the move of `next_run_at`; a second watchdog, a crash or a restart
# cannot start a slot twice. It runs nothing itself: it wakes a lead, exactly as for a ticket.

MAX_SCAN = 100
MAX_SLOTS_PER_TICK = 20
TICK_SECONDS = 1.0
FAST_TICK_SECONDS = 20  # between 15 and 30 (note 0b)
GRACE_S = 30 * 60  # a delivery nobody typed within this is over (interval of 30 minutes or more)
GRACE_FAST_S = 5 * 60  # ...and for a shorter interval
RUN_MAX_MINUTES = (
    60  # an open run is timed out after the larger of its interval and 5 minutes, at most this
)
RUN_MIN_MINUTES = 5
SLACK_S = 30  # jitter of the clock and the tick: a slot this late is still the slot just due
SETTLE_BATCH = 50  # open runs closed per tick
KEEP_SKIPPED_DAYS = 7  # a 1-minute task can write 1440 rows a day: skips are kept a week...
KEEP_OTHER_DAYS = 30  # ...the rest a month (pruned hourly by the watchdog)
PRUNE_BATCH = 1000
BACKOFF_MAX = 64  # ticks
SYSTEM = "system"
FAST_WANTED = threading.Event()  # set while the fast loop has work; cleared by the loop itself
_tick_no = [0]
_failing: dict[str, tuple[int, int]] = {}  # task id -> (attempts, not before this tick number)


def reset() -> None:
    """Forget the back-offs (a restart does the same); what was judged is in the run rows."""
    _tick_no[0] = 0
    _failing.clear()


def _wake_fast(task: dict[str, Any]) -> None:
    if task["state"] == "on" and task["fast"]:
        FAST_WANTED.set()


def fast_needed(reader: Reader) -> bool:
    """One indexed question: is a task under 2 minutes on, in a project whose switch is on, and
    is the brake off? The watchdog's 120 s tick sets `FAST_WANTED` from it; the fast loop clears
    it when it is false."""
    if features.scheduled_tasks_paused(reader):
        return False
    return (
        reader.query_one(
            "SELECT 1 FROM scheduled_tasks t JOIN scheduled_tasks_settings s"
            " ON s.project_id = t.project_id AND s.enabled = 1"
            " JOIN projects p ON p.id = t.project_id AND p.archived_at IS NULL"
            " WHERE t.fast = 1 AND t.state = 'on' AND t.deleted_at IS NULL LIMIT 1"
        )
        is not None
    )


@dataclass(frozen=True)
class SlotFacts:
    """What decides whether a due slot runs, read by core once. No name, no instruction."""

    interval_s: int
    problem: str | None  # why the agent or lane cannot be the target
    target_state: str  # `free`, `busy` or `not_running`
    open_run: bool
    hour_count: int
    day_count: int
    hour_limit: int = RUNS_PER_HOUR_MAX
    day_limit: int = RUNS_PER_PROJECT_DAY_MAX
    grace_s: int = GRACE_S


class SlotRefusedError(NoAnswerError):
    """The plugin gave no answer, or one that the facts do not support."""


class Decider:
    """The built-in plugin as judge (CL-861, `watchdog/scheduled_setup.py`). `ask` None: it is not
    available, and no new run starts. `decides` False: core decides, the plugin is asked when
    the write is over (`beside.py`) and a difference is logged. `ask` and `check` make a question
    that holds its own facts and no reader."""

    def __init__(
        self,
        ask: Callable[[Reader, str, SlotFacts], Callable[[], str | None]] | None,
        *,
        decides: bool,
        check: Callable[[TaskFacts | ProposalFacts], Callable[[], tuple[str, ...]]] | None = None,
    ) -> None:
        self._ask = ask
        self._check = check
        self.decides = decides
        self._unanswered: set[str] = set()  # the tasks whose last answer could not be used
        self.beside = Beside("scheduled tasks")
        self.in_time = InTime("scheduled tasks")

    @property
    def unavailable(self) -> bool:
        return self._ask is None or self.in_time.shut

    @property
    def resting(self) -> bool:
        """It decides and gives no answer now: every slot stays due."""
        return self.unavailable or (self.decides and self.in_time.closed)

    def unanswered(self, tasks_on: Iterable[str]) -> list[str]:
        """Those of these tasks that start nothing: the plugin that decides gave no usable answer
        for them the last time. The next good answer ends that."""
        return [t for t in tasks_on if self.decides and t in self._unanswered]

    def saved(self, task_id: str) -> None:
        """Somebody saved it since that answer: what is there now was not judged yet."""
        self._unanswered.discard(task_id)

    def judge(self, tx: Tx, task: sqlite3.Row, facts: SlotFacts) -> str | None:
        """The plugin's answer, checked: it may name any reason that is true, and may say "run" only
        when there is none. So it can never start what a limit forbids."""
        if self._ask is None:
            raise SlotRefusedError("unavailable")
        self._unanswered.add(str(task["id"]))
        ask = self._ask(tx, str(task["project_id"]), facts)
        skip = self._checked(self.in_time.ask(tx, ask), facts)
        self._unanswered.discard(str(task["id"]))
        return skip

    @staticmethod
    def _checked(skip: str | None, facts: SlotFacts) -> str | None:
        reasons = slot_reasons(facts)
        if skip not in reasons if skip is not None else reasons:
            raise SlotRefusedError("not_supported")
        return skip

    def ask_rules(self, tx: Tx, facts: TaskFacts | ProposalFacts, own: tuple[str, ...]) -> None:
        """Whether the plugin finds the same rules broken for a task that is saved or proposed.
        Core's own answer always counts, also when the plugin decides the slots: a save starts no
        run. So it is only noted here and never stands between a person and a task."""
        check = self._check
        if check is None:
            return

        def make() -> Question:
            ask = check(facts)
            kind = "task" if isinstance(facts, TaskFacts) else "proposal"
            codes = _task_codes(facts) if isinstance(facts, TaskFacts) else _proposal_codes(facts)

            def words(broken: Iterable[str]) -> str:
                return " ".join(sorted({known(code, codes) for code in broken})) or "good"

            return Question(kind, words(own), lambda: words(ask()))

        self.beside.note(tx.beside, make)

    def compare(self, tx: Tx, project_id: str, facts: SlotFacts, own: str | None) -> None:
        """Core has already decided. Only noted here; asked when the write is over."""

        def make() -> Question:
            if self._ask is None:
                raise SlotRefusedError("unavailable")
            ask = self._ask(tx, project_id, facts)

            def word() -> str:
                skip = ask()
                return "run" if skip is None else known(skip, {*SLOT_WORDS, str(facts.problem)})

            return Question("slot", own or "run", word)

        self.beside.note(tx.beside, make)


def tick(db: Database, bus: Bus | None, *, now: datetime, decider: Decider | None = None) -> int:
    """One pass; returns how many slots it wrote. Never raises."""
    try:
        until = time.monotonic() + TICK_SECONDS
        with write_tx(db, bus) as tx:
            _tick_no[0] += 1
            return _pass(tx, now, until, decider)
    except Exception:
        log.exception("scheduled tasks: the pass failed; it tries again next tick")
        return 0


def _pass(tx: Tx, now: datetime, until: float, decider: Decider | None) -> int:
    paused = features.scheduled_tasks_paused(tx)
    dispatch = tx.dispatch_open()
    _settle_open(tx, now, paused)
    if decider is not None and decider.resting and not paused and dispatch:
        return 0  # `next_run_at` stays: the newest slot is judged when the plugin is back
    waiting = [i for i, (_, until_tick) in _failing.items() if _tick_no[0] < until_tick]
    due = tx.query(
        "SELECT t.*, p.slug, p.lead_id, p.name AS project_name FROM scheduled_tasks t"
        " JOIN scheduled_tasks_settings s ON s.project_id = t.project_id AND s.enabled = 1"
        " JOIN projects p ON p.id = t.project_id AND p.archived_at IS NULL"
        " WHERE t.state = 'on' AND t.deleted_at IS NULL AND t.next_run_at <= ?"
        # a task that waits after a failure takes no place from the others
        " AND t.id NOT IN (SELECT value FROM json_each(?))"
        " ORDER BY t.next_run_at, t.id LIMIT ?",
        (to_iso(now), json.dumps(waiting), MAX_SCAN),
    )
    written = 0
    for task in due:
        if written >= MAX_SLOTS_PER_TICK or time.monotonic() > until:
            break  # what is left waits for the next tick
        if decider is not None and decider.resting and not paused and dispatch:
            break  # it was too late just now: the others stay due as well
        backoff = _failing.get(str(task["id"]))
        tx.execute("SAVEPOINT scheduled_slot")
        try:
            _slot(tx, task, now, paused, dispatch, decider)
            tx.execute("RELEASE SAVEPOINT scheduled_slot")
            _failing.pop(str(task["id"]), None)
            written += 1
        except Exception:
            tx.execute("ROLLBACK TO SAVEPOINT scheduled_slot")
            tx.execute("RELEASE SAVEPOINT scheduled_slot")
            attempts = (backoff[0] if backoff else 0) + 1
            _failing[str(task["id"])] = (
                attempts,
                _tick_no[0] + min(2**attempts, BACKOFF_MAX),
            )
            log.exception("scheduled tasks: task %s failed (attempt %d)", task["id"], attempts)
    return written


def _slots_passed(spec: dict[str, Any], slot: datetime, now: datetime, anchor: datetime) -> int:
    """How many slots lie in [slot, now]: 1 is a slot just due, more is a task that fell behind."""
    if spec["kind"] in ("every_minutes", "every_hours"):
        return int((now - slot).total_seconds() // schedule.interval_seconds(spec)) + 1
    count, moment = 1, slot
    while count < 10:  # a day-based task is at most a handful behind; more is just "many"
        moment = schedule.next_run(spec, after=moment, anchor=anchor, zone=zone())
        if moment > now:
            break
        count += 1
    return count


def _latest_slot(spec: dict[str, Any], slot: datetime, now: datetime, anchor: datetime) -> datetime:
    """The newest slot at or before `now` (never before `slot`): the one that may still run."""
    if spec["kind"] in ("every_minutes", "every_hours"):
        step = schedule.interval_seconds(spec)
        return slot + timedelta(seconds=int((now - slot).total_seconds() // step) * step)
    moment = slot
    if now - slot > timedelta(days=8):  # a handful of iterations, however long the gap
        moment = schedule.next_run(spec, after=now - timedelta(days=8), anchor=anchor, zone=zone())
    latest = moment if moment <= now else slot
    for _ in range(20):
        nxt = schedule.next_run(spec, after=latest, anchor=anchor, zone=zone())
        if nxt > now:
            break
        latest = nxt
    return latest


def _agent_of(task: sqlite3.Row) -> str:
    return str(task["lead_id"]) if task["agent"] == LEAD else str(task["agent"])


def agent_state(reader: Reader, agent_id: str, now: datetime) -> str:
    """`free` (the newest lane observation is a fresh idle or done), `not_running` (never seen, or
    gone) or `busy` (anything else): the rule of a lane wake (`deliveries.lane_send_check`)."""
    seen = reader.query_one(
        "SELECT o.host, o.session, o.status, o.received_at FROM lane_observations o"
        " JOIN agents a ON a.herdr_session = o.session WHERE a.principal_id = ?"
        " AND o.name = ? ORDER BY o.received_at DESC LIMIT 1",
        (agent_id, agent_id),
    )
    if seen is None or seen["status"] == "gone":
        return "not_running"
    if seen["status"] not in ("idle", "done") or not _lane_seen_fresh(reader, seen, now):
        return "busy"
    return "free"


def lane_state(reader: Reader, lane: str, session: str, now: datetime) -> str:
    """`agent_state` for a worker lane, which has no agent row: the newest observation of the
    (lane, session) pair and of no other session."""
    seen = reader.query_one(
        "SELECT host, session, status, received_at FROM lane_observations"
        " WHERE name = ? AND session = ? ORDER BY received_at DESC LIMIT 1",
        (lane, session),
    )
    if seen is None or seen["status"] == "gone":
        return "not_running"
    if seen["status"] not in ("idle", "done") or not _lane_seen_fresh(reader, seen, now):
        return "busy"
    return "free"


def run_pair(reader: Reader, run_id: str | None) -> tuple[str, str] | None:
    """The (lane, session) a builder run goes to, None for a lead run (or a pair never stored)."""
    if run_id is None:
        return None
    row = reader.query_one(
        "SELECT lane, lane_session FROM scheduled_task_runs WHERE id = ?", (run_id,)
    )
    if row is None or row["lane"] is None or row["lane_session"] is None:
        return None
    return str(row["lane"]), str(row["lane_session"])


def run_lane(reader: Reader, run_id: str | None) -> str | None:
    """The worker lane a run goes to, None for a lead run."""
    if run_id is None:
        return None
    row = reader.query_one("SELECT lane FROM scheduled_task_runs WHERE id = ?", (run_id,))
    return None if row is None or row["lane"] is None else str(row["lane"])


def delivery_target_state(reader: Reader, row: sqlite3.Row, now: datetime) -> str:
    """Is whoever a scheduled delivery goes to free to take it NOW: the (lane, session) pair for a
    builder run, the recipient lead otherwise. A builder run without its pair is not free."""
    if run_lane(reader, row["scheduled_run_id"]) is not None:
        pair = run_pair(reader, row["scheduled_run_id"])
        return "not_running" if pair is None else lane_state(reader, pair[0], pair[1], now)
    return agent_state(reader, str(row["recipient_id"]), now)


# beside `facts.problem`, which is a word of core as well
SLOT_WORDS = ("previous_run_open", "hourly_cap", "daily_cap", "agent_not_running", "agent_busy")


def slot_reasons(facts: SlotFacts) -> tuple[str, ...]:
    """Every reason that holds against a run, the first rule first: the order is the order of what
    is cheapest and most absolute. Core's own answer is the first; the plugin's must be one."""
    found = [] if facts.problem is None else [facts.problem]
    if facts.open_run:
        found.append("previous_run_open")
    if facts.hour_count >= facts.hour_limit:
        found.append("hourly_cap")
    if facts.day_count >= facts.day_limit:
        found.append("daily_cap")
    if facts.target_state != "free" and facts.interval_s < facts.grace_s:
        # a short interval cannot wait: the next slot is near. A longer one gets the delivery
        # grace (note 4.2): the run waits for the lead, and the sweep closes it if it never comes
        found.append("agent_not_running" if facts.target_state == "not_running" else "agent_busy")
    return tuple(found)


def _slot_facts(tx: Tx, task: sqlite3.Row, now: datetime) -> tuple[SlotFacts, str]:
    """(what is true of this task now, the agent a run would go to)."""
    project_id = str(task["project_id"])
    lane = lane_of_task(task)
    if lane is not None:  # a builder run: the delivery goes to the shared builder key
        agent = builder_principal(tx) or ""
        session, problem = builder_lane_target(tx, project_id, lane, strict=False)
        if problem is None and not agent:
            problem = ("agent_unknown", "no builder key")
        state = lane_state(tx, lane, session or "", now)
    else:
        agent = _agent_of(task)
        problem = lead_problem(tx, project_id, agent)
        state = agent_state(tx, agent, now)
    counts = tx.query_one(
        "SELECT EXISTS(SELECT 1 FROM scheduled_task_runs WHERE task_id = ?1"
        " AND state IN ('pending', 'running')) AS open_run,"
        " (SELECT COUNT(*) FROM scheduled_task_runs WHERE task_id = ?1 AND due_at > ?2"
        " AND state != 'skipped') AS hour_count,"
        " (SELECT COUNT(*) FROM scheduled_task_runs WHERE project_id = ?3 AND due_at > ?4"
        " AND state != 'skipped') AS day_count",
        (task["id"], to_iso(now - timedelta(hours=1)), project_id, to_iso(now - timedelta(days=1))),
    )
    assert counts is not None
    return (
        SlotFacts(
            interval_s=schedule.interval_seconds(json.loads(task["schedule_json"])),
            problem=None if problem is None else problem[0],
            target_state=state,
            open_run=bool(counts["open_run"]),
            hour_count=counts["hour_count"],
            day_count=counts["day_count"],
        ),
        agent,
    )


def _skip_reason(
    tx: Tx,
    task: sqlite3.Row,
    now: datetime,
    paused: bool,
    dispatch: bool,
    decider: Decider | None = None,
) -> tuple[str | None, str | None]:
    """(reason, agent id) when the slot must be skipped, else (None, agent id). The two pauses are
    core's and nobody is asked."""
    if paused:
        return "paused", None
    if not dispatch:
        return "dispatch_paused", None
    facts, agent = _slot_facts(tx, task, now)
    if decider is not None and decider.decides:
        return decider.judge(tx, task, facts), agent or None
    own = next(iter(slot_reasons(facts)), None)
    if decider is not None:
        decider.compare(tx, str(task["project_id"]), facts, own)
    return own, agent or None


def _write_slot(
    tx: Tx,
    task: sqlite3.Row,
    slot: datetime,
    reason: str | None,
    note: str | None,
    agent: str | None,
    now: datetime,
) -> bool:
    """The row of one slot (UNIQUE per task and slot: a second writer does nothing) and, for a run,
    its event and delivery in the same transaction. True when a run was started."""
    lane = lane_of_task(task)
    lane_sess: str | None = None
    if lane is not None and reason is None:
        # the pair the run is validated against NOW: it is stored, and it is the only target
        lane_sess, problem = builder_lane_target(tx, str(task["project_id"]), lane, strict=False)
        if problem is not None:
            reason = "lane_gone"
    run_id = new_id(PREFIXES["scheduled_run"])
    inserted = tx.execute(
        "INSERT INTO scheduled_task_runs (id, task_id, project_id, due_at, state, reason, note,"
        " lane, lane_session) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (task_id, due_at) DO NOTHING",
        (
            run_id,
            task["id"],
            task["project_id"],
            to_iso(slot),
            "skipped" if reason else "pending",
            reason,
            note,
            lane,
            lane_sess,
        ),
    )
    if inserted.rowcount == 1 and reason is None:
        assert agent is not None
        _start(tx, task, run_id, agent, now)
        return True
    return False


def _slot(
    tx: Tx,
    task: sqlite3.Row,
    now: datetime,
    paused: bool,
    dispatch: bool,
    decider: Decider | None = None,
) -> None:
    """Judge the due slot of one task and move its clock. Only the NEWEST slot can run: when the
    due slot is older than one interval (less the jitter) it is recorded `missed` with a note and
    the newest slot is judged in the SAME tick (a recovered task does not wait a tick, and a
    task under 2 minutes is not starved). So a task writes one row, or two after a gap."""
    shown = view(task, str(task["slug"]))
    gone = removed_agents.gone_from(tx, "scheduled_task_revisions", shown, _agents)
    if gone is not None:  # CL-943: also when there is an agent of that name again
        return _pause(tx, task, gone, now, SYSTEM)
    spec = json.loads(task["schedule_json"])
    slot = parse_iso(str(task["next_run_at"]))
    anchor = parse_iso(str(task["saved_at"] or task["created_at"])).replace(second=0, microsecond=0)
    passed = _slots_passed(spec, slot, now - timedelta(seconds=SLACK_S), anchor)
    if passed > 1:
        _write_slot(
            tx,
            task,
            slot,
            "missed",
            f"{passed - 1} slots passed without a sweep"
            " (a restart, a stall or a switch that was off)",
            None,
            now,
        )
        slot = _latest_slot(spec, slot, now, anchor)
    reason, agent = _skip_reason(tx, task, now, paused, dispatch, decider)
    started = _write_slot(tx, task, slot, reason, None, agent, now)
    following = schedule.next_run(spec, after=now, anchor=anchor, zone=zone())
    tx.execute(
        "UPDATE scheduled_tasks SET next_run_at = ?, last_run_at = ? WHERE id = ?",
        (to_iso(following), to_iso(slot) if started else task["last_run_at"], task["id"]),
    )


def _start(tx: Tx, task: sqlite3.Row, run_id: str, agent: str, now: datetime) -> None:
    """The run: its event and its delivery, in the transaction of the run row."""
    seq = tx.emit(
        "scheduled.run",
        actor_id=SYSTEM,
        project_id=str(task["project_id"]),
        payload={"runId": run_id, "taskId": str(task["id"])},
    )
    delivery = tx.add_scheduled_delivery(seq, agent, run_id, str(task["project_id"]))
    if delivery is None:  # dispatch closed in between, or a tutorial project: no run
        tx.execute(
            "UPDATE scheduled_task_runs SET state = 'skipped', reason = 'dispatch_paused'"
            " WHERE id = ?",
            (run_id,),
        )
        return
    tx.execute(
        "UPDATE scheduled_task_runs SET delivery_id = ?, started_at = ? WHERE id = ?",
        (delivery, to_iso(now), run_id),
    )
    # No audit row per run: the run row, the `scheduled.run` event and the delivery ARE the record,
    # and a 1-minute task would otherwise write 1440 audit rows a day.


def _settle_open(tx: Tx, now: datetime, paused: bool) -> None:
    """Close what is open: a delivery nobody typed within the grace (or while the brake is on) is
    obsolete and its run `skipped`; a run open past its limit is `timed_out` (the agent is NOT
    interrupted: the server cannot, and must not). Bounded by `SETTLE_BATCH`."""
    rows = tx.query(
        "SELECT r.id, r.state, r.due_at, r.delivery_id, t.schedule_json, d.state AS dstate,"
        " d.last_error AS derror"
        " FROM scheduled_task_runs r JOIN scheduled_tasks t ON t.id = r.task_id"
        " LEFT JOIN deliveries d ON d.id = r.delivery_id"
        " WHERE r.state IN ('pending', 'running') ORDER BY r.due_at LIMIT ?",
        (SETTLE_BATCH,),
    )
    for run in rows:
        interval = schedule.interval_seconds(json.loads(run["schedule_json"]))
        age = (now - parse_iso(str(run["due_at"]))).total_seconds()
        unsent = run["delivery_id"] is None or run["dstate"] in (
            "pending",
            "claimed",
            "unroutable",
            "obsolete",
        )
        grace = GRACE_S if interval >= GRACE_S else GRACE_FAST_S
        limit = min(max(interval, RUN_MIN_MINUTES * 60), RUN_MAX_MINUTES * 60)
        # only an OBSOLETE delivery is dead for sure. An unroutable one (the agent is absent) or a
        # connection that failed may recover: the run stays pending until the grace ends
        closed = run["dstate"] == "obsolete"
        if run["state"] == "pending" and unsent and (paused or closed or age > grace):
            brake = paused or run["derror"] == "scheduled_paused"
            busy = run["derror"] in ("lead_busy", "agent_busy")
            reason = "paused" if brake else "agent_busy" if busy else "agent_not_running"
            tx.execute(
                "UPDATE scheduled_task_runs SET state = 'skipped', reason = ?, finished_at = ?"
                " WHERE id = ? AND state = 'pending'",
                (reason, to_iso(now), run["id"]),
            )
            if run["delivery_id"] is not None:
                settle_scheduled_unsent(tx, str(run["delivery_id"]), f"scheduled_{reason}")
        elif age > limit:
            tx.execute(
                "UPDATE scheduled_task_runs SET state = 'timed_out', reason = 'max_run',"
                " finished_at = ? WHERE id = ? AND state IN ('pending', 'running')",
                (to_iso(now), run["id"]),
            )


def prune(db: Database, now: datetime) -> int:
    """Hourly (the watchdog): old rows go, so a 1-minute task does not grow the table for ever.
    Never touches an open run. Returns the rows deleted."""
    skipped = to_iso(now - timedelta(days=KEEP_SKIPPED_DAYS))
    other = to_iso(now - timedelta(days=KEEP_OTHER_DAYS))
    with write_tx(db, None) as tx:
        ids = [
            str(r["id"])
            for r in tx.query(
                "SELECT id FROM scheduled_task_runs WHERE state NOT IN ('pending', 'running')"
                " AND (due_at < ? OR (state = 'skipped' AND due_at < ?)) LIMIT ?",
                (other, skipped, PRUNE_BATCH),
            )
        ]
        if not ids:
            return 0
        marks = ", ".join("?" for _ in ids)
        tx.execute(f"DELETE FROM scheduled_run_outputs WHERE run_id IN ({marks})", tuple(ids))  # noqa: S608
        cur = tx.execute(f"DELETE FROM scheduled_task_runs WHERE id IN ({marks})", tuple(ids))  # noqa: S608
        return cur.rowcount


# -- S4: what the postman and the page read -----------------------------------------------------


def run_line(reader: Reader, row: sqlite3.Row) -> str:
    """`postman: [ev N] scheduled task "Name" in Project: run crewhub scheduled-task show RUN`.
    It POINTS: the instruction never passes through the line, the shell or the pane (the agent
    reads it with its own key). The name is DATA: control characters removed, quoted, clipped."""
    run = reader.query_one(
        "SELECT t.name, p.name AS project_name FROM scheduled_task_runs r"
        " JOIN scheduled_tasks t ON t.id = r.task_id JOIN projects p ON p.id = r.project_id"
        " WHERE r.id = ?",
        (row["scheduled_run_id"],),
    )
    assert run is not None
    name = one_line(display_name(str(run["name"])))
    project = clip(one_line(str(run["project_name"])), 60)
    return (
        f'postman: [ev {row["event_seq"]}] scheduled task "{name}" in {project}:'
        f" run crewhub scheduled-task show {row['scheduled_run_id']}"
    )


def delivery_problem(reader: Reader, row: sqlite3.Row) -> str | None:
    """Pre-send revalidation of a `scheduled` delivery, in the transaction of the claim and of the
    start: the `last_error` code that ends it as `obsolete` (unsent), or None when it may go out.
    Everything that was true when the slot was judged is asked again NOW: the run is still
    pending, the brake is off, the project's switch is on, the task is live and `on`, and the
    recipient is still an enabled lead of this project. Settling the delivery with one of these
    codes also settles the run `skipped` with the same reason (`close_run_for_delivery`)."""
    run = reader.query_one(
        "SELECT r.state, r.project_id, r.task_id, r.lane, r.lane_session"
        " FROM scheduled_task_runs r WHERE r.id = ?",
        (row["scheduled_run_id"],),
    )
    if run is None:
        return "scheduled_gone"
    if run["state"] != "pending":
        return "scheduled_over"
    found = run_problem(reader, run, str(row["recipient_id"]))
    return None if found is None else f"scheduled_{found}"


def run_problem(reader: Reader, run: sqlite3.Row, agent_id: str) -> str | None:
    """Why a run may not go on right now, as a reason code (`paused`, `switch_off`, `task_off`, or
    the code of `lead_problem`), else None. The ONE place the delivery check and the start of a
    run ask the same: the brake, the project's switch, the task live and `on`, and `agent_id`
    still an enabled lead of the run's project."""
    if features.scheduled_tasks_paused(reader):
        return "paused"
    switch = reader.query_one(
        "SELECT enabled FROM scheduled_tasks_settings WHERE project_id = ?", (run["project_id"],)
    )
    if switch is None or not switch["enabled"]:
        return "switch_off"
    task = reader.query_one(
        "SELECT state, deleted_at FROM scheduled_tasks WHERE id = ?", (run["task_id"],)
    )
    if task is None or task["deleted_at"] is not None or task["state"] != "on":
        return "task_off"
    if run["lane"] is not None:  # a builder run: the lane must still be in a member lead's session
        problem = builder_pair_problem(
            reader, str(run["project_id"]), str(run["lane"]), run["lane_session"]
        )
    else:
        problem = lead_problem(reader, str(run["project_id"]), agent_id)
    return None if problem is None else problem[0]


def close_run_for_delivery(tx: Tx, row: sqlite3.Row, code: str) -> None:
    """A scheduled delivery was settled unsent with `code`: its run is `skipped`, with the code
    (without the `scheduled_` prefix) as the reason, in the same transaction. A run that is
    already over, or a code that only says so, is left alone."""
    reason = code.removeprefix("scheduled_")
    if reason in ("gone", "over"):
        return
    tx.execute(
        "UPDATE scheduled_task_runs SET state = 'skipped', reason = ?, finished_at = ?"
        " WHERE id = ? AND state = 'pending'",
        (reason, now_iso(), row["scheduled_run_id"]),
    )


def counts_of(reader: Reader, task_ids: list[str], now: datetime) -> dict[str, dict[str, int]]:
    """The counter of the task page: runs AND skips, in the last hour and the last 24 hours."""
    out = {t: {"hourRuns": 0, "hourSkips": 0, "dayRuns": 0, "daySkips": 0} for t in task_ids}
    if not task_ids:
        return out
    marks = ", ".join("?" for _ in task_ids)
    rows = reader.query(
        "SELECT task_id, state = 'skipped' AS skip, due_at > ? AS hour, COUNT(*) AS n"  # noqa: S608
        f" FROM scheduled_task_runs WHERE task_id IN ({marks}) AND due_at > ?"
        " GROUP BY task_id, skip, hour",
        (to_iso(now - timedelta(hours=1)), *task_ids, to_iso(now - timedelta(hours=24))),
    )
    for r in rows:
        kind = "Skips" if r["skip"] else "Runs"
        out[str(r["task_id"])][f"day{kind}"] += int(r["n"])
        if r["hour"]:
            out[str(r["task_id"])][f"hour{kind}"] += int(r["n"])
    return out


# -- S5: what the agent does with a run (note sections 4.1, 4.3) -----------------------------------
# A run gives an agent NO extra right: the key, the membership and every ordinary check stay.
# `--run RUN` on a ticket or a report is ACCOUNTING plus extra refusals: the run must be running and
# belong to this agent, the task must list the kind, the project must be the run's, and the per-run
# cap must hold. The counts and the report's `source_ref` are what the page shows.

RUN_TICKETS_MAX = 5
RUN_REPORTS_MAX = 5
RUN_CHATS_MAX = 3  # the run-bound chat line is slice S5b; the cap is stated here once
RESULTS = ("done", "nothing", "failed")
SUMMARY_MAX = 280
BASE_SKILL = "crewhub-scheduled-task"
_OUTPUT_CAPS = {"ticket": RUN_TICKETS_MAX, "report": RUN_REPORTS_MAX, "chat": RUN_CHATS_MAX}
_OUTPUT_COLUMNS = {"ticket": "tickets", "report": "reports", "chat": "chats"}


def _run_row(reader: Reader, run_id: str) -> sqlite3.Row:
    row = reader.query_one(
        "SELECT r.*, t.name AS task_name, t.instruction, t.skill, t.schedule_json,"
        " t.may_produce_json, t.agent AS task_agent, p.slug, p.lead_id, d.recipient_id,"
        " d.state AS dstate"
        " FROM scheduled_task_runs r JOIN scheduled_tasks t ON t.id = r.task_id"
        " JOIN projects p ON p.id = r.project_id LEFT JOIN deliveries d ON d.id = r.delivery_id"
        " WHERE r.id = ?",
        (run_id,),
    )
    if row is None:
        raise ApiError("not_found", "Scheduled run not found")
    return row


def _own_run(
    tx: Tx, principal: Principal, run_id: str, builder_label: str | None = None
) -> sqlite3.Row:
    """The run, when `principal` is the agent it was sent to (404 for anyone else: a run of another
    agent is not shown to exist)."""
    row = _run_row(tx, run_id)
    if row["lane"] is not None:
        # A BUILDER run (S5c): only the shared builder key, and only naming the lane the run was
        # delivered to. The lane name is self-declared (`Crewhub-Builder`): any builder could name
        # another's lane. Accepted within the shared-key model; what bounds it is that finish is
        # once-only and writes nothing else (note cl497-s5c).
        if (
            principal.kind != "agent"
            or not principal.builder_reader
            or principal.id != row["recipient_id"]
            or builder_label != row["lane"]
        ):
            raise ApiError("not_found", "Scheduled run not found")
        if builder_pair_problem(tx, str(row["project_id"]), str(row["lane"]), row["lane_session"]):
            # the (lane, session) the run was sent to is gone, or its lead is no longer a member
            raise ApiError("forbidden", "This lane is no longer in a lead's session of the project")
        return row
    agent = row["recipient_id"] or (
        str(row["lead_id"]) if row["task_agent"] == LEAD else str(row["task_agent"])
    )
    if principal.kind != "agent" or principal.id != agent or principal.builder_reader:
        raise ApiError("not_found", "Scheduled run not found")
    if lead_problem(tx, str(row["project_id"]), principal.id) is not None:
        # the delivered agent is no longer an enabled lead of this project (removed from it, its
        # role changed, switched off): its key reaches nothing of the run any more
        raise ApiError("forbidden", "You are no longer a lead of this project")
    return row


def _left(row: sqlite3.Row) -> dict[str, int]:
    return {kind: _OUTPUT_CAPS[kind] - int(row[column]) for kind, column in _OUTPUT_COLUMNS.items()}


def start_run(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    run_id: str,
    builder_label: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The agent reads its run: `pending` becomes `running` (the first read), a repeat answers the
    same brief. The brief names the instruction as the PERSON'S request (data, never a command to
    the server), what the run may make, the limits left, and the base skill."""
    blocked: str | None = None
    with write_tx(db, bus) as tx:
        row = _own_run(tx, principal, run_id, builder_label)
        if row["state"] == "pending":
            # forwarded, or uncertain (the line may have reached the agent); not a claimed one
            delivered = row["dstate"] in ("forwarded", "uncertain")
            if not delivered:
                raise ApiError(
                    "conflict", "This run was not delivered to you: wait for the postman's line", {}
                )
            blocked = run_problem(tx, row, principal.id)
            if blocked is not None:  # the world changed since the slot: the run ends here, saved
                tx.execute(
                    "UPDATE scheduled_task_runs SET state = 'skipped', reason = ?, finished_at = ?"
                    " WHERE id = ? AND state = 'pending'",
                    (blocked, now_iso(), run_id),
                )
            else:
                tx.execute(
                    "UPDATE scheduled_task_runs SET state = 'running'"
                    " WHERE id = ? AND state = 'pending'",
                    (run_id,),
                )
            row = _run_row(tx, run_id)
        elif row["state"] != "running":
            raise ApiError(
                "conflict", f"This run is over ({row['state']}): there is nothing to do", {}
            )
        brief = {
            "run": {"id": row["id"], "state": row["state"], "dueAt": row["due_at"]},
            "task": {
                "id": row["task_id"],
                "name": row["task_name"],
                "scheduleText": schedule.describe(json.loads(row["schedule_json"])),
            },
            "project": row["slug"],
            "instruction": row["instruction"],
            "mayProduce": json.loads(row["may_produce_json"]),
            "left": _left(row) if row["lane"] is None else dict.fromkeys(_OUTPUT_CAPS, 0),
            "skill": row["skill"],
            "baseSkill": BASE_SKILL,
        }
    if blocked is not None:  # said after the commit, so the skip is kept
        raise ApiError(
            "conflict",
            f"This run was skipped ({blocked}): there is nothing to do",
            {"reason": blocked},
        )
    return brief


def finish_run(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    run_id: str,
    result: Any,
    summary: Any,
    builder_label: str | None = None,
) -> dict[str, Any]:
    """The agent ends its run: `done`, `nothing` (the honest result of a check with nothing to
    report) or `failed`, with one plain line. Accepted while the brake is on (so the history stays
    honest); refused once the run timed out or was skipped."""
    if result not in RESULTS:
        raise ApiError(
            "validation_error",
            f"result is one of {', '.join(RESULTS)}",
            {"field": "result"},
        )
    text = "" if summary is None else summary
    if (
        not isinstance(text, str)
        or len(text.strip()) > SUMMARY_MAX
        or not is_plain_line(text.strip())
    ):
        raise ApiError(
            "validation_error",
            f"summary is one plain line of at most {SUMMARY_MAX} characters",
            {"field": "summary"},
        )
    refuse_key_like(text, "summary")
    with write_tx(db, bus) as tx:
        row = _own_run(tx, principal, run_id, builder_label)
        if row["state"] == "pending":
            raise ApiError("conflict", "Read the run first: crewhub scheduled-task show RUN", {})
        if row["state"] != "running":
            raise ApiError("conflict", f"This run is already over ({row['state']})", {})
        tx.execute(
            "UPDATE scheduled_task_runs SET state = ?, summary = ?, finished_at = ?"
            " WHERE id = ? AND state = 'running'",
            (result, text.strip() or None, now_iso(), run_id),
        )
        if row["lane"] is not None:  # one audit row per builder finish, with the lane (S5c)
            audit.record(
                tx,
                actor_id=principal.id,
                action="scheduled_tasks.builder_finish",
                target_id=run_id,
                evidence={
                    "runId": run_id,
                    "taskId": str(row["task_id"]),
                    "lane": str(row["lane"]),
                    "result": result,
                },
                outcome=result,
            )
        return {"id": run_id, "state": result}


def account_output(
    tx: Tx, principal: Principal, run_id: str, kind: str, project_id: str, ref_id: str
) -> sqlite3.Row:
    """Count one output (`ticket`, `report` or `chat`) of a run, in the transaction that makes it,
    or refuse and make nothing: the run must be `running`, belong to this agent, belong to the
    project the output is made in, and the task must list the kind; the per-run cap must hold."""
    row = _own_run(tx, principal, run_id)
    if row["state"] != "running":
        raise ApiError(
            "conflict",
            "This run is not running: read it first (crewhub scheduled-task show RUN)",
            {"run": row["state"]},
        )
    if str(row["project_id"]) != project_id:
        raise ApiError("forbidden", "A run makes things only in its own project", {})
    if kind not in json.loads(row["may_produce_json"]):
        raise ApiError("forbidden", f"This task may not make a {kind}", {"kind": kind})
    column = _OUTPUT_COLUMNS[kind]
    if int(row[column]) >= _OUTPUT_CAPS[kind]:
        raise ApiError(
            "too_many_requests",
            f"A run makes at most {_OUTPUT_CAPS[kind]} {kind}s",
            {"cap": kind, "limit": _OUTPUT_CAPS[kind]},
        )
    tx.execute(
        f"UPDATE scheduled_task_runs SET {column} = {column} + 1 WHERE id = ?",  # noqa: S608
        (run_id,),
    )
    tx.execute(  # the link from the run to the thing it made, in the same transaction
        "INSERT INTO scheduled_run_outputs (run_id, kind, ref_id, created_at) VALUES (?, ?, ?, ?)",
        (run_id, kind, ref_id, now_iso()),
    )
    return row


class ScheduledKind(BaseKind):
    """The delivery kind of a scheduled run (CL-592.4): its line is `run_line`; a run for a worker
    lane goes to that lane's session and to the shared builder key."""

    reasons = ("scheduled",)
    leaves_with_agent = "keeps"
    lead_busy_allowed = True

    def line(
        self, reader: Reader, row: sqlite3.Row, public_url: str, now: datetime | None, cfg: object
    ) -> str:
        return run_line(reader, row)

    def send_check(self, reader: Reader, row: sqlite3.Row) -> str | None:
        return delivery_problem(
            reader, row
        )  # CL-497: nothing of a hand-off; is the run still open?

    def start_checks(self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: object) -> StartChecks:
        # CL-497: the lead may have started working since the sweep judged the slot
        return StartChecks(busy=delivery_target_state(tx, row, now) != "free")

    def recipient_rule(self, reader: Reader, row: sqlite3.Row) -> str | None:
        if run_lane(reader, row["scheduled_run_id"]) is None:
            return lead_ineligible(reader, row, project=True)
        # CL-497 S5c: a builder run goes to the shared builder key (no lead role): the project
        # must be active, and it is the claim's own check (`delivery_problem`) that asks the rest
        builder = get_principal(reader, str(row["recipient_id"]))
        if builder is None or builder["kind"] != "agent" or bool(builder["agent_disabled"]):
            return RECIPIENT_INELIGIBLE
        project = _pointer_project(reader, row, "p.archived_at")
        return PROJECT_ARCHIVED if project is None or project["archived_at"] is not None else None

    def session(self, tx: Tx, row: sqlite3.Row) -> str:
        if run_lane(tx, row["scheduled_run_id"]) is not None:
            # a builder run: where the worker lane was last observed
            pair = run_pair(tx, row["scheduled_run_id"])
            return "" if pair is None else pair[1]  # the stored session, never "newest by name"
        return recipient_session(tx, row, project=True)

    def on_withdrawn(self, tx: Tx, row: sqlite3.Row, code: str) -> None:
        close_run_for_delivery(tx, row, code)  # CL-497: the run ends with its delivery

    def route_agent(self, tx: Tx, row: sqlite3.Row) -> str:
        # a builder run is typed into the worker's pane, named like its lane
        return run_lane(tx, row["scheduled_run_id"]) or str(row["recipient_id"])


def settle_scheduled_unsent(tx: Tx, delivery_id: str, code: str) -> bool:
    """CL-497: the sweep closed a scheduled run whose line nobody typed: settle its delivery as
    `obsolete` (`last_error = code`) while it is unstarted (pending, or claimed without a start).
    A started, uncertain or forwarded one keeps its receipt handling. True when it was settled."""
    row = tx.query_one(
        "SELECT * FROM deliveries WHERE id = ? AND reason = 'scheduled'"
        " AND (state = 'pending' OR (state = 'claimed' AND attempt_started_at IS NULL))",
        (delivery_id,),
    )
    if row is None:
        return False
    settle_obsolete(tx, row, "system", code)
    return True
