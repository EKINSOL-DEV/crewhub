"""CL-853: the lead's triage role follows the facts. Nobody gives it by hand.

The lead of NOW holds it, in a project where Intake is on, while the agent is switched on and the
project is not archived. `follow` runs in the transaction of each change of those facts: Intake
switched on or off, another lead, the agent switched on or off, the project archived or restored.
`project_access_triage.plan_lead_triage` says what must change; here it is written.

A fault here never stops the change it follows: it is logged with its trace, and nothing of the
role is half written. A role that could not be ended gives nothing by itself, because
`held_roles` counts it only for an enabled lead of the project. Only when SQLite ended the whole
transaction is the fault raised, because going on would write outside it.
"""

from __future__ import annotations

import logging
from typing import Literal

from crewhub_loops.auth.write_catalogue import Approval
from crewhub_loops.domain import held_roles, plugins, project_access, restriction
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.project_access_preview import Project
from crewhub_loops.domain.project_access_triage import LeadTriagePlan, plan_lead_triage
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import new_id
from crewhub_loops.plugins import intake_guard

log = logging.getLogger(__name__)

Trigger = Literal["intake", "lead", "agent", "archive", "first_version"]


def intake_is_on(reader: Reader, project_id: str) -> bool:
    """The stored switch, and only one that our own Intake set: a namesake never counts."""
    return (
        plugins.state_of(reader, project_id, intake_guard.ID)[0]
        and not intake_guard.removed(reader)
        and intake_guard.verified_switch(reader, project_id, enabled=True)
    )


def _plan(reader: Reader, project_id: str) -> LeadTriagePlan | None:
    """What must change; None for a project that has no first version of its roles yet."""
    state = project_access.access_state(reader)
    row = reader.query_one(
        "SELECT lead_id, archived_at IS NOT NULL AS archived,"
        " (SELECT max(revision) FROM project_access_revisions WHERE project_id = p.id) AS latest"
        " FROM projects p WHERE id = ?",
        (project_id,),
    )
    if state == "unseeded" or row is None or row["latest"] is None:
        return None
    lead, archived = str(row["lead_id"]), bool(row["archived"])
    found = held_roles._standing(reader, lead, project_id)
    project = Project(
        project_id,
        archived,
        # the lead of an archived project can be gone
        None if found is None and archived else lead,
        () if found is None else (found[0],),
        tuple(project_access.live_roles(reader, project_id)),
    )
    return plan_lead_triage(
        state,
        project,
        revision=int(row["latest"]),
        intake_effective=intake_is_on(reader, project_id),
    )


def _write(
    tx: Tx,
    project_id: str,
    row: project_access.RoleRow,
    change: Literal["granted", "ended"],
    *,
    actor_id: str,
    trigger: Trigger,
    action: Approval,
) -> None:
    ended = change == "ended"
    restriction._revise(
        tx,
        project_id,
        row.principal_id,
        new_id("op_"),
        "lead_triage",
        actor_id,
        [(row.role, row.source)] if ended else (),
        () if ended else (row.role,),
        given_as=row.source,
        note=f"The lead's triage role {change} for {row.principal_id}",
        action=action,
    )
    tx.emit(
        "project-access.lead_triage",
        actor_id=actor_id,
        project_id=project_id,
        payload={
            "projectId": project_id,
            "agentId": row.principal_id,
            "change": change,
            "trigger": trigger,
        },
    )


def missing(reader: Reader, project_id: str) -> str | None:
    """For the overview: a sentence when the lead of now should have the role and does not, because
    it could not be given. None when nothing is wrong. It reads, and allows nothing."""
    try:
        plan = _plan(reader, project_id)
    except Exception:
        log.exception("The lead's triage role in project %s could not be worked out", project_id)
        return "It could not be worked out whether the lead has the triage role it needs for Intake"
    if plan is None or not plan.granting:
        return None
    return (
        "Intake is on, but the lead of this project does not have the triage role, so it can do"
        " nothing with a request. Switch Intake off and on again to give it"
    )


def follow(tx: Tx, project_id: str, *, actor_id: str, trigger: Trigger, action: Approval) -> bool:
    """Bring the role in line with the facts of now. True when it is; False after a logged fault.
    Endings first, each on its own: a role that cannot be given never keeps an old one alive.
    `action`: that of the change it follows."""
    try:
        with tx.savepoint():
            plan = _plan(tx, project_id)
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("The lead's triage role in project %s could not be worked out", project_id)
        return False
    if plan is None:
        return True
    done = True
    for row, change in (
        *((row, "ended") for row in plan.ending),
        *((row, "granted") for row in plan.granting),
    ):
        try:
            with tx.savepoint():
                _write(
                    tx,
                    project_id,
                    row,
                    change,  # type: ignore[arg-type]
                    actor_id=actor_id,
                    trigger=trigger,
                    action=action,
                )
        except Exception:
            if not tx.conn.in_transaction:
                raise
            log.exception(
                "The lead's triage role of %s in project %s could not be %s",
                row.principal_id,
                project_id,
                change,
            )
            done = False
    return done


def follow_agent(tx: Tx, agent: str, *, actor_id: str, action: Approval) -> None:
    """After an agent is switched on or off: every project it leads."""
    for row in tx.query("SELECT id FROM projects WHERE lead_id = ? ORDER BY id", (agent,)):
        follow(tx, str(row["id"]), actor_id=actor_id, trigger="agent", action=action)
