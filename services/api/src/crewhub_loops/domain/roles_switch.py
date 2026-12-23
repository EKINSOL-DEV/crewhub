"""CL-853: the owner turns the project roles off.

Off is the way out when something about the roles is wrong. So it asks one thing, whether this is
the owner, and reads no role, no project, no rule and no list. It also works when nobody can read
where the switch stands. The value and its audit line go together. The event for other open screens
comes after them, in a transaction of its own, and may fail."""

import logging
import sqlite3

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, project_access, settings_store
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)


def _write_off(tx: Tx, actor_id: str) -> int:
    """Whatever stands there, `false` stands there now. Returns the new revision."""
    key = project_access.ENFORCED_KEY
    try:
        row = tx.query_one("SELECT revision FROM global_features WHERE key = ?", (key,))
        return settings_store.cas_write(
            tx,
            "global_features",
            {"key": key},
            "false",
            expected=0 if row is None else int(row["revision"]),
            actor_id=actor_id,
            now=now_iso(),
            conflict="The switch of the project roles was changed by someone else",
        )
    except sqlite3.Error as exc:
        raise ApiError(
            "unavailable",
            "The settings of crewhub cannot be written, so the project roles were not turned off."
            " Ask whoever runs this crewhub.",
        ) from exc


def turn_off(db: Database, bus: Bus | None, *, actor_id: str, owner_user_id: str) -> None:
    with write_tx(db) as tx:
        require_owner(tx, actor_id, owner_user_id)
        # the stored value itself is never quoted
        before = project_access.position_or_none(tx) or "unreadable"
        revision = _write_off(tx, actor_id)
        audit.record(
            tx,
            actor_id=actor_id,
            action=audit.GLOBAL_FEATURE_SET,
            target_id=project_access.ENFORCED_KEY,
            evidence={"revision": revision, "value": False},
            transition=f"{before} -> off",
            outcome="set",
        )
    if before == "off":
        return
    try:
        with write_tx(db, bus) as tx:
            tx.emit(
                "feature.updated",
                actor_id=actor_id,
                payload={"key": project_access.ENFORCED_KEY, "revision": revision},
            )
    except Exception as exc:
        log.warning("The roles are off; other open screens were not told: %s", type(exc).__name__)
