"""Subtasks (CL-111 S1, design tasks/CL-111-design.md, option B): a ticket with a parent.

The key of a subtask is its parent's key and a counter (`CL-111.2`); its internal `number` is
`-(parent number * 1000 + counter)`, never a project number. The rules here are the friendly ones
(a 400 or 409 that says what is wrong); the triggers of migration 042 are the backstop for every
other writer. S2 adds who may create and assign, S3 the deliveries and the watchdog, S4 the web.
"""

import json
import sqlite3
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader, load_party
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

MAX_SUBTASKS = 999  # per parent, for ever (the counter is three digits)
# S2 limits (design 2), constants first, features later: a runaway agent cannot flood a board.
MAX_OPEN_SUBTASKS = 20  # per parent, for everyone
AGENT_SUBTASKS_PER_HOUR = 50  # created under one parent by agents (not by people)


def is_subtask(ticket: sqlite3.Row) -> bool:
    return "parent_id" in ticket.keys() and ticket["parent_id"] is not None  # noqa: SIM118


def check_parent(
    reader: Reader,
    parent: sqlite3.Row,
    project_id: str,
    *,
    milestone_id: str | None,
    held: bool | None,
) -> None:
    """The rules for a ticket created under `parent`: one level, the parent's project, an open
    parent, not a release carrier, no milestone."""
    if is_subtask(parent):
        raise ApiError("validation_error", "A subtask cannot have subtasks", {"field": "parent"})
    if str(parent["project_id"]) != project_id:
        raise ApiError(
            "validation_error", "A subtask is in its parent's project", {"field": "parent"}
        )
    if parent["archived_at"] is not None or parent["status"] == "done":
        raise ApiError("parent_closed", "A Done or archived ticket takes no new subtask")
    if reader.query_one("SELECT 1 FROM releases WHERE ticket_id = ?", (parent["id"],)):
        raise ApiError("carrier_ticket", "A release's carrier ticket has no subtasks")
    if milestone_id is not None or held:
        raise ApiError(
            "validation_error",
            "A subtask has no milestone of its own: it follows its parent",
            {"field": "milestoneId"},
        )


def require_open_room(reader: Reader, parent: sqlite3.Row) -> None:
    """409 `too_many_open_subtasks` when `parent` already has MAX_OPEN_SUBTASKS open subtasks. Run
    at creation and when a closed subtask is reopened: the limit counts open work, not creations
    (the hourly agent rate is charged at creation only)."""
    if len(open_subtasks(reader, str(parent["id"]))) >= MAX_OPEN_SUBTASKS:
        raise ApiError(
            "too_many_open_subtasks",
            f"{parent['key']} has {MAX_OPEN_SUBTASKS} open subtasks: close some first",
            {"limit": MAX_OPEN_SUBTASKS},
        )


def require_room_to_reopen(reader: Reader, ticket: sqlite3.Row) -> None:
    """A closed subtask that leaves Done is open again: the parent's open limit holds for it too."""
    if not is_subtask(ticket):
        return
    parent = reader.query_one("SELECT id, key FROM tickets WHERE id = ?", (ticket["parent_id"],))
    if parent is not None:
        require_open_room(reader, parent)


def require_within_limits(reader: Reader, parent: sqlite3.Row, actor_id: str, status: str) -> None:
    """409 `too_many_open_subtasks` (more than MAX_OPEN_SUBTASKS open under one parent) and
    409 `subtask_rate_limited` (an agent made AGENT_SUBTASKS_PER_HOUR under it in the last hour).
    A subtask created straight into Done is not open."""
    if status != "done":
        require_open_room(reader, parent)
    party = load_party(reader, actor_id)
    if party is None or party.kind != "agent":
        return
    recent = reader.query_one(
        "SELECT count(*) AS n FROM tickets t JOIN principals p ON p.id = t.created_by"
        " WHERE t.parent_id = ? AND p.kind = 'agent' AND t.created_at > ?",
        (parent["id"], to_iso(utcnow() - timedelta(hours=1))),
    )
    if recent is not None and int(recent["n"]) >= AGENT_SUBTASKS_PER_HOUR:
        raise ApiError(
            "subtask_rate_limited",
            f"Agents made {AGENT_SUBTASKS_PER_HOUR} subtasks of {parent['key']} in the last hour",
            {"limit": AGENT_SUBTASKS_PER_HOUR},
        )


