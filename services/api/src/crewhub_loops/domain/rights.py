"""Project administration rights (CL-30): decisions run inside each write transaction.

AG6 will add verified delegations. Until then the crewhub lead cannot use a right or
change rights, regardless of its key or grants.
"""

import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, request_ends
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso


def require_human(
    reader: Reader, actor_id: str, *, admin: bool = False, authorization: Any = None
) -> None:
    from crewhub_loops.domain.agent_access import require_human_admin
    from crewhub_loops.domain.delegations import PreparedWrite

    if isinstance(authorization, PreparedWrite):
        if not isinstance(reader, Tx):
            raise ApiError("delegation_invalid", "A write transaction is required", status=403)
        from crewhub_loops.domain.delegations import authorize_mutation

        authorize_mutation(reader, authorization, actor_id)
        return
    if admin:
        require_human_admin(reader, actor_id)
        return
    row = reader.query_one(
        "SELECT u.disabled FROM users u JOIN principals p ON p.id = u.principal_id"
        " WHERE p.id = ? AND p.kind = 'user'",
        (actor_id,),
    )
    if row is None or row["disabled"]:
        raise ApiError("forbidden", "Human only")


def right_evidence(reader: Reader, actor_id: str, project_id: str | None) -> dict[str, str]:
    if reader.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ? AND is_crewhub_lead = 1", (actor_id,)
    ):
        return {}
    row = reader.query_one(
        "SELECT id FROM agent_rights WHERE agent_id = ? AND \"right\" = 'project_admin'"
        " AND revoked_at IS NULL AND (project_id IS NULL OR project_id = ?)"
        " ORDER BY project_id IS NULL, id LIMIT 1",
        (actor_id, project_id),
    )
    return {} if row is None else {"viaRight": str(row["id"])}


def require_human_or_project_admin(
    reader: Reader,
    actor_id: str,
    project_id: str | None,
    *,
    human_admin: bool = True,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> dict[str, str]:
    # Prepared authorization must never fall back to an ordinary rights-holder path.
    if isinstance(authorization, delegations.PreparedWrite):
        if not isinstance(reader, Tx):
            raise ApiError("delegation_invalid", "A write transaction is required", status=403)
        return delegations.authorize_mutation(reader, authorization, actor_id)
    user = reader.query_one("SELECT 1 FROM users WHERE principal_id = ?", (actor_id,))
    if user is not None:
        require_human(reader, actor_id, admin=human_admin)
        return {}
    # Lazy import: features and projects also use this guard.
    from crewhub_loops.domain.features import owner_ready

    if not owner_ready(
        reader, Settings().owner_user_id if owner_user_id is None else owner_user_id
    ):
        raise ApiError("forbidden", "Project administration rights are unavailable")
    agent = reader.query_one(
        "SELECT a.disabled, a.is_crewhub_lead FROM agents a"
        " JOIN principals p ON p.id = a.principal_id WHERE p.id = ? AND p.kind = 'agent'",
        (actor_id,),
    )
    if agent is None or agent["disabled"]:
        raise ApiError("forbidden", "Project administration right required")
    if agent["is_crewhub_lead"]:
        from crewhub_loops.domain.delegations import authorize_mutation

        if not isinstance(reader, Tx):
            raise ApiError("delegation_invalid", "A write transaction is required", status=403)
        return authorize_mutation(reader, authorization, actor_id)
    evidence = right_evidence(reader, actor_id, project_id)
    if not evidence:
        raise ApiError("forbidden", "Project administration right required")
    return evidence


def _owner(
    reader: Reader,
    actor_id: str,
    owner_user_id: str,
    authorization: Any = None,
    *,
    reduce_only: bool = False,
) -> None:
    """The owner, or an agent through a delegation. `reduce_only` (revoking a right: it only takes
    access away): any enabled human admin, owner or not (CL-70)."""
    from crewhub_loops.domain.agent_access import require_human_admin, require_owner
    from crewhub_loops.domain.features import require_owner_ready

    is_agent = isinstance(authorization, delegations.PreparedWrite) or (
        isinstance(reader, Tx)
        and reader.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (actor_id,))
    )
    if reduce_only and not is_agent:
        require_human_admin(reader, actor_id)
        return
    require_owner_ready(reader, owner_user_id)
    if is_agent:
        if not isinstance(reader, Tx):
            raise ApiError("delegation_invalid", "A write transaction is required", status=403)
        from crewhub_loops.domain.delegations import authorize_mutation

        authorize_mutation(reader, authorization, actor_id)
    else:
        require_owner(reader, actor_id, owner_user_id)


