"""Initialize dormant project access history atomically.

No route or startup hook calls seed. After a seed, each project creation records its own
initial mapping. Neither operation certifies individual tickets or authorizes a switch.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.permission_roles import ORDINARY_ROLES
from crewhub_loops.auth.write_catalogue import Approval
from crewhub_loops.domain import audit, delegations, project_access, project_access_standing
from crewhub_loops.domain.permission_preview import comparison_version
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import (
    INSERT,
    OWN_STATE,
    Entry,
    approval,
    authorize,
    names,
    row_key,
)
from crewhub_loops.ids import new_id
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.api.state import AppState
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.domain.project_access_preview import Grant

SEED_AUDIT = "project-access.seed"
FIRST_ROLES = approval("project.first_roles")  # the action, for the write journal
_ORDINARY = frozenset(r.id for r in ORDINARY_ROLES)


def _require_intake_off(tx: Tx) -> None:
    """The lead's triage role follows Intake from the first version on. A project with Intake on
    would start without it, so Intake goes off first. An archived project gets the role when it is
    restored."""
    from crewhub_loops.domain import lead_triage  # it leads back here through the projects

    on = [
        str(p["slug"])
        for p in tx.query("SELECT id, slug FROM projects WHERE archived_at IS NULL ORDER BY slug")
        if lead_triage.intake_is_on(tx, str(p["id"]))
    ]
    if on:
        raise ApiError(
            "conflict",
            f"Switch Intake off first in: {', '.join(on)}",
            {"reason": "intake_on", "projects": on},
        )


def _confirmed_mapping(
    tx: Tx, caller: Principal, owner: str, expected_version: str
) -> project_access_standing.Report:
    try:
        snapshot = project_access_standing.owner_snapshot(tx, caller, owner)
        if snapshot.state != "unseeded":
            raise ApiError("conflict", "Project access is already initialized")
        # Without the marker access_state is unseeded even if the switch is already on.
        switch = tx.query_one(
            "SELECT value FROM global_features WHERE key = ?", (project_access.ENFORCED_KEY,)
        )
        if switch is not None and json.loads(str(switch["value"])) is not False:
            raise ApiError("conflict", "Role enforcement must be off before initialization")
        _require_intake_off(tx)
        report = snapshot.report(retain_agent_work=False)
    except ValueError:
        raise ApiError("conflict", "This access comparison is unavailable") from None
    if expected_version != comparison_version(report, None, owner_id=caller.id):
        raise ApiError("stale", "Project access changed. Start the preview again.")
    require_lossless(report)
    return report


def require_lossless(report: project_access_standing.Report) -> None:
    """Nobody loses anything and nobody gets an unexpected role, or nothing is written."""
    same: dict[int, bool] = {}
    changed = disabled = archived = 0
    for project in report.projects:
        for person in project.comparison.principals:
            # Include conditional and author-only losses. Planned actions have no
            # route. A new one has no old rule: the comparison names those apart (`newActions`).
            # The comparison shares immutable tuples for identical standings.
            both = (person.actions, person.transitions)
            for rows in both:
                if id(rows) not in same:
                    same[id(rows)] = all(
                        row.planned or row.new or row.delta == "same" for row in rows
                    )
            if not all(same[id(rows)] for rows in both):
                changed += 1
                disabled += not person.enabled
                archived += project.comparison.archived
            source = "standard" if person.kinds == ("member",) else "legacy"
            for grant in person.proposed:
                if (
                    grant.principal_id != person.principal_id
                    or grant.role not in _ORDINARY
                    or grant.source != source
                ):
                    raise ApiError("conflict", "Unexpected role in the standard mapping")
    if changed:
        # Each number counts accounts per project. The last two are not at work now: they would
        # miss it on the day the account or the project comes back.
        raise ApiError(
            "conflict",
            "The mapping would change existing project access",
            {"changed": changed, "disabled": disabled, "archivedProject": archived},
        )


def _require_insert(complete: bool) -> None:
    if not complete:
        raise ApiError("conflict", "Incomplete project access initialization")


def _first_revision(
    tx: Tx,
    project_id: str,
    *,
    operation: str,
    kind: Literal["seed", "new_project"],
    actor_id: str,
    saved: str,
    grants: Iterable[Grant],
    action: Approval,
    note: str = "",
) -> int:
    given = tuple(grants)
    named: tuple[Entry, ...] = ()
    if tx.write_journal_on:
        named = names(
            tx,
            "first roles",
            lambda: (
                Entry("project_access_revisions", INSERT, project_id, "1", value=kind),
                *(
                    Entry(
                        "project_roles",
                        INSERT,
                        project_id,
                        row_key(
                            tx,
                            "project_roles",
                            principal_id=g.principal_id,
                            role=g.role,
                            source=g.source,
                            from_rev=1,
                        ),
                    )
                    for g in given
                ),
            ),
            (),
        )
    own = action == OWN_STATE
    with authorize(tx, () if own else action, named, own_state=own):
        revision = tx.execute(
            "INSERT INTO project_access_revisions (project_id, revision, operation_id,"
            " plan_kind, saved_by, saved_at, note) VALUES (?, 1, ?, ?, ?, ?, ?)",
            (project_id, operation, kind, actor_id, saved, note),
        )
        _require_insert(revision.rowcount == 1)
        rows = [(project_id, g.principal_id, g.role, g.source) for g in given]
        inserted = tx.executemany(
            "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
            " VALUES (?, ?, ?, ?, 1)",
            rows,
        )
        _require_insert(inserted.rowcount == len(rows))
    seq = delegations.emit(
        tx,
        "project-access.revised",
        actor_id=actor_id,
        project_id=project_id,
        payload={
            "projectId": project_id,
            "revision": 1,
            "planKind": kind,
            "operationId": operation,
        },
    )
    # A silently ignored insert can leave SQLite's last row id unchanged.
    _require_insert(
        tx.query_one(
            "SELECT 1 FROM events WHERE seq = ? AND type = 'project-access.revised'"
            " AND project_id = ? AND json_extract(payload, '$.operationId') = ?",
            (seq, project_id, operation),
        )
        is not None
    )
    return len(rows)


def new_project(tx: Tx, project_id: str, *, actor_id: str, saved: str, action: Approval) -> None:
    """Record the ordinary mapping in the creating transaction, once the installation is seeded.
    Also with the rules on: without a first revision nobody but an admin could work in the project
    until the owner gives it one (`first_version`)."""
    if not project_access.writes_access_rows(tx):
        return
    try:
        grants = project_access_standing.new_project_grants(tx, project_id)
    except ValueError:
        raise ApiError("conflict", "This project access mapping is unavailable") from None
    if any(g.role not in _ORDINARY or g.source not in ("standard", "legacy") for g in grants):
        raise ApiError("conflict", "Unexpected role in the standard mapping")
    _first_revision(
        tx,
        project_id,
        operation=new_id("op_"),
        kind="new_project",
        actor_id=actor_id,
        saved=saved,
        grants=grants,
        action=action,
    )


def seed(app: AppState, caller: Principal, *, expected_version: str) -> str:
    """Write the marker even for an empty installation. Return the shared operation id."""
    committed = False

    def acknowledge() -> None:
        nonlocal committed
        committed = True

    with write_tx(app.db, app.bus, after_commit=acknowledge) as tx:
        report = _confirmed_mapping(tx, caller, app.settings.owner_user_id, expected_version)
        # An empty installation emits no revision event to enforce the identity freeze.
        tx.assert_not_frozen(caller.id)
        operation = new_id("op_")
        saved = now_iso()
        marker = tx.execute(
            "INSERT INTO project_access_seed (id, operation_id, seeded_by, seeded_at)"
            " VALUES (1, ?, ?, ?)",
            (operation, caller.id, saved),
        )
        _require_insert(marker.rowcount == 1)
        granted = 0
        for project in report.projects:
            view = project.comparison
            granted += _first_revision(
                tx,
                view.project_id,
                operation=operation,
                kind="seed",
                actor_id=caller.id,
                saved=saved,
                grants=(grant for person in view.principals for grant in person.proposed),
                action=FIRST_ROLES,
            )
        entry = audit.record(
            tx,
            actor_id=caller.id,
            action=SEED_AUDIT,
            target_id=operation,
            outcome="seeded",
            evidence={"projects": len(report.projects), "granted": granted},
        )
        _require_insert(
            tx.query_one(
                "SELECT 1 FROM audit_entries WHERE id = ? AND action = ? AND target_id = ?",
                (entry, SEED_AUDIT, operation),
            )
            is not None
        )
    # A commit guard may drop the entire transaction without raising to this caller.
    if not committed:
        raise ApiError("conflict", "Project access initialization was not committed")
    return operation