_CHANGE_ATTR = {"assigned": "assignee", "moved": "status"}


def note_change(
    tx: Tx,
    actor_id: str,
    parent_id: str,
    subtask_key: str,
    change: str,
    old: Any = None,
    new: Any = None,
    attribution: dict[str, Any] | None = None,
) -> None:
    """Tell the parent that one of its subtasks changed (`created`, `assigned`, `moved`), in the
    caller's transaction: one `ticket_history` row (field `subtask`, CL-123) and one
    `ticket.updated` event (`changed: [subtasks]`, the subtask's key and the parent's counts).
    The row says what changed: `created` has no `old` and `new` = key + title (pass the title as
    `new`); `assigned` / `moved` carry the old and new assignee id / status. No delivery: whom a
    subtask change wakes is S3. The parent's version is untouched (a person's edit never
    conflicts with a subtask moving)."""
    if change == "created":
        row_old, row_new = None, {"key": subtask_key, "title": new}
    else:
        attr = _CHANGE_ATTR[change]
        row_old, row_new = {"key": subtask_key, attr: old}, {"key": subtask_key, attr: new}
    tx.add_history(parent_id, actor_id, "subtask", row_old, row_new)
    found = counts(tx, [parent_id]).get(parent_id, {"total": 0, "done": 0})
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=parent_id,
        payload={
            "changed": ["subtasks"],
            "subtask": subtask_key,
            "change": change,
            **found,
            **(
                attribution or {}
            ),  # a write made for a person says so (CL-152: a delegated removal)
        },
    )


REVIEW_NOTICE_WINDOW_S = 300
SUBTASKS_REVIEW = "subtasks_review"


def note_subtasks_in_review(tx: Tx, actor_id: str, parent_id: str) -> None:
    """A subtask moved to Review: tell the parent's assignee lead (a notification, not a delivery:
    it wakes no lane). One per parent per five minutes since the last one, however many subtasks
    arrive, and none to the lead that moved it itself, to anybody who is not an enabled lead, or
    for a smoke, archived or held parent. The line is built when it is drained, from the subtasks
    in Review then."""
    from crewhub_loops.domain import deliveries  # deliveries imports this module
    from crewhub_loops.domain.routing import SMOKE_LABEL

    parent = tx.query_one(
        "SELECT id, assignee_id, archived_at, held_at FROM tickets WHERE id = ?", (parent_id,)
    )
    if (
        parent is None
        or parent["archived_at"] is not None
        or parent["held_at"] is not None  # a held family is held: nobody is told of it
        or parent["assignee_id"] is None
    ):
        return
    lead = str(parent["assignee_id"])
    party = load_party(tx, lead)
    if lead == actor_id or party is None or not party.receives_deliveries:
        return
    if tx.query_one(
        "SELECT 1 FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
        " WHERE tl.ticket_id = ? AND l.name = ?",
        (parent_id, SMOKE_LABEL),
    ):
        return
    last = tx.query_one(
        "SELECT MAX(created_at) AS at FROM notifications WHERE code = ? AND ticket_id = ?",
        (SUBTASKS_REVIEW, parent_id),
    )
    now = utcnow()
    if (
        last is not None
        and last["at"] is not None
        and now - parse_iso(str(last["at"])) < timedelta(seconds=REVIEW_NOTICE_WINDOW_S)
    ):
        return  # the interval runs from the last notice, so two never land seconds apart
    deliveries.notify(
        tx,
        recipient_id=lead,
        code=SUBTASKS_REVIEW,
        dedupe_key=f"{SUBTASKS_REVIEW}:{parent_id}:{to_iso(now)}",
        ticket_id=parent_id,
    )


