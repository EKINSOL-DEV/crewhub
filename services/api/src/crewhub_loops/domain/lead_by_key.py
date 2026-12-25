"""CL-853: the installation lead makes somebody the lead of a project with its admin key and no
click of the owner (CL-236). Once the roles are on, being a lead gives rights.

So with the roles on this takes the owner's click: for itself, for an agent that it made, gave a
key or asked crewhub to start, and, until the owner has chosen, for every other agent too. An
agent that it started by hand in a terminal crewhub does not see, so this stops a mistake and not
intent. On `log` nothing is refused.

The first key of an agent that leads a project takes that click as well (`first_key`)."""

import logging

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import project_access, role_asks
from crewhub_loops.domain.tx import Tx, dumps

log = logging.getLogger(__name__)


def _names(tx: Tx, agent_id: str) -> set[str]:
    """Every name that this agent has or had: `successor_id` ties them, however often it changed."""
    rows = tx.query(
        "WITH RECURSIVE same(id) AS (SELECT ?"
        " UNION SELECT a.successor_id FROM agents a JOIN same s ON a.principal_id = s.id"
        " WHERE a.successor_id IS NOT NULL"
        " UNION SELECT a.principal_id FROM agents a JOIN same s ON a.successor_id = s.id)"
        " SELECT id FROM same",
        (agent_id,),
    )
    return {str(row["id"]) for row in rows}


def whose(tx: Tx, actor_id: str, agent_id: str) -> role_asks.Bond:
    """What crewhub can see of the bond between the two. A renamed agent is one agent under all
    its names, and so is the installation lead."""
    actor, agent = _names(tx, actor_id), _names(tx, agent_id)
    if actor & agent:
        return "itself"
    own = tx.query_one(
        "WITH actor AS (SELECT value FROM json_each(:actor)),"
        " agent AS (SELECT value FROM json_each(:agent))"
        " SELECT 1 FROM audit_entries WHERE target_id IN agent AND actor_id IN actor"
        " AND action IN ('agents.create', 'keys.register')"
        " UNION ALL SELECT 1 FROM agent_keys WHERE agent_id IN agent AND made_by IN actor"
        " UNION ALL SELECT 1 FROM lead_start_requests"
        " WHERE agent_id IN agent AND requested_by IN actor"
        " UNION ALL SELECT 1 FROM agent_actions WHERE target_agent_id IN agent"
        " AND requested_by IN actor AND kind = 'start' LIMIT 1",
        {"actor": dumps(sorted(actor)), "agent": dumps(sorted(agent))},
    )
    return "another" if own is None else "its own"


def choose(tx: Tx, actor_id: str, agent_id: str, project_id: str) -> None:
    """Before the project gets this lead, in the same write."""
    position = project_access.position_for(tx, actor_id)
    if position == "off":
        return
    found: role_asks.Bond
    try:
        found = whose(tx, actor_id, agent_id)
    except Exception:  # on `log` nothing is refused, unless SQLite ended the transaction
        if position == "on" or not tx.conn.in_transaction:
            raise
        log.exception("The bond with the new lead could not be read")
        found = "unreadable"
    if position == "on":
        raise ApiError(
            "forbidden",
            "Only with the owner's click may you choose the lead of a project."
            " Ask with the owner's message."
            if found == "another"
            else "Only with the owner's click may you make yourself the lead of a project, or an"
            " agent that you made, gave a key or asked to start. Ask with the owner's message.",
            {"reason": "owner_click"},
        )
    role_asks.note_lead(tx, actor_id, project_id, found)


def first_key(tx: Tx, actor_id: str, agent_id: str) -> None:
    """The installation lead gives an agent its first key, in the same write. Whoever holds the key
    of a project's lead works as that lead, so with the roles on this takes the owner's click too.
    The sentence is the whole road: the owner's terminal login (`lead.key` in `owner_requests`)."""
    leads = tx.query_one(
        "SELECT 1 FROM projects WHERE lead_id = ? AND archived_at IS NULL", (agent_id,)
    )
    if leads is None or project_access.position_for(tx, actor_id) != "on":
        return
    raise ApiError(
        "forbidden",
        f"{agent_id} leads a project, so its first key needs the owner's click. The owner opens a"
        ' terminal of their own and runs eval "$(crewhub login)" with a code from Settings >'
        f" Terminals, then crewhub agent start {agent_id} --where space with the program, model,"
        " effort, session, folder and claude account the lead has now. In the web the owner"
        " approves the key, then a card that shows each value that would change, now and new;"
        " declining that card starts nothing.",
        {"reason": "owner_click"},
    )
