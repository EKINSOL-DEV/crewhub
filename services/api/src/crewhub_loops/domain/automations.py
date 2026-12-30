"""Automations (CL-312): per project, "when a ticket ..., do ...". Contract:
`tasks/CL-312-S1-api-contract.md` (a builder), followed word for word.

This module stores, shows and validates them, and runs them: the one hook is in `write_tx`
(`Tx.automation_candidates`, filled by `Tx.emit` for the events of `tx.AUTOMATION_EVENTS`), which
runs the matching automations after the body and before COMMIT. What is here: the closed
vocabulary (`schema()`), ONE validator (`validate`, used by POST, PUT and the read-only validate
route), the store (list, create, update with a compare-and-swap, soft delete, the per-project
switch) and the run. Every change is ONE transaction: the row, its revision (append-only) and
its audit entry (names, ids and small values, never an instruction).

The closed actions are the six of `ACTION_TYPES` (`add_label`, `ask`, `send_to`, `ask_person`,
`add_checklist`, `write_report`): nothing else exists, so an automation can
never set a ticket Done, publish a release, touch keys, members, DMs or another project. An agent
is named by id (or `@lead`), valid only when it is enabled, a lead, not an external bot and in this
project. Writes are a person's: the routes need a human admin and the domain checks it again.
"""

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, removed_agents, role_asks, waits
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.labels import RESERVED_LABELS as LABELS_RESERVED
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.ids import PREFIXES, PRINCIPAL_ID_RE, new_id
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

STATUSES = ("backlog", "planned", "in_progress", "review", "done")
MOVED_TO = ("planned", "in_progress", "review", "done")
KINDS = ("task", "feature", "bug", "question", "grill")
PRIORITIES = ("urgent", "high", "normal", "low")
WHEN_TYPES = ("created", "assigned", "moved", "archived", "release_published", "quiet")
QUIET_IN = ("planned", "in_progress", "review")  # CL-312 7a: where a ticket can sit quiet
QUIET_MIN, QUIET_MAX = 15, 10080  # minutes: a quarter of an hour to a week
AGENT_ROLES = (
    "lead",
    "router",
    "probe",
)  # `agents.role` (a CHECK list): what a `to.role` filter names
ACTION_TYPES = ("add_label", "ask", "send_to", "ask_person", "add_checklist", "write_report")
CREATOR = "@creator"  # CL-312 7b: the person who made the ticket (when that is a person)
STATES = ("draft", "on", "off")
MOMENTS = (
    "created",
    "assigned",
    "planned",
    "in_progress",
    "review",
    "done",
    "archived",
    "release",
    "quiet",
)
NAME_MAX = 60
LABEL_MAX = 40
INSTRUCTION_MAX = 280
ACTIONS_MAX = 5
SEND_TO_MAX = 1
ASK_PERSON_MAX = 1  # a ticket waits on one person: a second ask would always find the wait taken
PER_PROJECT = 50
CHECKLIST_ITEMS_MAX = 8  # CL-373 b: the lines of one list
CHECKLIST_LINE_MAX = 120
CHECKLIST_TITLE_MAX = 80
REPORT_TITLE_MAX = 120  # CL-498 S4: `write_report {title, summary}`
REPORT_SUMMARY_MAX = 280
WRITE_REPORT_MAX = 1  # one report per automation and event
REPORT_TOKENS = ("ticket", "key", "moment", "release")  # the closed set of placeholders
_TOKEN = re.compile(r"\{([a-z]+)\}")
CHECKLIST_DEFAULT_TITLE = "Required by a rule"
CHECKLIST_THERE = "the ticket already has this rule's list"
LEAD = "@lead"
# the one set (labels.py), as a tuple ON PURPOSE: `in` on a label that is not hashable (a
# malformed stored action) answers no, where a frozenset would raise
RESERVED_LABELS = tuple(sorted(LABELS_RESERVED))
_AGENT = PRINCIPAL_ID_RE  # CL-646: an agent's name is written once, in `ids`
_SKILL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

NEVER_DO = (
    "set a ticket to Done",
    "confirm or decline a request for a person",
    "create, show or revoke a key",
    "read or write a secret",
    "add or remove a project member or an agent",
    "change another automation",
    "reach another project",
    "send a person's message",
    "archive everything",
    "publish or tag a release",
)
# the action types a request may NAME that the closed vocabulary does not have: refused as
# `never_action` with the sentence of the list above instead of the generic `unknown_action`
NEVER_TYPES = {
    "set_done": NEVER_DO[0],
    "done": NEVER_DO[0],
    "move": NEVER_DO[0],
    "owner_request": NEVER_DO[1],
    "delegation": NEVER_DO[1],
    "key": NEVER_DO[2],
    "secret": NEVER_DO[3],
    "member": NEVER_DO[4],
    "add_member": NEVER_DO[4],
    "remove_member": NEVER_DO[4],
    "project": NEVER_DO[6],
    "dm": NEVER_DO[7],
    "comment_as": NEVER_DO[7],
    "archive": NEVER_DO[8],
    "archive_all": NEVER_DO[8],
    "publish_release": NEVER_DO[9],
    "tag_release": NEVER_DO[9],
}


@dataclass
class Problem:
    path: str
    code: str
    message: str

    def out(self) -> dict[str, str]:
        return {"path": self.path, "code": self.code, "message": self.message}


@dataclass
class Checked:
    """A validated automation body (canonical key order) and every problem found."""

    body: dict[str, Any]
    problems: list[Problem] = field(default_factory=list)


def schema() -> dict[str, Any]:
    """The closed vocabulary and the limits: ONE text for the validator and the page."""
    return {
        "version": 1,
        "moments": list(MOMENTS),
        "statuses": list(STATUSES),
        "kinds": list(KINDS),
        "priorities": list(PRIORITIES),
        "whenTypes": [
            {"id": "created", "moment": "created"},
            {"id": "assigned", "moment": "assigned"},
            {"id": "moved", "moment": None},
            {"id": "archived", "moment": "archived"},
            {"id": "release_published", "moment": "release"},
            {"id": "quiet", "moment": "quiet"},
        ],
        "quietIn": list(QUIET_IN),
        "movedTo": list(MOVED_TO),
        "actionTypes": [
            {
                "id": "add_label",
                "fields": [{"name": "label", "type": "string", "required": True, "max": LABEL_MAX}],
            },
            {
                "id": "ask",
                "fields": [
                    {"name": "agent", "type": "agent", "required": True},
                    {
                        "name": "instruction",
                        "type": "string",
                        "required": True,
                        "max": INSTRUCTION_MAX,
                    },
                    {"name": "skill", "type": "skill", "required": False},
                ],
            },
            {"id": "send_to", "fields": [{"name": "agent", "type": "agent", "required": True}]},
            {
                "id": "add_checklist",
                "fields": [
                    {
                        "name": "title",
                        "type": "string",
                        "required": False,
                        "max": CHECKLIST_TITLE_MAX,
                    },
                    {
                        "name": "items",
                        "type": "lines",
                        "required": True,
                        "min": 1,
                        "max": CHECKLIST_ITEMS_MAX,
                        "lineMax": CHECKLIST_LINE_MAX,
                    },
                ],
            },
            {
                "id": "write_report",
                "fields": [
                    {
                        "name": "title",
                        "type": "string",
                        "required": True,
                        "max": REPORT_TITLE_MAX,
                    },
                    {
                        "name": "summary",
                        "type": "string",
                        "required": True,
                        "max": REPORT_SUMMARY_MAX,
                    },
                ],
            },
            {
                "id": "ask_person",
                "fields": [
                    {"name": "person", "type": "person", "required": True},
                    {
                        "name": "question",
                        "type": "string",
                        "required": True,
                        "max": INSTRUCTION_MAX,
                    },
                ],
            },
        ],
        "limits": {
            "nameMax": NAME_MAX,
            "labelMax": LABEL_MAX,
            "instructionMax": INSTRUCTION_MAX,
            "actionsMax": ACTIONS_MAX,
            "sendToMax": SEND_TO_MAX,
            "askPersonMax": ASK_PERSON_MAX,
            "checklistItemsMax": CHECKLIST_ITEMS_MAX,
            "checklistLineMax": CHECKLIST_LINE_MAX,
            "checklistTitleMax": CHECKLIST_TITLE_MAX,
            "reportTitleMax": REPORT_TITLE_MAX,
            "reportSummaryMax": REPORT_SUMMARY_MAX,
            "reportTokens": list(REPORT_TOKENS),
            "quietMinutesMin": QUIET_MIN,
            "quietMinutesMax": QUIET_MAX,
            "automationsPerProject": PER_PROJECT,
        },
        "agentTokens": [LEAD],
        "personTokens": [CREATOR],
        "agentRoles": list(AGENT_ROLES),
        "filters": ["kind", "priority", "label", "madeBy", "template", "to", "by"],
        "neverDo": list(NEVER_DO),
    }


def moment_of(when: dict[str, Any]) -> str:
    """The moment of the ticket's life an automation sits under: derived, never stored."""
    if when["type"] == "moved":
        return str(when["to"])
    return "release" if when["type"] == "release_published" else str(when["type"])


# -- the validator -----------------------------------------------------------------------------


def display_name(name: str) -> str:
    """An automation's name as DATA in a line a person or an agent reads: control characters
    removed, a double quote made a single one, at most 60 characters. Always shown in double
    quotes."""
    cleaned = "".join(ch for ch in name if ch.isprintable()).replace('"', "'")
    return cleaned[:NAME_MAX]


def _is_plain(text: str) -> bool:
    """Plain text on one line: no control character, no `<`, `>` or `](` (stored as text)."""
    return text.isprintable() and "<" not in text and ">" not in text and "](" not in text


