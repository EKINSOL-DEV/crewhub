"""CL-952: an automation or a scheduled task that is not on and still names a removed agent.

Nothing is stored for it. The audit log says when an agent was removed, and the edit history of the
rule says when a person last chose that name or had the rule on. A removal after that is what the
page shows, until somebody chooses again or switches the rule on."""

import json
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any, Literal

from crewhub_loops.domain.common import Reader

Table = Literal["automation_revisions", "scheduled_task_revisions"]
_HISTORY: Mapping[Table, str] = {
    "automation_revisions": "SELECT ts, before_json, after_json FROM automation_revisions"
    " WHERE automation_id = ? ORDER BY id DESC",
    "scheduled_task_revisions": "SELECT ts, before_json, after_json FROM scheduled_task_revisions"
    " WHERE task_id = ? ORDER BY id DESC",
}


def _chosen_at(history: list[sqlite3.Row], name: str, names: Callable[[Any], set[str]]) -> str:
    """When a person last chose `name` in this rule, or had it on with that name in it."""
    for row in history:
        before = None if row["before_json"] is None else json.loads(row["before_json"])
        after = json.loads(row["after_json"])
        if before is None or after["state"] == "on" or name not in names(before):
            return str(row["ts"])
    return ""


def with_removed(
    reader: Reader, table: Table, rules: list[dict[str, Any]], names: Callable[[Any], set[str]]
) -> list[dict[str, Any]]:
    """`rules` as they are shown, each with `agentRemoved`: the name, and whether there is an agent
    of that name again; None when nothing has to be said."""
    named = {r["id"]: names(r) for r in rules if r["state"] != "on"}
    wanted = json.dumps(sorted(set().union(*named.values())))
    removed = {
        str(r["target_id"]): str(r["ts"])
        for r in reader.query(
            "SELECT target_id, max(ts) AS ts FROM audit_entries WHERE action = 'agents.remove'"
            " AND target_id IN (SELECT value FROM json_each(?)) GROUP BY target_id",
            (wanted,),
        )
    }
    again = {
        str(r["principal_id"])
        for r in reader.query(
            "SELECT principal_id FROM agents WHERE principal_id IN"
            " (SELECT value FROM json_each(?))",
            (wanted,),
        )
    }

    def of(rule: dict[str, Any]) -> dict[str, Any] | None:
        gone = named.get(rule["id"], set()) & removed.keys()
        history = reader.query(_HISTORY[table], (rule["id"],)) if gone else []
        # one that is there again first: that one could be switched on by mistake
        for name in sorted(gone, key=lambda n: (n not in again, n)):
            if removed[name] >= _chosen_at(history, name, names):
                return {"name": name, "again": name in again}
        return None

    return [{**rule, "agentRemoved": of(rule)} for rule in rules]
