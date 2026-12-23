"""CL-303: the owner names the first lead in the web. A FRESH database started without
`CHL_LEAD_NAME` (`seed_all`: `defer_lead`) holds no rows that depend on the lead's name until this
runs: `POST /api/setup/lead {name, session}` finishes the seed in ONE transaction, exactly as
`with_chosen_lead` would have at the first start: the lead (flagged crewhub lead, coordinator and
operator as the config says), the projects it leads (the Inbox), and the placeholder session of the
other seeded agents moved to the chosen one. It creates NO key and NO scope.

Who: the owner (a human admin who is the owner id; the route also requires a signed-in session
and an Origin). When: only while the database waits (`meta.lead_pending`) and no crewhub lead
exists. Once: the marker is removed in the same `BEGIN IMMEDIATE` transaction, so a second or a
concurrent call finds nothing to do (409)."""

import re
from pathlib import Path
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, delegations
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row
from crewhub_loops.ids import OWNER_UNSET
from crewhub_loops.seed import config_loader as seed
from crewhub_loops.settings import LEAD_NAME_PATTERN, LEAD_SESSION_PATTERN
from crewhub_loops.timeutil import now_iso


def lead_pending(reader: Reader) -> bool:
    """A fresh database that waits for its lead to be named."""
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (seed.LEAD_PENDING_KEY,))
    return row is not None and str(row["value"]) == "1"


def _follow_lead(tx: Tx, agent: str, placeholder: str, session: str) -> int:
    with authorize(tx, IDENTITY, one_row("agents", UPDATE, agent, "herdr_session")):
        done = tx.execute(
            "UPDATE agents SET herdr_session = ? WHERE herdr_session = ? AND principal_id = ?",
            (session, placeholder, agent),
        )
    return done.rowcount


def choose_lead(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    owner_user_id: str,
    name: str,
    session: str,
    config_dir: Path,
) -> dict[str, Any]:
    if re.fullmatch(LEAD_NAME_PATTERN, name) is None:
        raise ApiError(
            "validation_error",
            "A name is 2 to 32 of a-z, 0-9 and '-', not starting with '-'",
            {"field": "name"},
        )
    if re.fullmatch(LEAD_SESSION_PATTERN, session) is None:
        raise ApiError(
            "validation_error",
            "A herdr session name is letters, digits and . _ - (at most 64, starting with a letter"
            " or digit)",
            {"field": "session"},
        )
    if name in seed._LEAD_NAME_TAKEN or name == owner_user_id:  # noqa: SLF001
        raise ApiError(
            "validation_error",
            "That name belongs to the system or to the owner: choose another",
            {"field": "name"},
        )
    with write_tx(db, bus) as tx:
        require_owner(tx, actor_id, owner_user_id)
        pending = lead_pending(tx)
        lead = tx.query_one("SELECT 1 FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0")
        if not pending or lead is not None:
            raise ApiError("conflict", "The assistant is already named", status=409)
        if tx.query_one("SELECT 1 FROM principals WHERE id = ?", (name,)):
            raise ApiError(
                "conflict",
                "A person or an agent with that name exists: choose another",
                {"field": "name"},
                status=409,
            )
        try:
            config = seed.load_config(config_dir)
            old = next(a for a in config.agents if a.crewhub_lead)
            chosen = seed.with_chosen_lead(config, name, session, fresh=True)
        except (seed.ConfigError, StopIteration):
            raise ApiError(
                "conflict", "This installation has no assistant to name", status=409
            ) from None
        if (
            name == OWNER_UNSET
        ):  # CL-752: LAST, behind every refusal of this road (the name's sentence)
            raise ApiError(
                "validation_error",
                "That name belongs to the system or to the owner: choose another",
                {"field": "name"},
            )
        now = now_iso()
        for agent in chosen.agents:
            if agent.crewhub_lead:
                seed.insert_agent(tx, agent, now, action=IDENTITY)
        for project in chosen.projects:
            if project.lead == name:
                seed.insert_project(tx, project, now, actor_id=actor_id, action=IDENTITY)
        # the other seeded agents sat in the placeholder session: they follow the lead
        others = {a.name for a in config.agents if not a.crewhub_lead}
        moved = sum(_follow_lead(tx, name, old.session, session) for name in sorted(others))
        tx.execute("DELETE FROM meta WHERE key = ?", (seed.LEAD_PENDING_KEY,))
        from crewhub_loops.domain.agent_validation import (  # noqa: PLC0415 - import cycle
            validate_new_name,
        )

        validate_new_name(name)  # CL-681: where the audit below refuses it today
        audit.record(
            tx,
            actor_id=actor_id,
            action="lead.choose",
            target_id=name,
            evidence={"session": session},
            outcome="chosen",
        )
        delegations.emit(tx, "agent.created", actor_id=actor_id, payload={"agentId": name})
    return {"name": name, "session": session, "agentsMoved": moved}
