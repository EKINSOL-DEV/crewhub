"""Initialize dormant project access history atomically.

Only the owner's click calls seed (`POST /api/access/first-filling`), never a start or a background
task, and it is shut while `filling_open` holds a line. After a seed, each project creation records
its own initial mapping. Neither operation certifies individual tickets or authorizes a switch.

One exception: the very first start of an EMPTY database (`first_start`, called by `seed_all`).
There is nobody yet who can lose or gain anything. For every database that exists already the rule
stays.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Literal, Protocol

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.cli_logins import session_alive
from crewhub_loops.auth.permission_roles import ORDINARY_ROLES
from crewhub_loops.auth.write_catalogue import Approval
from crewhub_loops.domain import (
    audit,
    delegations,
    filling_obstacles,
    project_access,
    project_access_standing,
    settings_store,
)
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
from crewhub_loops.textsafe import BAD_CHARS
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.api.state import AppState
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.domain.project_access_preview import Grant

log = logging.getLogger(__name__)

SEED_AUDIT = "project-access.seed"
FIRST_ROLES = approval("project.first_roles")  # the action, for the write journal
REASON_MAX = 200  # as for one project; with the words before it, it fits in the note
_ORDINARY = frozenset(r.id for r in ORDINARY_ROLES)


def _confirmed_mapping(
    tx: Tx, caller: Principal, owner: str, expected_version: str
) -> project_access_standing.Report:
    try:
        snapshot = project_access_standing.owner_snapshot(tx, caller, owner)
        # The identity freeze is one of them: an empty installation has no event to enforce it.
        filling_obstacles.refuse(filling_obstacles.of_installation(tx, caller.id))
        report = snapshot.report(retain_agent_work=False)
    except project_access_standing.LeadIsNoAgentError as led:
        raise led.refusal() from None
    except (ValueError, sqlite3.Error):
        log.exception("The comparison before the first filling could not be made")
        raise ApiError("conflict", "This access comparison is unavailable") from None
    if expected_version != comparison_version(report, None, owner_id=caller.id):
        raise ApiError("stale", "Project access changed. Start the preview again.")
    require_lossless(report)
    return report


def require_lossless(report: project_access_standing.Report) -> None:
    """Nobody loses anything and nobody gets an unexpected role, or nothing is written."""
    filling_obstacles.refuse(filling_obstacles.of_report(report))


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


def first_start(tx: Tx, saved: str) -> None:
    """The roles of an empty database are on from its first start: the marker, the switch, and a
    line in the audit log for each. In the transaction that makes the first person, agent and
    project, and before them: then each project gets its first roles as it is made. The caller has
    made sure that the database is empty. The write boundary's own setting stays as it is."""
    operation = new_id("op_")
    marker = tx.execute(
        "INSERT INTO project_access_seed (id, operation_id, seeded_by, seeded_at)"
        " VALUES (1, ?, 'system', ?)",
        (operation, saved),
    )
    _require_insert(marker.rowcount == 1)
    audit.record(
        tx,
        actor_id="system",
        action=SEED_AUDIT,
        target_id=operation,
        outcome="seeded",
        evidence={"projects": 0, "granted": 0, "firstStart": True},
    )
    revision = settings_store.cas_write(
        tx,
        "global_features",
        {"key": project_access.ENFORCED_KEY},
        "true",
        expected=0,
        actor_id="system",
        now=saved,
        conflict="The switch of the project roles was there before the first start",
    )
    audit.record(
        tx,
        actor_id="system",
        action=audit.GLOBAL_FEATURE_SET,
        target_id=project_access.ENFORCED_KEY,
        evidence={"revision": revision, "value": True, "firstStart": True},
        transition="off -> on",
        outcome="set",
    )


def _own_reason(reason: str) -> str:
    said = " ".join(reason.split())
    if not said or len(said) > REASON_MAX or BAD_CHARS.search(said):
        raise ApiError(
            "validation_error",
            f"Give a reason, in at most {REASON_MAX} characters",
            {"field": "reason"},
        )
    return said


def _require_session(tx: Tx, session: str, caller: Principal) -> None:
    try:
        alive = session_alive(tx.conn, session, caller.id)
    except sqlite3.Error:
        raise ApiError("conflict", "It cannot be read whether your session is alive") from None
    if alive is None:
        raise ApiError(
            "unauthenticated", "Your session has ended: sign in again", {"reason": "session"}
        )


class Copy(Protocol):
    """`filling_copy.CopyBefore`."""

    def make(self) -> str: ...
    def take_back(self) -> None: ...


def seed(
    app: AppState,
    caller: Principal,
    *,
    session: str,
    reason: str,
    expected_version: str,
    copy: Copy,
) -> str:
    """Write the marker even for an empty installation. Return the shared operation id. `session` is
    the stored hash of the owner's browser session. The history and the audit line keep `reason`.
    `copy` is made when everything is right and before the first row: without it nothing is
    written, and a refusal after it takes it back."""
    committed = False

    def acknowledge() -> None:
        nonlocal committed
        committed = True

    try:
        operation = _seed(app, caller, session, reason, expected_version, copy, acknowledge)
        # A commit guard may drop the entire transaction without raising to this caller.
        if not committed:
            raise ApiError("conflict", "Project access initialization was not committed")
    except ApiError:
        # Once it is saved this is its only copy. After any other fault it is not sure that nothing
        # was saved: the copy stays then too.
        if not committed:
            copy.take_back()
        raise
    return operation


def _seed(
    app: AppState,
    caller: Principal,
    session: str,
    reason: str,
    expected_version: str,
    copy: Copy,
    acknowledge: Callable[[], None],
) -> str:
    said = _own_reason(reason)
    with write_tx(app.db, app.bus, after_commit=acknowledge) as tx:
        _require_session(tx, session, caller)
        report = _confirmed_mapping(tx, caller, app.settings.owner_user_id, expected_version)
        kept = copy.make()
        _require_session(tx, session, caller)  # it can have run out while the copy was made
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
                note=f"First filling, given by the owner: {said}",
            )
        entry = audit.record(
            tx,
            actor_id=caller.id,
            action=SEED_AUDIT,
            target_id=operation,
            outcome="seeded",
            evidence={
                "projects": len(report.projects),
                "granted": granted,
                "reason": said,
                "copy": kept,
            },
        )
        _require_insert(
            tx.query_one(
                "SELECT 1 FROM audit_entries WHERE id = ? AND action = ? AND target_id = ?",
                (entry, SEED_AUDIT, operation),
            )
            is not None
        )
        _require_session(tx, session, caller)  # it can have run out during the comparison
    return operation