def _agent_problem(reader: Reader, project_id: str, agent: str) -> tuple[str, str] | None:
    """(code, sentence) when `agent` cannot be named in this project's automation, else None."""
    if agent == LEAD:
        return None  # the project's lead at run time (S4 checks again)
    if _AGENT.fullmatch(agent) is None:
        return "agent_unknown", f"'{agent}' is not an agent of this project"
    row = reader.query_one("SELECT * FROM agents WHERE principal_id = ?", (agent,))
    if row is None:
        return "agent_unknown", f"There is no agent '{agent}'"
    if row["disabled"]:
        return "agent_disabled", f"{agent} is switched off"
    if row["role"] != "lead":
        return "agent_not_lead", f"{agent} is not a lead: only a lead receives tickets"
    if row["external"]:
        return (
            "agent_external",
            f"{agent} is an external bot: automations send only to the project's own agents",
        )
    member = reader.query_one(
        "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?", (agent, project_id)
    ) or reader.query_one(
        "SELECT 1 FROM projects WHERE id = ? AND lead_id = ?", (project_id, agent)
    )
    if member is None:
        return (
            "agent_not_in_project",
            f"{agent} is not in this project: an automation never reaches another project",
        )
    return None


def label_unknown_message(label: str) -> str:
    return f"The label '{label}' does not exist in this project"


def _label_problem(reader: Reader, project_id: str, label: Any) -> tuple[str, str] | None:
    if not isinstance(label, str) or not 1 <= len(label) <= LABEL_MAX or not label.isprintable():
        return "label_unknown", f"A label name is 1 to {LABEL_MAX} plain characters"
    if label in RESERVED_LABELS:
        return "label_reserved", f"'{label}' is a reserved label: automations never use it"
    found = reader.query_one(
        "SELECT 1 FROM labels WHERE name = ? AND (project_id = ? OR project_id IS NULL)",
        (label, project_id),
    )
    if found is None:
        return "label_unknown", label_unknown_message(label)
    return None


def _check_quiet(raw: dict[str, Any], problems: list[Problem]) -> dict[str, Any]:
    """CL-312 7a: `{type: quiet, in: <planned|in_progress|review>, minutes: 15..10080}`."""
    for key in raw:
        if key not in ("type", "in", "minutes"):
            problems.append(
                Problem(f"when.{key}", "when_extra_field", f"'{key}' is not part of a quiet When")
            )
    where, minutes = raw.get("in"), raw.get("minutes")
    when: dict[str, Any] = {"type": "quiet"}
    if where not in QUIET_IN:
        problems.append(
            Problem("when.in", "when_in_invalid", f"'in' is one of: {', '.join(QUIET_IN)}")
        )
    else:
        when["in"] = where
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, int)
        or not (QUIET_MIN <= minutes <= QUIET_MAX)
    ):
        problems.append(
            Problem(
                "when.minutes",
                "when_minutes_invalid",
                f"'minutes' is a whole number from {QUIET_MIN} to {QUIET_MAX}",
            )
        )
    else:
        when["minutes"] = minutes
    return when


def _check_when(raw: Any, problems: list[Problem]) -> dict[str, Any]:
    if not isinstance(raw, dict) or raw.get("type") not in WHEN_TYPES:
        problems.append(
            Problem("when.type", "when_invalid", f"Choose when it acts: {', '.join(WHEN_TYPES)}")
        )
        return {"type": "created"}
    kind = raw["type"]
    if kind == "quiet":
        return _check_quiet(raw, problems)
    extra = [k for k in raw if k not in ("type", "from", "to")]
    for key in extra:
        problems.append(Problem(f"when.{key}", "when_extra_field", f"'{key}' is not part of When"))
    if kind != "moved":
        for key in ("from", "to"):
            if key in raw:
                problems.append(
                    Problem(
                        f"when.{key}", "when_extra_field", "Only a move has a 'from' and a 'to'"
                    )
                )
        return {"type": kind}
    when: dict[str, Any] = {"type": "moved"}
    source = raw.get("from")
    if source is not None and source not in STATUSES:
        problems.append(
            Problem(
                "when.from", "when_invalid", f"'from' is a status or empty: {', '.join(STATUSES)}"
            )
        )
        source = None
    target = raw.get("to")
    if target is None:
        problems.append(Problem("when.to", "when_to_missing", "Choose where the ticket moves to"))
    elif target == "backlog":
        problems.append(
            Problem(
                "when.to",
                "when_to_not_a_moment",
                "Backlog is where a ticket starts: choose Planned, In progress, Review or Done",
            )
        )
    elif target not in MOVED_TO:
        problems.append(
            Problem("when.to", "when_invalid", f"'to' is one of: {', '.join(MOVED_TO)}")
        )
    when["from"] = source
    when["to"] = target
    return when


def _check_to(value: Any) -> dict[str, str] | str:
    """`to`: who a ticket was assigned TO: {kind?: agent|user, role?: an agent role}."""
    if not isinstance(value, dict) or not value or set(value) - {"kind", "role"}:
        return "to is {kind: agent or user, role: an agent role}: at least one of them"
    if "kind" in value and value["kind"] not in ("agent", "user"):
        return "to.kind is agent or user"
    if "role" in value and value["role"] not in AGENT_ROLES:
        return f"to.role is one of: {', '.join(AGENT_ROLES)}"
    return {k: value[k] for k in ("kind", "role") if k in value}


CHOOSE_FILTERS_AGAIN = (
    "A filter of this automation cannot be read, so it does not run."
    " Choose its filters again and save it"
)


CHOOSE_ACTIONS_AGAIN = (
    "The actions of this automation cannot be read, so it does not run."
    " Choose its actions again and save it"
)


def unreadable_actions(actions: list[dict[str, Any]]) -> list[int]:
    """Where the STORED actions stand that are damaged, or that this version does not know."""
    return [at for at, action in enumerate(actions) if action.get("type") not in ACTION_TYPES]


def _damaged_actions_chosen_again(reader: Reader, automation_id: str, actions: Any) -> bool:
    """Leaving the damaged one out is no choice: nobody would hear that it no longer happens."""
    row = reader.query_one("SELECT actions_json FROM automations WHERE id = ?", (automation_id,))
    stored = _stored_actions(row["actions_json"]) if row is not None else []
    damaged = unreadable_actions(stored)
    if not damaged:
        return True
    left = [action for at, action in enumerate(stored) if at not in damaged]
    return (
        isinstance(actions, list)
        and actions not in ([], left)
        and all(isinstance(a, dict) for a in actions)
        and not unreadable_actions(actions)
    )


def _damaged_chosen_again(
    reader: Reader, automation_id: str, filters: dict[str, Any], when_type: str
) -> bool:
    """A damaged filter that is left out makes the automation run for more tickets than it was meant
    for. So each one that can be chosen has to be chosen; of one that this version does not know,
    another choice than what is left has to be made."""
    row = reader.query_one("SELECT filters_json FROM automations WHERE id = ?", (automation_id,))
    stored = _stored_filters(row["filters_json"]) if row is not None else {}
    damaged = unreadable_filters(stored)
    if not damaged:
        return True
    names = {*_WORD_FILTERS, "madeBy", *(("to", "by") if when_type == "assigned" else ())}
    left = {name: value for name, value in stored.items() if name not in damaged}
    return bool(filters) and filters != left and all(n in filters for n in damaged if n in names)