def review_keys(reader: Reader, parent_id: str) -> list[str]:
    """The keys of the parent's subtasks that sit in Review now, by number."""
    return [
        str(r["key"])
        for r in reader.query(
            "SELECT key FROM tickets WHERE parent_id = ? AND status = 'review'"
            " AND archived_at IS NULL ORDER BY sub_number",
            (parent_id,),
        )
    ]


def _forbidden() -> ApiError:
    return ApiError(
        "forbidden",
        "Only a person, the ticket's assignee, the project lead or an operator may add subtasks",
    )


def require_may_manage(reader: Reader, actor_id: str, parent: sqlite3.Row) -> None:
    """Who may create a subtask under `parent`, or assign one (design 2, from S1 on): the parent's
    assignee, the project's lead agent, an operator agent, or a person who is an admin or the
    parent's assignee or author. Anyone else is 403. `system` (the seed) may."""
    party = load_party(reader, actor_id)
    if party is None:
        raise _forbidden()
    if party.kind == "system":
        return
    if party.kind == "user":
        user = reader.query_one("SELECT disabled FROM users WHERE principal_id = ?", (actor_id,))
        if user is not None and not user["disabled"]:
            return
        raise _forbidden()
    if party.disabled:
        raise _forbidden()
    lead = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (parent["project_id"],))
    agent = reader.query_one("SELECT is_operator FROM agents WHERE principal_id = ?", (actor_id,))
    if (
        actor_id == parent["assignee_id"]
        or (lead is not None and lead["lead_id"] == actor_id)
        or (agent is not None and agent["is_operator"])
    ):
        return
    raise _forbidden()


def require_assignee_in_project(reader: Reader, assignee_id: str | None, project_id: str) -> None:
    """An agent that gets a subtask is the project's lead or one of its member agents (a person may
    always be assigned): an agent cannot be handed work in a project it does not belong to."""
    if assignee_id is None:
        return
    party = load_party(reader, assignee_id)
    if party is None or party.kind != "agent":
        return
    lead = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    member = reader.query_one(
        "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
        (assignee_id, project_id),
    )
    if member is None and (lead is None or lead["lead_id"] != assignee_id):
        raise ApiError(
            "forbidden",
            "That agent is not a member of this project",
            {"field": "assigneeId"},
        )


def next_sub_number(reader: Reader, parent_id: str) -> int:
    row = reader.query_one(
        "SELECT COALESCE(MAX(sub_number), 0) AS n FROM tickets WHERE parent_id = ?", (parent_id,)
    )
    number = (0 if row is None else int(row["n"])) + 1
    if number > MAX_SUBTASKS:
        raise ApiError("too_many_subtasks", f"A ticket has at most {MAX_SUBTASKS} subtasks")
    return number


def subtask_key(parent: sqlite3.Row, sub_number: int) -> str:
    return f"{parent['key']}.{sub_number}"


def subtask_number(parent: sqlite3.Row, sub_number: int) -> int:
    """The internal, negative number of a subtask (a project number is positive)."""
    return -(int(parent["number"]) * 1000 + sub_number)


def open_subtasks(reader: Reader, ticket_id: str) -> list[str]:
    """The keys of the subtasks that are not closed. Closed = Done: a subtask REJECTED (CL-89, won't
    do) is in Done too, and an archived one was Done before it was archived."""
    rows = reader.query(
        "SELECT key FROM tickets WHERE parent_id = ? AND status != 'done' AND archived_at IS NULL"
        " ORDER BY sub_number",
        (ticket_id,),
    )
    return [str(r["key"]) for r in rows]


