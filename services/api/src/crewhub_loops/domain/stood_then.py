"""CL-853: could this account work in this project at an EARLIER moment, by a standing of its own?

Asked about whoever gave an agent a tie (`ties`): only somebody who could work there when they wrote
a name, assigned a ticket or set a wait, and who still can, may let an agent in. A tie is no
standing, so a tie never gives a tie; and becoming a member later makes no old name count.

crewhub keeps no picture of that moment, but it does keep every change with its time. So for each
fact: the first change AFTER the moment says what it was before; without one it is what it is now.
What cannot be read is a no.

So `membership.remove` is more than history: without that line an agent that was taken out would be
let in again by an old name or assignment (`removed_since`). It is saved with the removal or neither
is, and never through `taking_away.aside`."""

from __future__ import annotations

from crewhub_loops.domain.common import Reader
from crewhub_loops.timeutil import now_iso

# The roles with which a person writes comments and works on tickets. A viewer and a requester do
# not, nor does somebody who holds only a role that comes on top of these.
_WORKS = ("contributor", "planner")
# `+project_id` below: a project has far more events than there are changes of a project, so SQLite
# has to look by type. By project it walks through all of them (80 ms at 500,000 events).
# `ORDER BY +id`, for the audit: without the plus SQLite may take the index that has the lines in
# that order, and read every line of the account. Now it reads those of one kind after the moment.
_ADDED, _REMOVED = "membership.add", "membership.remove"  # `audit` cannot be imported here


def standing(reader: Reader, giver_id: str, project_id: str, at: str) -> str:
    """Of whoever gave a tie at that moment: `another` counts; an `outsider` could not work here
    then, or nobody can tell; whoever `left` could then and cannot now."""
    if not could_work(reader, giver_id, project_id, at):
        return "outsider"
    now = _enabled(reader, giver_id) and could_work(reader, giver_id, project_id, now_iso())
    return "another" if now else "left"


def removed_since(reader: Reader, agent_id: str, project_id: str, at: str) -> bool:
    """Was this agent taken out of the project after that moment? Then what was given to it before
    is over; what it is asked afterwards counts. A lead that is replaced is out too, unless it was a
    member or an operator besides: no line of a removal is written for it. Who never was in the
    project has neither, and losing the operator's flag takes an agent out of no project."""
    removed = reader.query_one(
        "SELECT 1 FROM audit_entries WHERE target_id = ? AND ts >= ? AND action = ?"
        " AND json_extract(evidence, '$.projectId') = ? LIMIT 1",
        (agent_id, at, _REMOVED, project_id),
    )
    if removed is not None:
        return True
    replaced = reader.query(
        "SELECT ts FROM events WHERE type = 'project.updated' AND +project_id = ? AND ts >= ?"
        " AND json_extract(payload, '$.old.leadId') = ?"
        " AND json_extract(payload, '$.new.leadId') IS NOT NULL",
        (project_id, at, agent_id),
    )
    return any(
        not _member(reader, agent_id, project_id, str(change["ts"]))
        and not _operator(reader, agent_id, str(change["ts"]))
        for change in replaced
    )


def _enabled(reader: Reader, account_id: str) -> bool:
    row = reader.query_one(
        "SELECT 1 FROM users WHERE principal_id = ? AND disabled = 0 UNION ALL"
        " SELECT 1 FROM agents WHERE principal_id = ? AND disabled = 0 AND successor_id IS NULL",
        (account_id, account_id),
    )
    return row is not None


def after_change(
    reader: Reader, person_id: str, project_id: str, role: str, *, held: bool
) -> str | None:
    """What it does to the agents that this person asked something, when the person holds this role
    from now on, or no longer: they are `shut_out`, or `let_in` again; None: nothing changes for
    them. The rule of `standing` itself, wherever the switch of the roles stands."""
    if role not in _WORKS or not _enabled(reader, person_id):
        return None
    now = now_iso()
    before = could_work(reader, person_id, project_id, now)
    after = could_work(reader, person_id, project_id, now, change=(role, held))
    return None if before == after else "let_in" if after else "shut_out"