def _check_filters(
    reader: Reader, project_id: str, raw: Any, problems: list[Problem], when_type: str = "created"
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        problems.append(Problem("filters", "body_invalid", "filters is an object"))
        return {}
    out: dict[str, Any] = {}
    for key, value in raw.items():
        path = f"filters.{key}"
        if key == "kind":
            if value in KINDS:
                out[key] = value
            else:
                problems.append(
                    Problem(path, "filter_value_invalid", f"kind is one of: {', '.join(KINDS)}")
                )
        elif key == "priority":
            if value in PRIORITIES:
                out[key] = value
            else:
                problems.append(
                    Problem(
                        path, "filter_value_invalid", f"priority is one of: {', '.join(PRIORITIES)}"
                    )
                )
        elif key == "label":
            why = _label_problem(reader, project_id, value)
            if why is None:
                out[key] = value
            else:
                problems.append(Problem(path, why[0], why[1]))
        elif key == "template":
            known = (
                isinstance(value, str)
                and reader.query_one("SELECT 1 FROM ticket_templates WHERE name = ?", (value,))
                is not None
            )
            if known:
                out[key] = value
            else:
                problems.append(
                    Problem(path, "template_unknown", "There is no ticket template with that name")
                )
        elif key in ("to", "by") and when_type != "assigned":
            problems.append(
                Problem(
                    path,
                    "filter_unknown",
                    "to and by only apply when a ticket is assigned",
                )
            )
        elif key == "to":
            checked = _check_to(value)
            if isinstance(checked, dict):
                out[key] = checked
            else:
                problems.append(Problem(path, "filter_value_invalid", checked))
        elif key in ("by", "madeBy"):
            made = _check_made_by(reader, value)
            if isinstance(made, dict):
                out[key] = made
            else:
                problems.append(Problem(path, "made_by_unknown", made))
        else:
            problems.append(
                Problem(
                    path,
                    "filter_unknown",
                    f"'{key}' is not a filter: use kind, priority, label, madeBy or template",
                )
            )
    return out


def _check_made_by(reader: Reader, value: Any) -> dict[str, str] | str:
    if not isinstance(value, dict) or len(value) != 1:
        return "madeBy is either {kind: user or agent} or {id: a person or an agent}"
    if "kind" in value:
        return (
            {"kind": value["kind"]}
            if value["kind"] in ("user", "agent")
            else "madeBy.kind is user or agent"
        )
    if "id" in value and isinstance(value["id"], str):
        row = reader.query_one("SELECT kind FROM principals WHERE id = ?", (value["id"],))
        if row is not None and row["kind"] in ("user", "agent"):
            return {"id": value["id"]}
        return f"There is nobody called '{value['id']}'"
    return "madeBy is either {kind: user or agent} or {id: a person or an agent}"


def _check_actions(
    reader: Reader, project_id: str, raw: Any, skills_dir: Path, problems: list[Problem]
) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        problems.append(Problem("actions", "actions_empty", "Add at least one action"))
        return []
    if len(raw) > ACTIONS_MAX:
        problems.append(Problem("actions", "actions_too_many", f"At most {ACTIONS_MAX} actions"))
        raw = raw[:ACTIONS_MAX]
    out: list[dict[str, Any]] = []
    sends = 0
    asks = 0
    checklists = 0
    reports = 0
    for index, action in enumerate(raw):
        path = f"actions[{index}]"
        if not isinstance(action, dict):
            problems.append(Problem(path, "unknown_action", "An action is an object with a type"))
            continue
        kind = action.get("type")
        if kind not in ACTION_TYPES:
            never = NEVER_TYPES.get(str(kind).lower()) if isinstance(kind, str) else None
            if never is not None:
                problems.append(
                    Problem(f"{path}.type", "never_action", f"An automation can never {never}")
                )
            else:
                problems.append(
                    Problem(
                        f"{path}.type",
                        "unknown_action",
                        f"'{kind}' is not an action: use add_label, ask, send_to, ask_person,"
                        " add_checklist or write_report",
                    )
                )
            continue
        fields = {
            "add_label": ("label",),
            "ask": ("agent", "instruction", "skill"),
            "send_to": ("agent",),
            "ask_person": ("person", "question"),
            "add_checklist": ("title", "items"),
            "write_report": ("title", "summary"),
        }[kind]
        for key in action:
            if key != "type" and key not in fields:
                problems.append(
                    Problem(
                        f"{path}.{key}", "action_field_unknown", f"'{key}' is not part of {kind}"
                    )
                )
        clean: dict[str, Any] = {"type": kind}
        if kind == "add_label":
            if "label" not in action:
                problems.append(Problem(f"{path}.label", "action_field_missing", "Name the label"))
            else:
                why = _label_problem(reader, project_id, action["label"])
                if why is not None:
                    problems.append(Problem(f"{path}.label", why[0], why[1]))
                else:
                    clean["label"] = action["label"]
        elif kind == "add_checklist":
            checklists += 1
            if checklists > 1:
                problems.append(
                    Problem(
                        path,
                        "add_checklist_twice",
                        "One automation puts one list on a ticket: the list is made once",
                    )
                )
            _check_checklist(action, path, clean, problems)
        elif kind == "write_report":
            reports += 1
            if reports > WRITE_REPORT_MAX:
                problems.append(
                    Problem(path, "write_report_twice", "One automation writes one report")
                )
            _check_write_report(action, path, clean, problems)
        elif kind == "ask_person":
            asks += 1
            if asks > ASK_PERSON_MAX:
                problems.append(
                    Problem(
                        path,
                        "ask_person_twice",
                        "One automation asks one person: a ticket waits on one person",
                    )
                )
            _check_ask_person(reader, action, path, clean, problems)
        else:
            if not isinstance(action.get("agent"), str) or not action.get("agent"):
                problems.append(
                    Problem(
                        f"{path}.agent", "action_field_missing", "Choose an agent of this project"
                    )
                )
            else:
                why = _agent_problem(reader, project_id, action["agent"])
                if why is not None:
                    problems.append(Problem(f"{path}.agent", why[0], why[1]))
                else:
                    clean["agent"] = action["agent"]
            if kind == "send_to":
                sends += 1
                if sends > SEND_TO_MAX:
                    problems.append(
                        Problem(
                            path,
                            "send_to_twice",
                            "One automation sends once: two sends would always conflict",
                        )
                    )
            else:
                _check_ask(action, path, skills_dir, clean, problems)
        out.append(clean)
    return out


def checklist_problem(items: Any, title: Any) -> tuple[str, str] | None:
    """CL-373 b: the same rule at save and at run time: 1 to 8 plain lines of at most 120
    characters, and an optional plain title of at most 80."""
    if title is not None and (
        not isinstance(title, str)
        or not title.strip()
        or len(title) > CHECKLIST_TITLE_MAX
        or not _is_plain(title)
    ):
        return (
            "checklist_title",
            f"The title is plain text of at most {CHECKLIST_TITLE_MAX} characters",
        )
    if not isinstance(items, list) or not 1 <= len(items) <= CHECKLIST_ITEMS_MAX:
        return "checklist_items", f"Write 1 to {CHECKLIST_ITEMS_MAX} lines"
    for line in items:
        if (
            not isinstance(line, str)
            or not line.strip()
            or len(line.strip()) > CHECKLIST_LINE_MAX
            or not _is_plain(line)
        ):
            return (
                "checklist_line",
                f"Each line is plain text of at most {CHECKLIST_LINE_MAX} characters:"
                " no links, no HTML",
            )
    return None


def report_problem(title: Any, summary: Any) -> tuple[str, str, str] | None:
    """CL-498 S4, the same rule at save and at run time: (field, code, sentence) for a title (at
    most 120 characters) or a summary (at most 280) that is not plain text on one line, or that
    uses a `{placeholder}` outside the closed set {ticket}, {key}, {moment}, {release}."""
    for name, value, most in (
        ("title", title, REPORT_TITLE_MAX),
        ("summary", summary, REPORT_SUMMARY_MAX),
    ):
        if not isinstance(value, str) or not value.strip():
            return name, "action_field_missing", f"Write the {name} of the report"
        if len(value) > most:
            return name, f"report_{name}_long", f"The {name} is at most {most} characters"
        if not _is_plain(value):
            return (
                name,
                f"report_{name}_not_plain",
                "Write plain text on one line: no links, no HTML",
            )
        for token in _TOKEN.findall(value):
            if token not in REPORT_TOKENS:
                return (
                    name,
                    "report_placeholder",
                    f"{{{token}}} is not a placeholder: use "
                    + ", ".join("{" + t + "}" for t in REPORT_TOKENS),
                )
        if "{" in _TOKEN.sub("", value) or "}" in _TOKEN.sub("", value):
            return name, "report_placeholder", "A { or } must be one of the placeholders"
    return None


def _check_write_report(
    action: dict[str, Any], path: str, clean: dict[str, Any], problems: list[Problem]
) -> None:
    """CL-498 S4: `write_report {title, summary}`."""
    why = report_problem(action.get("title"), action.get("summary"))
    if why is not None:
        problems.append(Problem(f"{path}.{why[0]}", why[1], why[2]))
        return
    clean["title"] = action["title"].strip()
    clean["summary"] = action["summary"].strip()


def _check_checklist(
    action: dict[str, Any], path: str, clean: dict[str, Any], problems: list[Problem]
) -> None:
    """CL-373 b: `add_checklist {title?, items}`."""
    if "items" not in action:
        problems.append(Problem(f"{path}.items", "action_field_missing", "Write the lines"))
        return
    why = checklist_problem(action["items"], action.get("title"))
    if why is not None:
        field = "title" if why[0] == "checklist_title" else "items"
        problems.append(Problem(f"{path}.{field}", why[0], why[1]))
        return
    if action.get("title") is not None:
        clean["title"] = action["title"].strip()
    clean["items"] = [line.strip() for line in action["items"]]


def _check_ask_person(
    reader: Reader,
    action: dict[str, Any],
    path: str,
    clean: dict[str, Any],
    problems: list[Problem],
) -> None:
    """CL-312 7b: WHO (an enabled person, or `@creator`) and WHAT (one plain line)."""
    person = action.get("person")
    if not isinstance(person, str) or not person:
        problems.append(
            Problem(f"{path}.person", "action_field_missing", "Choose the person to ask")
        )
    elif person != CREATOR and not waits.enabled_person(reader, person):
        problems.append(
            Problem(f"{path}.person", "person_unknown", f"'{person}' is not an enabled person")
        )
    else:
        clean["person"] = person
    text = action.get("question")
    if not isinstance(text, str) or not text.strip():
        problems.append(
            Problem(f"{path}.question", "action_field_missing", "Write the question for the person")
        )
    elif len(text) > INSTRUCTION_MAX:
        problems.append(
            Problem(
                f"{path}.question",
                "question_too_long",
                f"The question is at most {INSTRUCTION_MAX} characters",
            )
        )
    elif not _is_plain(text):
        problems.append(
            Problem(
                f"{path}.question",
                "question_not_plain",
                "Write plain text on one line: no links, no HTML",
            )
        )
    else:
        clean["question"] = text.strip()


def _check_ask(
    action: dict[str, Any],
    path: str,
    skills_dir: Path,
    clean: dict[str, Any],
    problems: list[Problem],
) -> None:
    text = action.get("instruction")
    if not isinstance(text, str) or not text.strip():
        problems.append(
            Problem(
                f"{path}.instruction", "action_field_missing", "Write the instruction for the agent"
            )
        )
    elif len(text) > INSTRUCTION_MAX:
        problems.append(
            Problem(
                f"{path}.instruction",
                "instruction_too_long",
                f"The instruction is at most {INSTRUCTION_MAX} characters",
            )
        )
    elif not _is_plain(text):
        problems.append(
            Problem(
                f"{path}.instruction",
                "instruction_not_plain",
                "Write plain text on one line: no links, no HTML",
            )
        )
    else:
        clean["instruction"] = text.strip()
    skill = action.get("skill")
    if skill is not None:
        if (
            not isinstance(skill, str)
            or _SKILL.fullmatch(skill) is None
            or not (skills_dir / skill / "skill.json").is_file()
        ):
            problems.append(
                Problem(f"{path}.skill", "skill_unknown", f"There is no reviewed skill '{skill}'")
            )
        else:
            clean["skill"] = skill


def validate(
    reader: Reader,
    project: sqlite3.Row,
    raw: Any,
    skills_dir: Path,
    *,
    editing: str | None = None,
) -> Checked:
    """The ONE validator (POST, PUT and the read-only validate route). Reports EVERY problem, in
    body
    order, each with the path of the part, a stable code and one plain sentence. Never raises for a
    bad body. `editing` = the id of the automation being replaced (the project limit does not count
    it twice)."""
    problems: list[Problem] = []
    if not isinstance(raw, dict):
        return Checked({}, [Problem("", "body_invalid", "An automation is an object")])
    project_id = str(project["id"])
    for key in raw:
        if key not in (
            "name",
            "when",
            "filters",
            "actions",
            "stopAfter",
            "state",
            "position",
            "moment",
            "id",
            "version",
        ):
            problems.append(
                Problem(str(key), "body_invalid", f"'{key}' is not part of an automation")
            )
    name = raw.get("name")
    clean_name = name.strip() if isinstance(name, str) else ""
    # a line break is looked for BEFORE the strip (CL-380)
    raw_not_plain = isinstance(name, str) and not name.isprintable()
    if not 1 <= len(clean_name) <= NAME_MAX:
        problems.append(
            Problem(
                "name", "name_invalid", f"Give the automation a name of 1 to {NAME_MAX} characters"
            )
        )
    elif raw_not_plain or not clean_name.isprintable() or '"' in clean_name or ": " in clean_name:
        # a name is shown inside a line others read ("from system: automation <name>"): it can
        # never look like an instruction (no line break, no double quote, no colon + space)
        problems.append(
            Problem(
                "name",
                "name_not_plain",
                'A name is one line without a double quote and without ": "',
            )
        )
    when = _check_when(raw.get("when"), problems)
    filters = _check_filters(
        reader, project_id, raw.get("filters", {}), problems, str(when.get("type"))
    )
    if editing and not _damaged_chosen_again(reader, editing, filters, str(when.get("type"))):
        problems = [p for p in problems if p.path.split(".")[0] != "filters"]
        problems.append(Problem("filters", "filters_unreadable", CHOOSE_FILTERS_AGAIN))
    actions = _check_actions(reader, project_id, raw.get("actions"), skills_dir, problems)
    if editing and not _damaged_actions_chosen_again(reader, editing, raw.get("actions")):
        problems = [p for p in problems if not p.path.startswith("actions")]
        problems.append(Problem("actions", "actions_unreadable", CHOOSE_ACTIONS_AGAIN))
    stop_after = raw.get("stopAfter", False)
    if not isinstance(stop_after, bool):
        problems.append(Problem("stopAfter", "body_invalid", "stopAfter is true or false"))
        stop_after = False
    state = raw.get("state", "draft")
    if state not in STATES:
        problems.append(
            Problem("state", "state_invalid", f"The state is one of: {', '.join(STATES)}")
        )
        state = "draft"
    body: dict[str, Any] = {
        "name": clean_name,
        "state": state,
        "when": when,
        "filters": filters,
        "actions": actions,
        "stopAfter": stop_after,
    }
    position = raw.get("position")
    if position is not None:
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            problems.append(
                Problem("position", "position_invalid", "The position is a whole number from 0")
            )
        else:
            body["position"] = position
    live = reader.query_one(
        "SELECT COUNT(*) AS n FROM automations WHERE project_id = ? AND deleted_at IS NULL"
        " AND state <> 'declined' AND id <> ?",
        (project_id, editing or ""),
    )
    if live is not None and live["n"] >= PER_PROJECT:
        problems.append(
            Problem("", "too_many_automations", f"A project has at most {PER_PROJECT} automations")
        )
    return Checked(body, problems)


def refusal(problems: list[Problem]) -> ApiError:
    return ApiError(
        "validation_error",
        "The automation cannot be saved: " + "; ".join(p.message for p in problems[:3]),
        {"errors": [p.out() for p in problems]},
    )


# -- reading -----------------------------------------------------------------------------------


def _stored_filters(text: str) -> dict[str, Any]:
    """What is no object at all is kept as a filter that nobody knows: never as "no filters"."""
    try:
        filters = json.loads(text)
    except ValueError:
        filters = None
    return filters if isinstance(filters, dict) else {"unreadable": filters}


def _stored_actions(text: str) -> list[dict[str, Any]]:
    """What is no action at all is kept as one that nobody knows: a run refuses it."""
    try:
        actions = json.loads(text)
    except ValueError:
        actions = None
    found = actions if isinstance(actions, list) else [None]
    return [a if isinstance(a, dict) else {"type": "unreadable"} for a in found]


def _body_of(row: sqlite3.Row) -> dict[str, Any]:
    when: dict[str, Any] = {"type": row["when_type"]}
    if row["when_type"] == "moved":
        when["from"] = row["when_from"]
        when["to"] = row["when_to"]
    elif (
        row["when_type"] == "quiet"
    ):  # stored in the two generic columns: the status and the minutes
        when["in"] = row["when_from"]
        when["minutes"] = int(row["when_to"])
    return {
        "name": row["name"],
        "state": row["state"],
        "when": when,
        "filters": _stored_filters(row["filters_json"]),
        "actions": _stored_actions(row["actions_json"]),
        "stopAfter": bool(row["stop_after"]),
        "position": row["position"],
    }


def view(row: sqlite3.Row, slug: str) -> dict[str, Any]:
    """AutomationOut."""
    body = _body_of(row)
    return {
        "id": row["id"],
        "projectSlug": slug,
        **body,
        "moment": moment_of(body["when"]),
        "version": row["version"],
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


def agents_of(shown: dict[str, Any]) -> set[str]:
    """Who an automation names: who gets or does something, and who made or assigned the ticket."""
    filters = shown["filters"]
    named = [a.get("agent") for a in shown["actions"]]
    named += [by.get("id") for key in ("madeBy", "by") if isinstance(by := filters.get(key), dict)]
    return {str(name) for name in named if name and name != LEAD}


def _with_removed(reader: Reader, shown: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for one in shown:
        one["unreadableFilters"] = unreadable_filters(one["filters"])
        one["unreadableActions"] = unreadable_actions(one["actions"])
    return removed_agents.with_removed(reader, "automation_revisions", shown, agents_of)


def list_automations(reader: Reader, project: sqlite3.Row) -> list[dict[str, Any]]:
    rows = reader.query(
        "SELECT * FROM automations WHERE project_id = ? AND deleted_at IS NULL"
        " AND state IN ('draft', 'on', 'off')",
        (project["id"],),
    )
    shown = _with_removed(reader, [view(r, str(project["slug"])) for r in rows])
    return sorted(shown, key=lambda a: (MOMENTS.index(a["moment"]), a["position"], a["id"]))


def settings(reader: Reader, project_id: str) -> dict[str, Any]:
    row = reader.query_one("SELECT * FROM automation_settings WHERE project_id = ?", (project_id,))
    if row is None:
        return {"enabled": False, "version": 0, "updatedBy": None, "updatedAt": None}
    return {
        "enabled": bool(row["enabled"]),
        "version": row["version"],
        "updatedBy": row["updated_by"],
        "updatedAt": row["updated_at"],
    }


# -- writing -----------------------------------------------------------------------------------


def _require_admin(principal: Principal) -> None:
    """The route checked it; the domain checks again: a person who is an admin writes."""
    if not principal.is_admin:
        raise ApiError("forbidden", "Admin only")


def _revision(
    tx: Tx, automation_id: str, version: int, actor: str, before: Any, after: Any
) -> None:
    tx.execute(
        "INSERT INTO automation_revisions (automation_id, version, actor_id, ts, before_json,"
        " after_json) VALUES (?, ?, ?, ?, ?, ?)",
        (
            automation_id,
            version,
            actor,
            now_iso(),
            None if before is None else dumps(before),
            None if after is None else dumps(after),
        ),
    )


def _live(tx: Tx, project_id: str, automation_id: str) -> sqlite3.Row:
    row = tx.query_one(
        "SELECT * FROM automations WHERE id = ? AND project_id = ? AND deleted_at IS NULL"
        " AND state IN ('draft', 'on', 'off')",
        (automation_id, project_id),
    )
    if row is None:
        raise ApiError("not_found", "Automation not found")
    return row


def _stale(row: sqlite3.Row) -> ApiError:
    return ApiError(
        "version_conflict",
        "The automation changed since it was loaded",
        {"currentVersion": row["version"]},
    )


def _next_position(tx: Reader, project_id: str, moment: str) -> int:
    rows = tx.query(
        "SELECT * FROM automations WHERE project_id = ? AND deleted_at IS NULL", (project_id,)
    )
    positions = [r["position"] for r in rows if moment_of(_body_of(r)["when"]) == moment]
    return max(positions) + 1 if positions else 0


def _columns(body: dict[str, Any]) -> tuple[Any, ...]:
    when = body["when"]
    return (
        body["name"],
        body["state"],
        when["type"],
        when.get("from", when.get("in")),
        when.get("to", None if "minutes" not in when else str(when["minutes"])),
        dumps(body["filters"]),
        dumps(body["actions"]),
        int(body["stopAfter"]),
    )


def create_automation(
    db: Database, bus: Bus | None, *, principal: Principal, slug: str, raw: Any, skills_dir: Path
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        checked = validate(tx, project, raw, skills_dir)
        if checked.problems:
            raise refusal(checked.problems)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        return insert_checked(tx, principal, project, slug, checked.body)


def insert_checked(
    tx: Tx, principal: Principal, project: sqlite3.Row, slug: str, body: dict[str, Any]
) -> dict[str, Any]:
    """Store a body the validator passed (in the caller's transaction): the row, its first revision
    and the audit entry."""
    moment = moment_of(body["when"])
    position = body.get("position")
    if position is None:
        position = _next_position(tx, str(project["id"]), moment)
    automation_id = new_id(PREFIXES["automation"])
    now = now_iso()
    tx.execute(
        "INSERT INTO automations (id, project_id, name, position, state, when_type, when_from,"
        " when_to, filters_json, actions_json, stop_after, version, created_by, created_at,"
        " updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
        (
            automation_id,
            project["id"],
            body["name"],
            position,
            *_columns(body)[1:],
            principal.id,
            now,
            principal.id,
            now,
        ),
    )
    row = _live(tx, str(project["id"]), automation_id)
    _revision(tx, automation_id, 1, principal.id, None, view(row, slug))
    audit.record(
        tx,
        actor_id=principal.id,
        action="automations.create",
        target_id=automation_id,
        evidence={"automationId": automation_id, "name": body["name"], "moment": moment},
        outcome="created",
    )
    return view(row, slug)


def _only_off(before: dict[str, Any], raw: Any) -> bool:
    """Is this the saved automation as it stands, only switched off?"""
    if not isinstance(raw, dict) or raw.get("state") != "off":
        return False
    sent = {"position": before["position"]} | {k: v for k, v in raw.items() if k in before}
    return sent == before | {"state": "off"}


def update_automation(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    automation_id: str,
    version: int,
    raw: Any,
    skills_dir: Path,
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _live(tx, str(project["id"]), automation_id)
        if old["version"] != version:
            raise _stale(old)
        before = _body_of(old)
        if _only_off(before, raw):  # it stops something, so it is never refused
            role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
            tx.execute(
                "UPDATE automations SET state = 'off', version = version + 1, updated_by = ?,"
                " updated_at = ? WHERE id = ?",
                (principal.id, now_iso(), automation_id),
            )
        else:
            checked = validate(tx, project, raw, skills_dir, editing=automation_id)
            if checked.problems:
                raise refusal(checked.problems)
            role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
            body = checked.body
            tx.execute(
                "UPDATE automations SET name = ?, position = ?, state = ?, when_type = ?,"
                " when_from = ?,"
                " when_to = ?, filters_json = ?, actions_json = ?, stop_after = ?,"
                " version = version + 1, updated_by = ?, updated_at = ? WHERE id = ?",
                (
                    body["name"],
                    body.get("position", old["position"]),
                    *_columns(body)[1:],
                    principal.id,
                    now_iso(),
                    automation_id,
                ),
            )
        row = _live(tx, str(project["id"]), automation_id)
        after = _body_of(row)
        changed = [
            k
            for k in ("name", "state", "when", "filters", "actions", "stopAfter", "position")
            if before[k] != after[k]
        ]
        _revision(tx, automation_id, row["version"], principal.id, view(old, slug), view(row, slug))
        small = {"name", "state", "stopAfter", "position"}
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.update",
            target_id=automation_id,
            evidence={
                "automationId": automation_id,
                "name": after["name"],
                "changed": changed,
                # the small changed fields only (a name is at most 60 plain characters); filters and
                # actions appear as names in `changed`, their text is in the revision
                "before": {k: before[k] for k in changed if k in small}
                | ({"moment": moment_of(before["when"])} if "when" in changed else {}),
                "after": {k: after[k] for k in changed if k in small}
                | ({"moment": moment_of(after["when"])} if "when" in changed else {}),
                "version": row["version"],
            },
            outcome="updated",
        )
        return view(row, slug)


def delete_automation(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    automation_id: str,
    version: int,
) -> dict[str, Any]:
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _live(tx, str(project["id"]), automation_id)
        if old["version"] != version:
            raise _stale(old)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        now = now_iso()
        tx.execute(
            "UPDATE automations SET deleted_at = ?, version = version + 1, updated_by = ?,"
            " updated_at = ? WHERE id = ?",
            (now, principal.id, now, automation_id),
        )
        row = tx.query_one("SELECT * FROM automations WHERE id = ?", (automation_id,))
        assert row is not None
        # the history keeps the whole AutomationOut: a delete's after-image is the soft-deleted
        # snapshot (with `deletedAt`), never null
        _revision(tx, automation_id, row["version"], principal.id, view(old, slug), view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.delete",
            target_id=automation_id,
            evidence={"automationId": automation_id, "name": old["name"]},
            outcome="deleted",
        )
        return view(row, slug)


def naming(tx: Reader, name: str) -> list[sqlite3.Row]:
    """The automations that name an agent, whatever their state, each with its project."""
    return tx.query(
        "SELECT a.*, p.slug FROM automations a JOIN projects p ON p.id = a.project_id"
        " WHERE a.deleted_at IS NULL AND a.state <> 'declined'"
        # what is damaged names nobody
        " AND (EXISTS (SELECT 1 FROM"
        " json_each(CASE WHEN json_valid(a.actions_json) THEN a.actions_json ELSE '[]' END) x"
        " WHERE json_extract(CASE x.type WHEN 'object' THEN x.value ELSE '{}' END, '$.agent') = ?1)"
        " OR CASE WHEN json_valid(a.filters_json) THEN"
        " json_extract(a.filters_json, '$.madeBy.id') = ?1"
        " OR json_extract(a.filters_json, '$.by.id') = ?1 END) ORDER BY p.slug, a.name",
        (name,),
    )


def pause_for_removed_agent(tx: Tx, name: str, *, actor_id: str) -> tuple[list[str], list[str]]:
    """The removal of an agent, in its transaction (CL-952): each automation that names it and is
    `on` goes `off`; a person chooses who takes it over. The names of these automations, each with
    its project; and those of the ones that were not on: nothing changes there, but they still name
    the agent."""
    found = naming(tx, name)
    paused = []
    for old in (row for row in found if row["state"] == "on"):
        _pause(tx, old, str(old["slug"]), actor_id)
        paused.append(f"{old['name']} ({old['slug']})")
    return paused, [f"{row['name']} ({row['slug']})" for row in found if row["state"] != "on"]


def _pause(tx: Tx, old: sqlite3.Row, slug: str, actor_id: str) -> None:
    automation_id = str(old["id"])
    tx.execute(
        "UPDATE automations SET state = 'off', version = version + 1, updated_by = ?,"
        " updated_at = ? WHERE id = ?",
        (actor_id, now_iso(), automation_id),
    )
    row = _live(tx, str(old["project_id"]), automation_id)
    _revision(tx, automation_id, row["version"], actor_id, view(old, slug), view(row, slug))
    audit.record(
        tx,
        actor_id=actor_id,
        action="automations.update",
        target_id=automation_id,
        evidence={
            "automationId": automation_id,
            "name": old["name"],
            "changed": ["state"],
            "before": {"state": "on"},
            "after": {"state": "off"},
            "version": row["version"],
        },
        outcome="updated",
    )


def paused_instead(tx: Tx, row: sqlite3.Row, slug: str, *, actor_id: str) -> bool:
    """An automation that would run now (CL-943). It names an agent that was removed after a person
    last chose it: it goes off and does nothing, also when there is an agent of that name again."""
    shown = view(row, slug)
    if removed_agents.gone_from(tx, "automation_revisions", shown, agents_of) is None:
        return False
    _pause(tx, row, slug, actor_id)
    return True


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
    """The per-project switch: CAS on `version` (0 = no row yet). Turning it on runs nothing."""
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
                "INSERT INTO automation_settings (project_id, enabled, version, updated_by,"
                " updated_at) VALUES (?, ?, 1, ?, ?)",
                (project["id"], int(enabled), principal.id, now),
            )
        else:
            tx.execute(
                "UPDATE automation_settings SET enabled = ?, version = version + 1,"
                " updated_by = ?, updated_at = ? WHERE project_id = ?",
                (int(enabled), principal.id, now, project["id"]),
            )
        after = settings(tx, str(project["id"]))
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.switch",
            target_id=f"automations-{slug}",
            evidence={"before": current["enabled"], "after": enabled, "version": after["version"]},
            outcome="switched",
        )
        return after


# -- plan(): pure, and the preview (CL-312 S2) -----------------------------------------------------
# `plan` decides what a set of automations would do for ONE event of ONE ticket. It is PURE: plain
# values in, plain values out, no database, no clock, no randomness (same event + same automations =
# same plan). The preview reads history and builds those values; S4 will build them from the event
# of the transaction and call the SAME function, so the preview and the run never disagree.

PREVIEW_LIMIT = 20
SCAN_CAP = 2000  # the most project events one preview examines, whatever matches
# The project's newest events by `idx_events_project_seq` (migration 072): a range scan that stops
# after the limit, so the database work is bounded by the cap, not by the project's history.
RECENT_EVENTS_SQL = (
    "SELECT e.seq, e.ts, e.type, e.payload, e.ticket_id, e.actor_id FROM events e"
    " WHERE e.project_id = ? ORDER BY e.seq DESC LIMIT ?"
)
EVENT_TYPE = {
    "created": "ticket.created",
    "moved": "ticket.moved",
    "archived": "ticket.archived",
    # a release is PUBLISHED: `release.published` on its carrier ticket (CL-498 S4;
    # `release.created` is the draft, which this moment used to name by mistake)
    "release_published": "release.published",
    # a ticket's assignee changed: `ticket.updated` whose payload carries `assignee.new` (CL-312 7c)
    "assigned": "ticket.updated",
    # CL-312 7a: the watchdog tick emits it once per ticket and quiet stretch
    "quiet": "ticket.quiet",
}


@dataclass(frozen=True)
class RuleView:
    id: str
    name: str
    position: int
    when: dict[str, Any]
    filters: dict[str, Any]
    actions: tuple[dict[str, Any], ...]
    stop_after: bool

    @property
    def moment(self) -> str:
        return moment_of(self.when)


@dataclass(frozen=True)
class EventView:
    type: str  # created | moved | archived | release_published
    seq: int
    ts: str
    from_status: str | None = None
    to_status: str | None = None
    # `assigned` only: who it was assigned to (what that is NOW: read live, never by name), by whom
    assignee_id: str | None = None
    assignee_old: str | None = None
    assignee_kind: str | None = None
    assignee_role: str | None = None
    actor_id: str | None = None
    actor_kind: str | None = None
    # `quiet` only: the status the ticket sits in and the minutes the rule waits
    quiet_in: str | None = None
    quiet_minutes: int | None = None


@dataclass(frozen=True)
class TicketView:
    key: str
    title: str
    status: str
    kind: str
    priority: str
    labels: frozenset[str]
    made_by_id: str
    made_by_kind: str
    waiting_on: str | None = None  # CL-312 7b: who the ticket waits on now (a person or an agent)
    waiting_on_person: bool = False
    open: bool = True  # not Done, not archived, not held: the only tickets that can ask
    template: str | None = None  # CL-373: the template the ticket was made from (the filter)
    checklists: frozenset[str] = frozenset()  # CL-373 b: the automations whose list the ticket has


@dataclass(frozen=True)
class AgentFacts:
    enabled: bool
    role: str
    external: bool
    in_project: bool


@dataclass(frozen=True)
class ProjectView:
    lead_id: str | None
    labels: frozenset[str]  # the labels a ticket of this project may carry
    agents: dict[str, AgentFacts]
    skills: frozenset[str]
    people: frozenset[str] = frozenset()  # CL-312 7b: the enabled persons an `ask_person` names


@dataclass(frozen=True)
class PlannedAction:
    action: dict[str, Any]
    verdict: str  # would | skipped
    reason: str | None
    text: str

    def out(self) -> dict[str, Any]:
        keep = {k: v for k, v in self.action.items() if k in ("type", "label", "agent", "skill")}
        return {**keep, "verdict": self.verdict, "reason": self.reason, "text": self.text}


@dataclass(frozen=True)
class PlannedRule:
    rule: RuleView
    result: str  # would_act | not_touched | stopped
    reason: str | None
    actions: tuple[PlannedAction, ...]

    @property
    def acts(self) -> bool:
        return any(a.verdict == "would" for a in self.actions)

    @property
    def sends(self) -> bool:
        return any(a.verdict == "would" and a.action["type"] == "send_to" for a in self.actions)


def _when_matches(rule: RuleView, event: EventView) -> bool:
    when = rule.when
    if when["type"] != event.type:
        return False
    if event.type == "quiet":
        return when.get("in") == event.quiet_in and when.get("minutes") == event.quiet_minutes
    if event.type == "moved":
        if when.get("to") != event.to_status:
            return False
        if when.get("from") is not None and when["from"] != event.from_status:
            return False
    return True


FILTER_UNREADABLE = "a filter of this automation cannot be read"
ACTIONS_UNREADABLE = "the actions of this automation cannot be read"


_WORD_FILTERS = ("kind", "priority", "label", "template")


def unreadable_filters(filters: dict[str, Any]) -> list[str]:
    """The names of the STORED filters that are damaged, or that this version does not know. With
    one of them nobody can say what the rule was meant for, so it may not act. A kind or a priority
    that is gone just never matches."""
    found = []
    for name, value in filters.items():
        if name == "to":
            fits = isinstance(_check_to(value), dict)
        elif name in ("by", "madeBy"):
            fits = (
                isinstance(value, dict)
                and len(value) == 1
                and (
                    value.get("kind") in ("user", "agent")
                    if "kind" in value
                    else bool(value.get("id")) and isinstance(value["id"], str)
                )
            )
        else:
            fits = name in _WORD_FILTERS and bool(value) and isinstance(value, str)
        if not fits:
            found.append(name)
    return found


def _filter_reason(rule: RuleView, ticket: TicketView, event: EventView) -> str | None:
    """None when every filter matches, else ONE sentence about the first that does not."""
    if unreadable_filters(rule.filters):
        return FILTER_UNREADABLE
    f = rule.filters
    words = {"user": "a person", "agent": "an agent"}
    to = f.get("to")
    if to is not None:
        if "kind" in to and to["kind"] != event.assignee_kind:
            got = words.get(event.assignee_kind or "", "someone")
            return (
                f"it was assigned to {event.assignee_id} ({got}),"
                f" the automation wants {words[to['kind']]}"
            )
        if "role" in to and to["role"] != event.assignee_role:
            if event.assignee_role is None:
                return f"{event.assignee_id} is not a {to['role']}"
            return (
                f"{event.assignee_id} is a {event.assignee_role},"
                f" the automation wants a {to['role']}"
            )
    by = f.get("by")
    if by is not None:
        if "kind" in by and by["kind"] != event.actor_kind:
            got = words.get(event.actor_kind or "", "someone")
            return f"it was assigned by {got}, not by {words[by['kind']]}"
        if "id" in by and by["id"] != event.actor_id:
            return f"it was not assigned by {by['id']}"
    if "kind" in f and f["kind"] != ticket.kind:
        return f"the ticket is a {ticket.kind}, the automation wants a {f['kind']}"
    if "priority" in f and f["priority"] != ticket.priority:
        return f"the priority is {ticket.priority}, the automation wants {f['priority']}"
    if "label" in f and f["label"] not in ticket.labels:
        return f"the ticket does not have the label {f['label']}"
    if "template" in f and f["template"] != ticket.template:
        return (
            f"the ticket was made from the template {ticket.template}, not {f['template']}"
            if ticket.template
            else f"the ticket was not made from the template {f['template']}"
        )
    made = f.get("madeBy")
    if made is not None:
        if "kind" in made and made["kind"] != ticket.made_by_kind:
            words = {"user": "a person", "agent": "an agent"}
            return (
                f"the ticket was made by {words.get(ticket.made_by_kind, 'someone')},"
                f" not by {words[made['kind']]}"
            )
        if "id" in made and made["id"] != ticket.made_by_id:
            return f"the ticket was not made by {made['id']}"
    return None


def _agent_reason(project: ProjectView, agent: str) -> tuple[str | None, str | None]:
    """(the agent id this names now, the reason it cannot be used or None). `@lead` is the project's
    lead now."""
    who = project.lead_id if agent == LEAD else agent
    if who is None:
        return None, "the project has no lead"
    facts = project.agents.get(who)
    if facts is None:
        return who, f"there is no agent {who}"
    if not facts.enabled:
        return who, f"{who} is switched off"
    if facts.role != "lead":
        return who, f"{who} is not a lead"
    if facts.external:
        return who, f"{who} is an external bot"
    if not facts.in_project:
        return who, f"{who} is not in this project"
    return who, None


SAME_PERSON = "the ticket already waits on the same person"


def _person_reason(
    rule: RuleView, action: dict[str, Any], ticket: TicketView, project: ProjectView
) -> tuple[str | None, str | None]:
    """(who, why not) for an `ask_person`, as the run will judge it: an existing wait is never
    overwritten (the same person is fine: nothing to do), and a ticket that is not open asks
    nobody."""
    person = ticket.made_by_id if action["person"] == CREATOR else action["person"]
    if action["person"] == CREATOR and ticket.made_by_kind != "user":
        return None, "the ticket was not made by a person"
    if not ticket.open:
        return person, "a Done, archived or held ticket waits on nobody"
    if person not in project.people and action["person"] != CREATOR:
        return person, f"{person} is not an enabled person any more"
    if ticket.waiting_on == person:
        return person, SAME_PERSON
    if ticket.waiting_on_person:
        return person, f"the ticket already waits on {ticket.waiting_on}: not overwritten"
    return person, None


def _plan_actions(
    rule: RuleView, ticket: TicketView, project: ProjectView, sender: str | None, added: set[str]
) -> tuple[list[PlannedAction], str | None]:
    """The actions of ONE matching automation, judged as the run will judge them. `sender` = who
    already sends for this event (one `send_to` per event and ticket); `added` = labels an earlier
    automation adds. Returns the actions and the sender after them."""
    out: list[PlannedAction] = []
    for action in rule.actions:
        kind = action["type"]
        if kind == "add_label":
            label = action["label"]
            if label not in project.labels:
                why: str | None = f"the label {label} does not exist in this project"
            elif label in ticket.labels:
                why = "the ticket already has the label"
            elif label in added:
                why = "an earlier automation adds the same label"
            else:
                why = None
                added.add(label)
            out.append(
                PlannedAction(
                    action,
                    "skipped" if why else "would",
                    why,
                    f"{'would add' if not why else 'would not add'} the label {label}",
                )
            )
        elif kind == "ask":
            who, why = _agent_reason(project, action["agent"])
            skill = action.get("skill")
            if why is None and skill is not None and skill not in project.skills:
                why = f"the skill {skill} is not there any more"
            note = f" (skill {skill})" if skill else ""
            out.append(
                PlannedAction(
                    action,
                    "skipped" if why else "would",
                    why,
                    f"would ask {who}{note}: {action['instruction']}"
                    if not why
                    else f"would not ask {who or action['agent']}",
                )
            )
        elif kind == "add_checklist":
            lines = len(action["items"])
            why = CHECKLIST_THERE if rule.id in ticket.checklists else None
            out.append(
                PlannedAction(
                    action,
                    "skipped" if why else "would",
                    why,
                    f"would put the list '{action.get('title') or CHECKLIST_DEFAULT_TITLE}'"
                    f" ({lines} lines) on the ticket"
                    if not why
                    else "would not put the list on the ticket again",
                )
            )
        elif kind == "write_report":
            out.append(
                PlannedAction(action, "would", None, f"would write the report '{action['title']}'")
            )
        elif kind == "ask_person":
            who, why = _person_reason(rule, action, ticket, project)
            out.append(
                PlannedAction(
                    action,
                    "skipped" if why else "would",
                    why,
                    f"would ask {who}: {action['question']}"
                    if not why
                    else f"would not ask {who or action['person']}",
                )
            )
        else:  # send_to
            who, why = _agent_reason(project, action["agent"])
            if why is None and sender is not None:
                why = f"already sent by {sender}"
            if why is None:
                sender = rule.name
            out.append(
                PlannedAction(
                    action,
                    "skipped" if why else "would",
                    why,
                    f"would send to {who}"
                    if not why
                    else f"would not send to {who or action['agent']}",
                )
            )
    return out, sender


def plan(
    rules: list[RuleView], event: EventView, ticket: TicketView, project: ProjectView
) -> list[PlannedRule]:
    """What `rules` would do for `event` on `ticket`: one entry per rule whose WHEN matches it,
    in run order `(moment order, position, id)`. A rule whose filters do not match is `not_touched`
    (with the sentence why); after a matching rule with `stop_after` the later ones are `stopped`;
    one `send_to` per event: the first sends, a later one is `skipped: already sent by <name>`.
    PURE."""
    ordered = sorted(rules, key=lambda r: (MOMENTS.index(r.moment), r.position, r.id))
    planned: list[PlannedRule] = []
    sender: str | None = None
    added: set[str] = set()
    stopped_by: str | None = None
    for rule in ordered:
        if not _when_matches(rule, event):
            continue
        if stopped_by is not None:
            planned.append(PlannedRule(rule, "stopped", f"stopped by {stopped_by}", ()))
            continue
        why = _filter_reason(rule, ticket, event)
        if why is not None:
            planned.append(PlannedRule(rule, "not_touched", why, ()))
            continue
        actions, sender = _plan_actions(rule, ticket, project, sender, added)
        planned.append(PlannedRule(rule, "would_act", None, tuple(actions)))
        if rule.stop_after:
            stopped_by = rule.name
    return planned


def _rule_view(row: sqlite3.Row) -> RuleView:
    body = _body_of(row)
    return RuleView(
        id=str(row["id"]),
        name=str(row["name"]),
        position=int(row["position"]),
        when=body["when"],
        filters=body["filters"],
        actions=tuple(body["actions"]),
        stop_after=bool(row["stop_after"]),
    )


def assigned_new(payload: dict[str, Any]) -> str | None:
    """Who a `ticket.updated` payload says the ticket was assigned TO, or None: it is not an
    assignment (`assignee` not in `changed`, no `assignee.new`), or an automation made it (the loop
    guard). The ONE reading of the payload, for the run, the hook and the preview."""
    changed = payload.get("changed")
    found = payload.get("assignee")
    if (
        not isinstance(changed, list)
        or "assignee" not in changed
        or not isinstance(found, dict)
        or payload.get("automation")
    ):
        return None
    new = found.get("new")
    return new if isinstance(new, str) and new else None


def assignment_facts(reader: Reader, assignee: str, actor: str | None) -> dict[str, str | None]:
    """What an assignment is, read LIVE: the assignee's kind and agent role (never from a name), the
    actor's kind."""
    who = reader.query_one("SELECT kind FROM principals WHERE id = ?", (assignee,))
    role = reader.query_one("SELECT role FROM agents WHERE principal_id = ?", (assignee,))
    by = reader.query_one("SELECT kind FROM principals WHERE id = ?", (actor,)) if actor else None
    return {
        "assignee_kind": None if who is None else str(who["kind"]),
        "assignee_role": None if role is None else str(role["role"]),
        "actor_kind": None if by is None else str(by["kind"]),
    }


def _events_of(
    reader: Reader, project_id: str, rule: RuleView
) -> tuple[list[sqlite3.Row], int, bool]:
    """(the matching events, how many events were examined, whether the scan was cut). Only the
    PROJECT's own events are looked at, newest first, and at most `SCAN_CAP` of them whatever
    matches; of those the latest `PREVIEW_LIMIT` of the automation's WHEN type are kept."""
    wanted = EVENT_TYPE[rule.when["type"]]
    rows = reader.query(
        RECENT_EVENTS_SQL,
        (
            project_id,
            SCAN_CAP + 1,
        ),  # one more than the cap: the extra row only says "older events exist"
    )
    cut = len(rows) > SCAN_CAP
    rows = rows[:SCAN_CAP]
    found: list[sqlite3.Row] = []
    for row in rows:
        if row["type"] != wanted:
            continue
        if rule.when["type"] == "moved":
            payload = json.loads(row["payload"])
            if payload.get("to") != rule.when["to"] or payload.get("from") == payload.get("to"):
                continue  # a reorder inside a column is not a move (the run ignores it too)
            if rule.when.get("from") is not None and payload.get("from") != rule.when["from"]:
                continue
        if rule.when["type"] == "quiet":
            payload = json.loads(row["payload"])
            if payload.get("status") != rule.when["in"] or payload.get("minutes") != rule.when.get(
                "minutes"
            ):
                continue
        if rule.when["type"] == "assigned" and assigned_new(json.loads(row["payload"])) is None:
            continue  # no `assignee.new`, or an automation made it: not an event
        found.append(row)
        if len(found) >= PREVIEW_LIMIT:
            break
    return found, len(rows), cut


def _ticket_view(reader: Reader, ticket_id: str) -> TicketView:
    from crewhub_loops.domain import ticket_kind  # noqa: PLC0415 - small helper of the ticket kind

    row = reader.query_one("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
    assert row is not None
    labels = reader.query(
        "SELECT l.name FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
        " WHERE tl.ticket_id = ?",
        (ticket_id,),
    )
    maker = reader.query_one("SELECT kind FROM principals WHERE id = ?", (row["created_by"],))
    used = reader.query_one(
        "SELECT template_name FROM ticket_template_use WHERE ticket_id = ?", (ticket_id,)
    )
    lists = reader.query(
        "SELECT automation_id FROM ticket_checklists WHERE ticket_id = ?", (ticket_id,)
    )
    return TicketView(
        key=str(row["key"]),
        title=str(row["title"]),
        status=str(row["status"]),
        kind=ticket_kind.shown(row),
        priority=str(row["priority"]),
        labels=frozenset(str(r["name"]) for r in labels),
        made_by_id=str(row["created_by"]),
        made_by_kind=str(maker["kind"]) if maker else "user",
        waiting_on=str(row["waiting_on_id"]) if row["waiting_on_id"] else None,
        waiting_on_person=waits.is_person(reader, row["waiting_on_id"]),
        open=row["status"] != "done" and row["archived_at"] is None and row["held_at"] is None,
        template=str(used["template_name"]) if used else None,
        checklists=frozenset(str(r["automation_id"]) for r in lists),
    )


def _project_view(
    reader: Reader, project: sqlite3.Row, rules: list[RuleView], skills_dir: Path
) -> ProjectView:
    project_id = str(project["id"])
    named: set[str] = set()
    skills: set[str] = set()
    people: set[str] = set()
    wanted: set[str] = set()  # labels: a project may have very many, and few rules add one
    for rule in rules:
        for action in rule.actions:
            if isinstance(label := action.get("label"), str):
                wanted.add(label)
            if "agent" in action and action["agent"] != LEAD:
                named.add(action["agent"])
            if action.get("skill"):
                skills.add(action["skill"])
            if action.get("person") and action["person"] != CREATOR:
                people.add(action["person"])
    if project["lead_id"]:
        named.add(str(project["lead_id"]))
    agents: dict[str, AgentFacts] = {}
    for agent in named:
        row = reader.query_one("SELECT * FROM agents WHERE principal_id = ?", (agent,))
        if row is None:
            continue
        member = reader.query_one(
            "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
            (agent, project_id),
        ) or reader.query_one(
            "SELECT 1 FROM projects WHERE id = ? AND lead_id = ?", (project_id, agent)
        )
        agents[agent] = AgentFacts(
            enabled=not row["disabled"],
            role=str(row["role"]),
            external=bool(row["external"]),
            in_project=member is not None,
        )
    labels = (
        reader.query(
            "SELECT name FROM labels WHERE name IN (SELECT value FROM json_each(?))"
            " AND (project_id = ? OR project_id IS NULL)",
            (json.dumps(sorted(wanted)), project_id),
        )
        if wanted
        else []
    )
    return ProjectView(
        lead_id=str(project["lead_id"]) if project["lead_id"] else None,
        labels=frozenset(str(r["name"]) for r in labels),
        agents=agents,
        skills=frozenset(s for s in skills if (skills_dir / s / "skill.json").is_file()),
        people=frozenset(p for p in people if waits.enabled_person(reader, p)),
    )


def preview(
    reader: Reader,
    project: sqlite3.Row,
    subject: dict[str, Any],
    skills_dir: Path,
    *,
    subject_id: str | None,
) -> dict[str, Any]:
    """The PreviewOut of a VALID automation body: what it would have done on the project's latest
    events of its WHEN type, next to the project's other `on` automations. READ-ONLY: only
    SELECTs; nothing is written and nothing runs."""
    project_id = str(project["id"])
    others = [
        _rule_view(r)
        for r in reader.query(
            "SELECT * FROM automations WHERE project_id = ? AND deleted_at IS NULL AND state = 'on'"
            " AND id <> ?",
            (project_id, subject_id or ""),
        )
    ]
    stored = (
        reader.query_one("SELECT position FROM automations WHERE id = ?", (subject_id,))
        if subject_id
        else None
    )
    moment = moment_of(subject["when"])
    position = subject.get("position")
    if position is None:
        position = (
            int(stored["position"])
            if stored is not None
            else _next_position(reader, project_id, moment)
        )
    me = RuleView(
        id=subject_id or "preview",
        name=str(subject["name"]),
        position=int(position),
        when=subject["when"],
        filters=subject["filters"],
        actions=tuple(subject["actions"]),
        stop_after=bool(subject["stopAfter"]),
    )
    view_of_project = _project_view(reader, project, [me, *others], skills_dir)
    entries: list[dict[str, Any]] = []
    counts = {"wouldAct": 0, "notTouched": 0, "stopped": 0}
    rows, scanned, cut = _events_of(reader, project_id, me)
    for row in rows:
        payload = json.loads(row["payload"])
        new = assigned_new(payload) if me.when["type"] == "assigned" else None
        facts = assignment_facts(reader, new, str(row["actor_id"])) if new else {}
        event = EventView(
            type=me.when["type"],
            seq=int(row["seq"]),
            ts=str(row["ts"]),
            from_status=payload.get("from") if me.when["type"] == "moved" else None,
            to_status=payload.get("to") if me.when["type"] == "moved" else None,
            assignee_id=new,
            assignee_old=(payload.get("assignee") or {}).get("old") if new else None,
            actor_id=str(row["actor_id"]) if new else None,
            quiet_in=payload.get("status") if me.when["type"] == "quiet" else None,
            quiet_minutes=payload.get("minutes") if me.when["type"] == "quiet" else None,
            **facts,
        )
        ticket = _ticket_view(reader, str(row["ticket_id"]))
        planned = plan([me, *others], event, ticket, view_of_project)
        mine = next(p for p in planned if p.rule.id == me.id)
        counts[
            {"would_act": "wouldAct", "not_touched": "notTouched", "stopped": "stopped"}[
                mine.result
            ]
        ] += 1
        entries.append(
            {
                "ticket": {
                    "key": ticket.key,
                    "title": ticket.title,
                    "status": ticket.status,
                    "kind": ticket.kind,
                    "priority": ticket.priority,
                },
                "event": {
                    "type": event.type,
                    "seq": event.seq,
                    "ts": event.ts,
                    "from": event.from_status,
                    "to": event.to_status,
                    "assignee": None
                    if event.assignee_id is None
                    else {"old": event.assignee_old, "new": event.assignee_id},
                },
                "result": mine.result,
                "reason": mine.reason,
                "actions": [a.out() for a in mine.actions],
                "others": [
                    {"id": p.rule.id, "name": p.rule.name, "acts": p.acts, "sends": p.sends}
                    for p in planned
                    if p.rule.id != me.id
                ],
            }
        )
    return {
        "ok": True,
        "errors": [],
        "automation": subject,
        "projectEnabled": bool(settings(reader, project_id)["enabled"]),
        "window": {
            "events": len(entries),
            "limit": PREVIEW_LIMIT,
            "scanned": scanned,
            "scanCap": SCAN_CAP,
            "cut": cut,
        },
        "entries": entries,
        "counts": counts,
    }


def preview_saved(
    reader: Reader, project: sqlite3.Row, automation_id: str, skills_dir: Path
) -> dict[str, Any]:
    """The preview of a SAVED, live automation of this project (404 otherwise)."""
    row = reader.query_one(
        "SELECT * FROM automations WHERE id = ? AND project_id = ? AND deleted_at IS NULL"
        " AND state IN ('draft', 'on', 'off')",
        (automation_id, project["id"]),
    )
    if row is None:
        raise ApiError("not_found", "Automation not found")
    return preview(reader, project, _body_of(row), skills_dir, subject_id=automation_id)


def preview_draft(
    reader: Reader, project: sqlite3.Row, raw: Any, skills_dir: Path, editing: str | None
) -> dict[str, Any]:
    """The preview of an UNSAVED draft: validated first (an invalid draft answers `ok: false` with
    its errors and no entries)."""
    checked = validate(reader, project, raw, skills_dir, editing=editing)
    if checked.problems:
        return {
            "ok": False,
            "errors": [p.out() for p in checked.problems],
            "automation": None,
            "projectEnabled": bool(settings(reader, str(project["id"]))["enabled"]),
            "window": {
                "events": 0,
                "limit": PREVIEW_LIMIT,
                "scanned": 0,
                "scanCap": SCAN_CAP,
                "cut": False,
            },
            "entries": [],
            "counts": {"wouldAct": 0, "notTouched": 0, "stopped": 0},
        }
    return preview(reader, project, checked.body, skills_dir, subject_id=editing)


# -- S5: a lead PROPOSES (contract section 15) -----------------------------------------------------

PROPOSAL_REASON_MAX = 160
PROPOSALS_OPEN_PER_LEAD = 5
PROPOSALS_PER_DAY = 10


def list_proposals(reader: Reader, project: sqlite3.Row) -> list[dict[str, Any]]:
    """The OPEN proposals of a project, oldest first (declined ones are never listed)."""
    rows = reader.query(
        "SELECT * FROM automations WHERE project_id = ? AND state = 'proposed'"
        " AND deleted_at IS NULL ORDER BY created_at, id",
        (project["id"],),
    )
    return _with_removed(reader, [view(r, str(project["slug"])) for r in rows])


def _may_propose(tx: Tx, principal: Principal, project: sqlite3.Row) -> bool:
    """An enabled lead AGENT (its own key) that is the project's lead or a lead of THIS project. The
    operator flag passes nowhere here; a person, another project's lead, a non-lead and an external
    bot do not."""
    if principal.kind != "agent" or principal.via != "key" or principal.key_scope != "agent":
        return False
    row = tx.query_one("SELECT * FROM agents WHERE principal_id = ?", (principal.id,))
    if row is None or row["disabled"] or row["external"] or row["role"] != "lead":
        return False
    if str(project["lead_id"]) == principal.id:
        return True
    return (
        tx.query_one(
            "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
            (principal.id, project["id"]),
        )
        is not None
    )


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
) -> dict[str, Any]:
    """Store a proposal: state `proposed`, never active. Order: standing (403), archived (409), the
    caps (429), then the ONE validator (400 with paths)."""
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        if not _may_propose(tx, principal, project):
            raise ApiError("forbidden", "Only a lead of this project proposes automations")
        require_active_project(tx, str(project["id"]))
        project_id = str(project["id"])
        opened = tx.query_one(
            "SELECT COUNT(*) AS n FROM automations WHERE project_id = ? AND proposed_by = ?"
            " AND state = 'proposed' AND deleted_at IS NULL",
            (project_id, principal.id),
        )
        if opened is not None and opened["n"] >= PROPOSALS_OPEN_PER_LEAD:
            raise ApiError(
                "too_many_requests",
                f"At most {PROPOSALS_OPEN_PER_LEAD} proposals of one lead are open at a time",
                {"cap": "open", "limit": PROPOSALS_OPEN_PER_LEAD},
            )
        since = to_iso(utcnow() - timedelta(hours=24))
        today = tx.query_one(
            "SELECT COUNT(*) AS n FROM automations WHERE proposed_by = ? AND created_at >= ?",
            (principal.id, since),
        )
        if today is not None and today["n"] >= PROPOSALS_PER_DAY:
            raise ApiError(
                "too_many_requests",
                f"At most {PROPOSALS_PER_DAY} proposals per lead in 24 hours",
                {"cap": "day", "limit": PROPOSALS_PER_DAY},
            )
        problems: list[Problem] = []
        body: dict[str, Any] = {}
        if not isinstance(raw, dict):
            problems.append(Problem("automation", "body_invalid", "automation is an object"))
        else:
            checked = validate(
                tx,
                project,
                {k: v for k, v in raw.items() if k not in ("state", "position")},
                skills_dir,
            )
            body = checked.body
            for p in checked.problems:
                path = "automation" if p.path == "" else f"automation.{p.path}"
                problems.append(Problem(path, p.code, p.message))
        if (
            not isinstance(reason, str)
            or not _is_plain(
                reason
            )  # the RAW text: a line break or a tab is refused, never stripped away
            or not 1 <= len(reason.strip()) <= PROPOSAL_REASON_MAX
        ):
            problems.append(
                Problem(
                    "reason",
                    "reason_invalid",
                    f"Say why in 1 to {PROPOSAL_REASON_MAX} plain characters",
                )
            )
        target = None
        if change_of is not None:
            target = (
                tx.query_one(
                    "SELECT id FROM automations WHERE id = ? AND project_id = ?"
                    " AND deleted_at IS NULL AND state IN ('draft', 'on', 'off')",
                    (change_of, project_id),
                )
                if isinstance(change_of, str)
                else None
            )
            if target is None:
                problems.append(
                    Problem(
                        "changeOf",
                        "change_of_unknown",
                        "changeOf is the id of an automation of this project",
                    )
                )
        if problems:
            raise refusal(problems)
        role_asks.ask(tx, principal.id, "automation.propose", project_id)
        automation_id = new_id(PREFIXES["automation"])
        now = now_iso()
        tx.execute(
            "INSERT INTO automations (id, project_id, name, position, state, when_type, when_from,"
            " when_to, filters_json, actions_json, stop_after, version, proposed_by,"
            " proposal_reason, change_of, created_by, created_at, updated_by, updated_at)"
            " VALUES (?, ?, ?, 0, 'proposed', ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
            (
                automation_id,
                project_id,
                body["name"],
                *_columns(body)[2:],
                principal.id,
                str(reason).strip(),
                change_of,
                principal.id,
                now,
                principal.id,
                now,
            ),
        )
        row = tx.query_one("SELECT * FROM automations WHERE id = ?", (automation_id,))
        assert row is not None
        _revision(tx, automation_id, 1, principal.id, None, view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.propose",
            target_id=automation_id,
            evidence={
                "automationId": automation_id,
                "name": body["name"],
                "moment": moment_of(body["when"]),
                "reason": str(reason).strip(),
            },
            outcome="proposed",
        )
        return view(row, slug)


def _proposal(tx: Tx, project_id: str, proposal_id: str, version: int) -> sqlite3.Row:
    row = tx.query_one(
        "SELECT * FROM automations WHERE id = ? AND project_id = ? AND deleted_at IS NULL"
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


def open_proposal(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    proposal_id: str,
    version: int,
) -> dict[str, Any]:
    """A person turns a proposal into a DRAFT for the builder. Never `on`."""
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _proposal(tx, str(project["id"]), proposal_id, version)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        before = view(old, slug)
        position = _next_position(tx, str(project["id"]), moment_of(_body_of(old)["when"]))
        tx.execute(
            "UPDATE automations SET state = 'draft', position = ?, version = version + 1,"
            " updated_by = ?, updated_at = ? WHERE id = ?",
            (position, principal.id, now_iso(), proposal_id),
        )
        row = tx.query_one("SELECT * FROM automations WHERE id = ?", (proposal_id,))
        assert row is not None
        _revision(tx, proposal_id, row["version"], principal.id, before, view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.open",
            target_id=proposal_id,
            evidence={
                "automationId": proposal_id,
                "name": old["name"],
                "proposedBy": old["proposed_by"],
            },
            outcome="opened",
        )
        return view(row, slug)


def decline_proposal(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    proposal_id: str,
    version: int,
) -> dict[str, Any]:
    """A person declines a proposal: state `declined`, kept as history, never listed."""
    _require_admin(principal)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        old = _proposal(tx, str(project["id"]), proposal_id, version)
        role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        before = view(old, slug)
        tx.execute(
            "UPDATE automations SET state = 'declined', version = version + 1, updated_by = ?,"
            " updated_at = ? WHERE id = ?",
            (principal.id, now_iso(), proposal_id),
        )
        row = tx.query_one("SELECT * FROM automations WHERE id = ?", (proposal_id,))
        assert row is not None
        _revision(tx, proposal_id, row["version"], principal.id, before, view(row, slug))
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.decline",
            target_id=proposal_id,
            evidence={
                "automationId": proposal_id,
                "name": old["name"],
                "proposedBy": old["proposed_by"],
            },
            outcome="declined",
        )
        return view(row, slug)
