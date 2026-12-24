"""CL-468: the installation's assistant, the agent the automation builder's chat talks to.

A setting per installation (`meta` key `assistant`, an agent id), read by the web and changed by
the owner. With no setting it is the lead of the `inbox` project (the same meaning as the
onboarding's lead step), if that is an enabled agent of the role `lead`. A setting that points at an
agent that is gone, switched off or no lead is NOT replaced by the default: there is no assistant
(the chat says so and nothing is sent or accepted). The web takes the partner from here, never from
a constant, and counts a reply only when its author is exactly this id.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import audit
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso

KEY = "assistant"
ASSISTANT_SET = "assistant.set"
_USABLE = (
    "SELECT p.id AS id, p.display_name AS display_name FROM agents a"
    " JOIN principals p ON p.id = a.principal_id"
    " WHERE a.principal_id = ? AND a.role = 'lead' AND a.disabled = 0 AND a.external = 0"
    " AND a.successor_id IS NULL"
)


def _stored(reader: Reader) -> str | None:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (KEY,))
    return None if row is None else str(row["value"])


def _usable(reader: Reader, agent_id: str) -> sqlite3.Row | None:
    return reader.query_one(_USABLE, (agent_id,))


def resolve(reader: Reader) -> dict[str, Any]:
    """`{assistant: {id, displayName, source} | None, stored: bool}`."""
    chosen = _stored(reader)
    if chosen is not None:
        row = _usable(reader, chosen)
        found = (
            None
            if row is None
            else {
                "id": str(row["id"]),
                "display_name": str(row["display_name"]),
                "source": "setting",
            }
        )
        return {"assistant": found, "stored": True}
    inbox = reader.query_one(
        "SELECT lead_id FROM projects WHERE slug = 'inbox' AND archived_at IS NULL"
    )
    row = (
        None
        if inbox is None or inbox["lead_id"] is None
        else _usable(reader, str(inbox["lead_id"]))
    )
    found = (
        None
        if row is None
        else {"id": str(row["id"]), "display_name": str(row["display_name"]), "source": "default"}
    )
    return {"assistant": found, "stored": False}


def set_assistant(
    db: Any, bus: Bus | None, *, actor_id: str, owner_user_id: str, agent_id: str | None
) -> dict[str, Any]:
    """The owner chooses the assistant (an enabled lead agent) or clears the choice."""
    with write_tx(db, bus) as tx:
        require_owner(tx, actor_id, owner_user_id)
        before = _stored(tx)
        if agent_id is not None and _usable(tx, agent_id) is None:
            raise ApiError(
                "validation_error",
                "The assistant must be an enabled lead agent",
                {"field": "agentId"},
            )
        if agent_id is None:
            tx.execute("DELETE FROM meta WHERE key = ?", (KEY,))
        else:
            tx.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                " updated_at = excluded.updated_at",
                (KEY, agent_id, now_iso()),
            )
        audit.record(
            tx,
            actor_id=actor_id,
            action=ASSISTANT_SET,
            target_id=KEY,
            evidence={"before": before, "after": agent_id},
            outcome="set",
        )
        return resolve(tx)


def is_chosen(reader: Reader, name: str) -> bool:
    """Whether the stored choice holds this name: what `forget_removed_agent` clears."""
    return _stored(reader) == name


def forget_removed_agent(tx: Tx, name: str, *, actor_id: str) -> dict[str, str | None]:
    """The removal of an agent clears the choice of the assistant when it holds this name (CL-952),
    in the transaction of the removal. Then `{"assistantNow": ...}` says who is the assistant now,
    None for nobody. Empty when the agent was not the assistant."""
    if not is_chosen(tx, name):
        return {}
    tx.execute("DELETE FROM meta WHERE key = ?", (KEY,))
    audit.record(
        tx,
        actor_id=actor_id,
        action=ASSISTANT_SET,
        target_id=KEY,
        evidence={"before": name, "after": None},
        outcome="set",
    )
    now = resolve(tx)["assistant"]
    return {"assistantNow": None if now is None else now["display_name"]}