def require_subtasks_closed(reader: Reader, ticket: sqlite3.Row) -> None:
    """409 `subtasks_open {keys}` when a ticket would become Done with an open subtask."""
    if is_subtask(ticket):
        return
    rows = reader.query(
        "SELECT key, title, status, assignee_id FROM tickets WHERE parent_id = ?"
        " AND status != 'done' AND archived_at IS NULL ORDER BY sub_number",
        (ticket["id"],),
    )
    if rows:
        raise ApiError(
            "subtasks_open",
            f"{ticket['key']} has {len(rows)} open subtask(s): close or reject them first",
            {
                "keys": [str(r["key"]) for r in rows],
                "subtasks": [
                    {
                        "key": str(r["key"]),
                        "title": str(r["title"]),
                        "status": str(r["status"]),
                        "assigneeId": r["assignee_id"],
                    }
                    for r in rows
                ],
            },
        )


def require_parent_open(reader: Reader, ticket: sqlite3.Row) -> None:
    """409 `parent_closed` for a subtask that would leave Done (or come back from the archive) while
    its parent is Done or archived: the parent is reopened first, so a Done parent never has an
    open subtask."""
    if not is_subtask(ticket):
        return
    parent = reader.query_one(
        "SELECT key, status, archived_at FROM tickets WHERE id = ?", (ticket["parent_id"],)
    )
    if parent is not None and (parent["status"] == "done" or parent["archived_at"] is not None):
        raise ApiError(
            "parent_closed",
            f"{parent['key']} is Done or archived: reopen it first",
            {"parentKey": parent["key"]},
        )


def counts(reader: Reader, parent_ids: list[str]) -> dict[str, dict[str, Any]]:
    """`{parent id: {total, done}}` for the parents that have subtasks (one query)."""
    if not parent_ids:
        return {}
    marks = ", ".join("?" for _ in parent_ids)
    rows = reader.query(
        "SELECT parent_id, count(*) AS total,"  # noqa: S608
        " sum(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done"
        f" FROM tickets WHERE parent_id IN ({marks}) GROUP BY parent_id",
        tuple(parent_ids),
    )
    return {str(r["parent_id"]): {"total": int(r["total"]), "done": int(r["done"])} for r in rows}


def open_children(reader: Reader, parent_ids: Iterable[str]) -> dict[str, list[sqlite3.Row]]:
    """The open subtasks (not Done, not archived) of each given parent, by parent id, in order of
    their number (CL-111 S3: the watchdog's clock and attendance, the stall lines). One query per
    chunk of 500 ids."""
    wanted = sorted(set(parent_ids))
    out: dict[str, list[sqlite3.Row]] = {}
    for start in range(0, len(wanted), 500):
        for r in reader.query(
            "SELECT id, key, status, assignee_id, parent_id, sub_number FROM tickets"
            " WHERE parent_id IN (SELECT value FROM json_each(?))"
            " AND status != 'done' AND archived_at IS NULL ORDER BY parent_id, sub_number",
            (json.dumps(wanted[start : start + 500]),),
        ):
            out.setdefault(str(r["parent_id"]), []).append(r)
    return out


def compress_keys(keys: Iterable[str]) -> str:
    """Keys joined by commas, a family naming its parent once: `CL-111.1,.2,CL-5` for CL-111.1,
    CL-111.2, CL-5 (S3: one entry per root in the typed stall and Planned lines). A subtask key
    follows a key of the same root (the parent or a sibling) with just `.n`; any other order is
    written in full. Only the validated key shape is shortened: nothing else is touched."""
    out: list[str] = []
    previous_root = None
    for key in keys:
        root, dot, n = key.partition(".")
        if dot and n.isdigit() and root == previous_root:
            out.append(f".{n}")
        else:
            out.append(key)
        previous_root = root
    return ",".join(out)


def open_children_text(reader: Reader, ticket_ids: Iterable[str]) -> dict[str, str]:
    """`.1 .2 .3` per parent that has open subtasks: numbers only (a typed line never names a
    holder, a title or a member: amendment 3a). At most 8 are named, the rest counted (`+3`)."""
    out: dict[str, str] = {}
    for parent_id, rows in open_children(reader, ticket_ids).items():
        shown = " ".join(f".{r['sub_number']}" for r in rows[:8])
        out[parent_id] = shown + (f" +{len(rows) - 8}" if len(rows) > 8 else "")
    return out