def could_work(
    reader: Reader,
    account_id: str,
    project_id: str,
    at: str,
    *,
    change: tuple[str, bool] | None = None,
) -> bool:
    """`change`: as if a person held this role then, or did not."""
    row = reader.query_one(
        "SELECT kind, created_at, (SELECT ts FROM audit_entries ORDER BY id LIMIT 1) AS kept_since"
        " FROM principals WHERE id = ?",
        (account_id,),
    )
    if row is None or str(row["created_at"]) > at:
        return False
    if row["kept_since"] is None or str(row["kept_since"]) > at:
        return False  # from before crewhub kept the changes: nobody can tell
    if row["kind"] == "user":
        return _person(reader, account_id, project_id, at, change)
    return row["kind"] == "agent" and (
        _member(reader, account_id, project_id, at)
        or _lead(reader, account_id, project_id, at)
        or _operator(reader, account_id, at)
    )


def _person(
    reader: Reader,
    account_id: str,
    project_id: str,
    at: str,
    change: tuple[str, bool] | None = None,
) -> bool:
    """An admin, or a person with a working role here then; before the roles were first given, every
    person. Never somebody who was restricted (a requester)."""
    limited = reader.query_one(
        "SELECT event FROM restriction_events WHERE principal_id = ? AND recorded_at <= ?"
        " ORDER BY seq DESC LIMIT 1",
        (account_id, at),
    )
    if limited is not None and limited["event"] == "set":
        return False
    role = reader.query_one(
        "SELECT coalesce((SELECT json_extract(evidence, '$.before.role') FROM audit_entries"
        "  WHERE target_id = ? AND action = 'users.update' AND ts > ? ORDER BY +id LIMIT 1),"
        " (SELECT role FROM users WHERE principal_id = ?)) AS then_",
        (account_id, at, account_id),
    )
    if role is not None and role["then_"] == "admin":
        return True
    seed = reader.query_one("SELECT seeded_at FROM project_access_seed")
    if seed is None or str(seed["seeded_at"]) > at:
        return role is not None and role["then_"] == "member"
    held = {
        str(row["role"])
        for row in reader.query(
            "SELECT r.role FROM project_roles r JOIN project_access_revisions a"
            " ON a.project_id = r.project_id AND a.revision = r.from_rev"
            " LEFT JOIN project_access_revisions z"
            " ON z.project_id = r.project_id AND z.revision = r.to_rev"
            " WHERE r.project_id = ? AND r.principal_id = ? AND a.saved_at <= ?"
            " AND (r.to_rev IS NULL OR z.saved_at > ?) AND r.role IN (?, ?)",
            (project_id, account_id, at, at, *_WORKS),
        )
    }
    if change is not None:
        held = held | {change[0]} if change[1] else held - {change[0]}
    return bool(held)


def _member(reader: Reader, account_id: str, project_id: str, at: str) -> bool:
    # The plus in `+id` stays: without it this reads every line of the account (see the top).
    change = reader.query_one(
        "SELECT action FROM audit_entries WHERE target_id = ? AND ts > ? AND action IN (?, ?)"
        " AND json_extract(evidence, '$.projectId') = ? ORDER BY +id LIMIT 1",
        (account_id, at, _ADDED, _REMOVED, project_id),
    )
    if change is not None:
        return bool(change["action"] == _REMOVED)
    return (
        reader.query_one(
            "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ? AND added_at <= ?",
            (account_id, project_id, at),
        )
        is not None
    )


def _lead(reader: Reader, account_id: str, project_id: str, at: str) -> bool:
    """The leads one after the other, as the events tell them. When the last of them is not the
    lead that stands there now, a change is missing and nobody can tell."""
    project = reader.query_one(
        "SELECT lead_id, created_at FROM projects WHERE id = ?", (project_id,)
    )
    if project is None or str(project["created_at"]) > at:
        return False
    changes = reader.query(
        "SELECT ts, json_extract(payload, '$.old.leadId') AS old,"
        " json_extract(payload, '$.new.leadId') AS new FROM events"
        " WHERE type = 'project.updated' AND +project_id = ?"
        " AND json_extract(payload, '$.new.leadId') IS NOT NULL ORDER BY seq",
        (project_id,),
    )
    if changes and changes[-1]["new"] != project["lead_id"]:
        return False
    later = [c["old"] for c in changes if str(c["ts"]) > at]
    return bool((later[0] if later else project["lead_id"]) == account_id)


def _operator(reader: Reader, account_id: str, at: str) -> bool:
    change = reader.query_one(
        "SELECT outcome FROM audit_entries WHERE target_id = ? AND ts > ?"
        " AND action = 'agents.operator' ORDER BY +id LIMIT 1",
        (account_id, at),
    )
    if change is not None:
        return bool(change["outcome"] == "revoked")
    row = reader.query_one("SELECT is_operator FROM agents WHERE principal_id = ?", (account_id,))
    return row is not None and bool(row["is_operator"])
