"""CL-945: a removal of an agent whose roles could not all be ended, done again.

The agent is gone then; its name stays taken, so nobody can act as it and no new account gets what
is left. The same removal ends those roles, and frees the name when nothing else points at it."""

import json
import sqlite3
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.domain import audit, restriction
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx


def _earlier(reader: Reader, name: str) -> tuple[str, dict[str, Any]] | None:
    """Who did the removal that took this agent away and left roles, and what its record says. None
    for an agent that is there, a name that is free, what never was an agent, or a removal that
    left nothing."""
    row = reader.query_one(
        "SELECT actor_id, evidence FROM audit_entries WHERE action = 'agents.remove'"
        " AND target_id = ?1"
        " AND EXISTS (SELECT 1 FROM principals WHERE id = ?1 AND kind = 'agent')"
        " AND NOT EXISTS (SELECT 1 FROM agents WHERE principal_id = ?1)"
        " ORDER BY id DESC LIMIT 1",
        (name,),
    )
    record = {} if row is None else json.loads(row["evidence"])
    return (str(row["actor_id"]), record) if row is not None and "unfinished" in record else None


def unfinished(reader: Reader, name: str) -> bool:
    return _earlier(reader, name) is not None


def _free_name(tx: Tx, name: str, *, keep: bool) -> bool:
    """Can the name go? With `keep` it is only tried. History that points at it keeps it."""
    from crewhub_loops.domain.agents import _delete_principal

    tx.execute("SAVEPOINT free_name")
    try:
        _delete_principal(tx, name)
    except sqlite3.IntegrityError:
        keep = True
        return False
    finally:
        if keep:
            tx.execute("ROLLBACK TO free_name")
        tx.execute("RELEASE free_name")
    return True


def finish(tx: Tx, *, actor: Any, name: str) -> dict[str, Any] | None:
    """What was left of an earlier removal, in the caller's transaction; None when nothing is.

    A person who is an admin may do it, and the agent that did that removal: what kind of agent it
    was cannot be read any more. It only takes away: it ends roles and gives none."""
    if (earlier := _earlier(tx, name)) is None:
        return None
    remover, record = earlier
    if not actor.is_human and actor.id != remover:
        raise ApiError(
            "not_your_team", "only who removed this agent, or an admin, finishes it", status=403
        )
    note = "The agent was removed"
    if not restriction.end_roles(tx, name, actor_id=actor.id, note=note, action=IDENTITY):
        raise ApiError(
            "conflict",
            "the roles of this agent still could not be ended; nothing was changed: try again",
            status=409,
        )
    # As at the removal itself: what was switched on for this name since goes off, before the
    # name can be free. Else it would listen to a new agent with that name.
    from crewhub_loops.domain import automations, scheduled_tasks

    tasks, _ = scheduled_tasks.pause_for_removed_agent(tx, name, actor_id=actor.id)
    rules, _ = automations.pause_for_removed_agent(tx, name, actor_id=actor.id)
    removed = ["roles"] + (["principal"] if _free_name(tx, name, keep=True) else [])
    audit.record(  # before the name goes: the audit knows it only while it is stored (CL-683)
        tx,
        actor_id=actor.id,
        action="agents.remove",
        target_id=name,
        evidence={"removed": removed, "revokedKeys": 0},
        outcome="removed",
    )
    if "principal" in removed:
        _free_name(tx, name, keep=False)
    return {
        "removed": removed,
        "removedBefore": record["removed"],
        "revokedKeys": 0,
        "pausedTasks": tasks,
        "pausedAutomations": rules,
    }