@delegated_write("rights.list", "target")
def list_rights(
    db: Database,
    *,
    actor_id: str,
    owner_user_id: str,
    authorization: Any = None,
    target: str = "agent-rights",
) -> list[sqlite3.Row]:
    with write_tx(db, None) as tx:
        _owner(tx, actor_id, owner_user_id, authorization)
        return tx.query("SELECT * FROM agent_rights ORDER BY granted_at, id")


@delegated_write("rights.grant", "agent_id")
def grant_right(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    owner_user_id: str,
    agent_id: str,
    project_id: str | None,
    right: str = "project_admin",
    authorization: Any = None,
) -> sqlite3.Row:
    from crewhub_loops.domain import audit, restriction

    with write_tx(db, bus) as tx:
        _owner(tx, actor_id, owner_user_id, authorization)
        if actor_id == agent_id:
            raise ApiError("self_change", "Agents never change their own rights", status=403)
        if right != "project_admin":
            raise ApiError("validation_error", "Unknown right", {"field": "right"})
        agent = tx.query_one("SELECT disabled FROM agents WHERE principal_id = ?", (agent_id,))
        if agent is None or agent["disabled"]:
            raise ApiError("validation_error", "An enabled agent is required", {"field": "agentId"})
        if project_id is not None:
            from crewhub_loops.domain.projects import require_active_project

            require_active_project(tx, project_id)
        right_id = new_id(PREFIXES["agent_right"])
        try:
            tx.execute(
                'INSERT INTO agent_rights (id, agent_id, project_id, "right",'
                " granted_by, granted_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (right_id, agent_id, project_id, right, actor_id, now_iso()),
            )
        except sqlite3.IntegrityError:
            raise ApiError("exists", "This agent already holds this right") from None
        restriction.standing_given(
            tx, agent_id, actor_id=actor_id, project_id=project_id, action=IDENTITY
        )
        request_ends.right_changed(tx, agent_id, project_id, given=True)
        evidence = {"rightId": right_id, "right": right, "projectId": project_id}
        audit.record(
            tx,
            actor_id=actor_id,
            action="rights.grant",
            target_id=agent_id,
            evidence=evidence,
            outcome="granted",
        )
        delegations.emit(
            tx,
            "agent-right.granted",
            actor_id=actor_id,
            project_id=project_id,
            payload={"agentId": agent_id, **evidence},
        )
        row = tx.query_one("SELECT * FROM agent_rights WHERE id = ?", (right_id,))
        assert row is not None
        return row


@delegated_write("rights.revoke", "right_id")
def revoke_right(
    db: Database,
    bus: Bus | None,
    right_id: str,
    *,
    actor_id: str,
    owner_user_id: str,
    authorization: Any = None,
) -> sqlite3.Row:
    from crewhub_loops.domain import audit, restriction

    with write_tx(db, bus) as tx:
        _owner(tx, actor_id, owner_user_id, authorization, reduce_only=True)
        row = tx.query_one("SELECT * FROM agent_rights WHERE id = ?", (right_id,))
        if row is None:
            raise ApiError("not_found", "Right not found")
        if actor_id == row["agent_id"]:
            raise ApiError("self_change", "Agents never change their own rights", status=403)
        if row["revoked_at"] is not None:
            return row
        tx.execute(
            "UPDATE agent_rights SET revoked_at = ?, revoked_by = ? WHERE id = ?",
            (now_iso(), actor_id, right_id),
        )
        restriction.standing_taken(
            tx,
            str(row["agent_id"]),
            actor_id=actor_id,
            project_id=row["project_id"],
            action=IDENTITY,
        )
        request_ends.right_changed(tx, str(row["agent_id"]), row["project_id"], given=False)
        evidence = {"rightId": right_id, "right": row["right"], "projectId": row["project_id"]}
        audit.record(
            tx,
            actor_id=actor_id,
            action="rights.revoke",
            target_id=row["agent_id"],
            evidence=evidence,
            outcome="revoked",
        )
        delegations.emit(
            tx,
            "agent-right.revoked",
            actor_id=actor_id,
            project_id=row["project_id"],
            payload={"agentId": row["agent_id"], **evidence},
        )
        updated = tx.query_one("SELECT * FROM agent_rights WHERE id = ?", (right_id,))
        assert updated is not None
        return updated
