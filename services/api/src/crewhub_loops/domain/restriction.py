"""CL-853 S3 (§2.4): marking a person restricted, and converting them back. One transaction each.

A restricted person (an Intake requester) is a member person whose newest `restriction_events` row
is `set`. The request boundary (`api/security.py`) refuses them every route but the restricted
allowlist from the first request after the marking commits; their open streams are closed in the
marking's `after_commit`.

WHO: a human admin in their own session (the route checks the session; this module the rest, in
the write transaction): never themselves, never an admin or the owner (the owner is an admin; the
database refuses a `set` for anyone but a member, migration 117).

MARKING writes the `set` event and ends every live role row of the person in every project, with a
new revision (`plan_kind = marking`) per project it touches. CONVERSION, the only way out, writes
the `cleared` event, ends every Intake row, and writes the ordinary roles chosen in the preview as
NEW rows (`source = conversion`; an ended row is never revived). While the installation is
UNSEEDED (every installation before the seed) neither writes a role row: the event alone, and the
boundary alone governs; a conversion then takes no roles, and the person reads and writes as an
ordinary person does today.

Both are previewed first. The confirmation carries the preview's hash, recomputed in the write
transaction: a project revision, a role row, the person's state or the list of projects that
changed in between is `stale` (409), so the revision check covers every project touched. Each is
audited, and announced by the admin-only `restriction.updated` event, which the owner hears of as
an owner notice (`domain/notifications.py` `owner_access_notices`).

"Restricted" is read through `project_access.is_restricted`, the one place for that rule. A note:
a principal id that is removed and created again keeps its restriction chain (no foreign key, on
purpose); a re-created person whose newest event is `set` is restricted again, which fails closed.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from crewhub_loops import fault_record
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import Approval
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, delegations, held_roles, project_access, taking_away
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.project_access import is_restricted
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import (
    INSERT,
    OWN_STATE,
    UPDATE,
    Entry,
    approval,
    authorize,
    names,
    row_key,
)
from crewhub_loops.ids import new_id
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)
USERS = approval("settings.users")  # for the write journal

Kind = Literal["marking", "conversion", "compat", "save", "lead_triage", "definition"]
INTAKE_ROLE = "intake"
# The roles a conversion may give a person, written out: a new role is never in here by itself.
CONVERSION_ROLES: tuple[str, ...] = (
    "viewer",
    "contributor",
    "planner",
    "reviewer",
    "project_admin",
)
MARK_AUDIT = "restriction.mark"
CONVERT_AUDIT = "restriction.convert"
OUTSTANDING_CAP = 50  # tickets listed per kind of outstanding work (the count is always exact)


@dataclass(frozen=True)
class Grant:
    """A role a conversion gives in a project (by slug)."""

    project: str
    role: str


def write_event(
    tx: Tx,
    principal_id: str,
    event: Literal["set", "cleared"],
    operation_id: str,
    actor_id: str,
    *,
    must_tell: bool = True,
) -> int:
    """Append the person's next restriction event (the triggers of migrations 116 and 117 refuse a
    seq out of order, an event that changes nothing, and a `set` for anyone but a member) and emit
    `restriction.updated`. Returns the event's seq."""
    row = tx.query_one("SELECT coalesce(max(seq), 0) + 1 AS n FROM restriction_events")
    seq = int(row["n"]) if row is not None else 1
    tx.execute(
        "INSERT INTO restriction_events (seq, principal_id, event, operation_id, recorded_by,"
        " recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
        (seq, principal_id, event, operation_id, actor_id, now_iso()),
    )
    tell = partial(
        tx.emit,
        "restriction.updated",
        actor_id=actor_id,
        payload={"principalId": principal_id, "event": event, "seq": seq},
    )
    what = f"restriction of {principal_id}, {event}"
    taking_away.aside(tx, tell, who=actor_id, what=what, needed=must_tell, history=False)
    return seq


def _target(reader: Reader, principal_id: str, actor_id: str, owner_user_id: str | None) -> Any:
    """The person to mark or convert, after the WHO rules that do not depend on the kind. The actor
    is read again too: a write runs the preview inside its own transaction, so an admin demoted or
    disabled after the request was authenticated is refused there (as `user_access` does)."""
    require_human_admin(reader, actor_id)
    row = reader.query_one(
        "SELECT p.id, p.display_name, u.role, u.disabled FROM users u JOIN principals p"
        " ON p.id = u.principal_id WHERE p.id = ?",
        (principal_id,),
    )
    if row is None:
        raise ApiError("not_found", "No such person", status=404)
    if principal_id == actor_id:
        raise ApiError("forbidden", "An admin never restricts or converts themselves", status=403)
    if row["role"] == "admin" or (owner_user_id and principal_id == owner_user_id):
        raise ApiError("conflict", "An admin or the owner is never restricted", status=409)
    return row


def _live_rows(reader: Reader, principal_id: str) -> dict[str, list[tuple[str, str]]]:
    """project id -> the person's live (role, source) rows there, sorted."""
    out: dict[str, list[tuple[str, str]]] = {}
    for r in reader.query(
        "SELECT project_id, role, source FROM project_roles"
        " WHERE principal_id = ? AND to_rev IS NULL ORDER BY project_id, role, source",
        (principal_id,),
    ):
        out.setdefault(str(r["project_id"]), []).append((str(r["role"]), str(r["source"])))
    return out


def count_role_projects(reader: Reader, principal_id: str) -> int:
    """In how many projects the account holds a live role: for the card of a removal. Never which:
    the terminal login that asked reads that card, and it cannot list projects."""
    return len(_live_rows(reader, principal_id))


def _projects(reader: Reader) -> list[Any]:
    return list(
        reader.query(
            "SELECT p.id, p.slug, p.name, base.plan_kind AS initial_kind,"
            " (SELECT coalesce(max(revision), 0) FROM project_access_revisions"
            " WHERE project_id = p.id) AS revision"
            " FROM projects p LEFT JOIN project_access_revisions base"
            " ON base.project_id = p.id AND base.revision = 1 ORDER BY p.slug"
        )
    )


def _outstanding(reader: Reader, principal_id: str) -> dict[str, Any]:
    """The work that stays on the tickets (§2.5): open tickets assigned to the person, and tickets
    waiting on them. The person can no longer act on either; the marking lists them."""

    def listed(column: str) -> dict[str, Any]:
        rows = list(
            reader.query(
                f"SELECT key, title FROM tickets WHERE {column} = ? AND status != 'done'"  # noqa: S608 (a fixed column)
                " AND archived_at IS NULL ORDER BY key",
                (principal_id,),
            )
        )
        return {
            "count": len(rows),
            "tickets": [{"key": r["key"], "title": r["title"]} for r in rows[:OUTSTANDING_CAP]],
        }

    return {"assigned": listed("assignee_id"), "waitingOn": listed("waiting_on_id")}


def _hash(reader: Reader, body: dict[str, Any], projects: list[Any]) -> str:
    """Bind the account state and all project revisions, including projects omitted from the
    marking summary. The newest restriction event distinguishes a completed restrict/convert
    cycle even when the visible summary is the same again."""
    hashed = {
        **body,
        "restrictionSeq": project_access.restriction_seq(reader, body["principalId"]),
    }
    # Conversion already lists every project and revision. Marking shows only affected rows.
    if body["kind"] == "marking":
        hashed["revisions"] = [(p["id"], p["revision"]) for p in projects]
    return hashlib.sha256(
        json.dumps(hashed, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def preview_marking(
    reader: Reader, principal_id: str, actor_id: str, owner_user_id: str | None
) -> dict[str, Any]:
    """What a marking would do, nothing written: the person, the state, per project the rows that
    end (only where the person has live rows; none while unseeded), the outstanding work, and the
    hash the confirmation carries."""
    person = _target(reader, principal_id, actor_id, owner_user_id)
    if is_restricted(reader, principal_id):
        raise ApiError("conflict", "This person is restricted already", status=409)
    state = project_access.stored_state(reader)
    live = _live_rows(reader, principal_id)
    all_projects = _projects(reader)
    projects = [
        {
            "projectId": p["id"],
            "slug": p["slug"],
            "name": p["name"],
            "revision": int(p["revision"]),
            "ending": [{"role": role, "source": source} for role, source in live[p["id"]]],
        }
        for p in all_projects
        if p["id"] in live
    ]
    body: dict[str, Any] = {
        "kind": "marking",
        "principalId": principal_id,
        "displayName": person["display_name"],
        "disabled": bool(person["disabled"]),
        "state": state,
        "projects": projects,
        "outstanding": _outstanding(reader, principal_id),
    }
    return {**body, "hash": _hash(reader, body, all_projects)}


def preview_conversion(
    reader: Reader,
    principal_id: str,
    actor_id: str,
    owner_user_id: str | None,
    grants: Sequence[Grant],
) -> dict[str, Any]:
    """What a conversion would do, nothing written: per project (EVERY project: an ordinary person
    reads every project, so every one becomes visible) the Intake rows that end, the chosen roles
    written as new rows, and the hash. While unseeded no row is written and no role may be chosen:
    the person reads and writes as an ordinary person does today."""
    person = _target(reader, principal_id, actor_id, owner_user_id)
    if not is_restricted(reader, principal_id):
        raise ApiError("conflict", "This person is not restricted", status=409)
    state = project_access.stored_state(reader)
    projects = _projects(reader)
    # A conversion makes every project visible, even those without a grant. Only the seed
    # or the project's creation can supply its first revision (migration 115). An older version
    # makes a project without one: nobody holds a role there, and the conversion writes none.
    # A project with half a history is refused, as one with a wrong first revision is.
    empty = project_access.without_history(reader)
    if state != "unseeded" and any(
        p["initial_kind"] not in ("seed", "new_project") and p["id"] not in empty for p in projects
    ):
        raise ApiError("conflict", "A project lacks an initial access revision", {"state": state})
    by_slug = {str(p["slug"]): p for p in projects}
    chosen: dict[str, set[str]] = {}
    for grant in grants:
        if grant.project not in by_slug:
            raise ApiError("not_found", f"No project {grant.project}", status=404)
        if grant.role not in CONVERSION_ROLES:
            raise ApiError(
                "validation_error",
                f"A conversion gives an ordinary role: {', '.join(CONVERSION_ROLES)}",
                {"field": "roles", "role": grant.role},
            )
        chosen.setdefault(str(by_slug[grant.project]["id"]), set()).add(grant.role)
    if chosen and not project_access.writes_access_rows(reader):
        raise ApiError(
            "conflict",
            "Project access is not seeded yet: a conversion writes no roles",
            {"state": state},
        )
    for p in projects:
        if p["id"] in chosen and p["id"] in empty:
            raise project_access.no_first_version(str(p["slug"]))
    live = _live_rows(reader, principal_id)
    # A restriction blocks new ordinary roles. A surviving older grant must never silently
    # become effective when the restriction ends, even on a conversion with no chosen roles.
    if any(role != INTAKE_ROLE for rows in live.values() for role, _ in rows):
        raise ApiError("conflict", "A restricted person still has an ordinary role", status=409)
    body: dict[str, Any] = {
        "kind": "conversion",
        "principalId": principal_id,
        "displayName": person["display_name"],
        "disabled": bool(person["disabled"]),
        "state": state,
        "projects": [
            {
                "projectId": p["id"],
                "slug": p["slug"],
                "name": p["name"],
                "revision": int(p["revision"]),
                "ending": [
                    {"role": role, "source": source} for role, source in live.get(p["id"], [])
                ],
                "granting": sorted(chosen.get(p["id"], ())),
                "visible": True,
                "firstVersion": None if state == "unseeded" else p["id"] not in empty,
            }
            for p in projects
        ],
    }
    return {**body, "hash": _hash(reader, body, projects)}


def _revise(
    tx: Tx,
    project_id: str,
    principal_id: str,
    operation_id: str,
    kind: Kind,
    actor_id: str,
    ending: Sequence[tuple[str, str]],
    granting: Sequence[str],
    given_as: str = "conversion",
    note: str = "",
    must_tell: bool = True,
    *,
    action: Approval,
) -> int:
    """One new revision of the project: the rows in `ending` end in it, `granting` are born in it.
    Called only for a project with rows to end or give, which exist only once seeded; the check is
    the second lock (the database refuses a revision before the seed too). `must_tell=False`: a
    fault in the event never stops it (taking a role away); the revision says who and when.
    `action`: what the change is that brings this one, for the write journal. Its caller knows."""
    project_access.require_seeded(tx)
    row = tx.query_one(
        "SELECT max(revision) AS latest FROM project_access_revisions WHERE project_id = ?",
        (project_id,),
    )
    if row is None or row["latest"] is None:
        raise ApiError("conflict", "A project lacks an initial access revision")
    revision = int(row["latest"]) + 1
    named: tuple[Entry, ...] = ()
    if (
        tx.write_journal_on
    ):  # each row by its whole key: the revision, what ends in it, what is born
        named = names(
            tx,
            "roles of a project",
            lambda: (
                Entry("project_access_revisions", INSERT, project_id, str(revision), value=kind),
                *(
                    Entry(
                        "project_roles",
                        UPDATE,
                        project_id,
                        row_key(tx, "project_roles", **dict(r)),
                        frozenset({"to_rev"}),
                    )
                    for r in tx.query(
                        "SELECT principal_id, role, source, from_rev FROM project_roles"
                        " WHERE project_id = ? AND principal_id = ? AND to_rev IS NULL",
                        (project_id, principal_id),
                    )
                    if (r["role"], r["source"]) in ending
                ),
                *(
                    Entry(
                        "project_roles",
                        INSERT,
                        project_id,
                        row_key(
                            tx,
                            "project_roles",
                            principal_id=principal_id,
                            role=role,
                            source=given_as,
                            from_rev=revision,
                        ),
                    )
                    for role in granting
                ),
            ),
            (),
        )
    own = action == OWN_STATE
    with authorize(tx, () if own else action, named, own_state=own):
        tx.execute(
            "INSERT INTO project_access_revisions (project_id, revision, operation_id, plan_kind,"
            " saved_by, saved_at, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (project_id, revision, operation_id, kind, actor_id, now_iso(), note),
        )
        for role, source in ending:
            tx.execute(
                "UPDATE project_roles SET to_rev = ? WHERE project_id = ? AND principal_id = ?"
                " AND role = ? AND source = ? AND to_rev IS NULL",
                (revision, project_id, principal_id, role, source),
            )
        for role in granting:
            tx.execute(
                "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
                " VALUES (?, ?, ?, ?, ?)",
                (project_id, principal_id, role, given_as, revision),
            )

    # Not `delegations.emit`: for a confirmed request that also writes the request's audit row when
    # there is none yet, and the change these roles follow writes its own, with what it changed.
    def announce() -> None:
        grant = delegations.attribution(tx, actor_id)
        tx.emit(
            "project-access.revised",
            actor_id=actor_id,
            project_id=project_id,
            payload={
                "projectId": project_id,
                "revision": revision,
                "planKind": kind,
                "operationId": operation_id,
                **({"onBehalfOf": grant.user_id, "delegationId": grant.id} if grant else {}),
            },
        )

    what = f"revision {revision} of project {project_id}"
    taking_away.aside(tx, announce, who=actor_id, what=what, needed=must_tell, history=False)
    return revision


def end_roles(
    tx: Tx,
    principal_id: str,
    *,
    actor_id: str,
    action: Approval,
    project_id: str | None = None,
    note: str = "",
) -> bool:
    """The one way out when access is taken away: end every live role of the account, whatever
    gave it and without any calculation, in the caller's transaction. One new revision per project
    (archived ones too), or only in `project_id`; `note` is the reason. An ended row is never
    revived.

    A fault here never stops the taking away: that project keeps its rows, whole, and the answer
    is False. The caller then makes sure that the rows give nothing: an account that is gone keeps
    its name taken. Only when SQLite ended the whole transaction is the fault raised, because
    going on would write outside it."""
    operation_id = new_id("op_")
    done = True
    try:
        rows = _live_rows(tx, principal_id)
    except Exception:
        log.exception("The live roles of %s could not be read", principal_id)
        rows, done = {}, False
    for found, ending in rows.items():
        if project_id not in (None, found):
            continue
        try:
            with tx.savepoint():
                _revise(
                    tx,
                    found,
                    principal_id,
                    operation_id,
                    "compat",
                    actor_id,
                    ending,
                    (),
                    note=note,
                    action=action,
                )
        except Exception:
            if not tx.conn.in_transaction:
                raise
            log.exception("The roles of %s in project %s could not be ended", principal_id, found)
            done = False
    # "No fault" is not "ended": look at what is really left, a skipped update included.
    try:
        left = _live_rows(tx, principal_id)
    except Exception:
        log.exception("The live roles of %s could not be read", principal_id)
        left, done = {}, False
    if not tx.conn.in_transaction:
        raise RuntimeError("The transaction has ended")
    if project_id in left if project_id is not None else left:
        log.error("The roles of %s are still there after they were ended", principal_id)
        return False
    return done


def _kept_away(reader: Reader, principal_id: str, project_id: str) -> Callable[[str], bool]:
    """CL-853 F3: which ordinary roles of a PERSON do not come back here by themselves. The last
    decision of somebody about a role counts: given (by hand, or when a restriction was lifted) or
    taken away (by hand, or by a restriction). What only followed from the account is no decision.
    Lifting a restriction decides about every role, chosen or not, in each project that had its
    first version by then, so it goes before every older gift. Nobody can change this history."""
    lifted = reader.query_one(
        "SELECT e.operation_id, e.recorded_at FROM restriction_events e"
        " JOIN project_access_revisions f ON f.project_id = ? AND f.revision = 1"
        " AND f.saved_at <= e.recorded_at"
        " WHERE e.principal_id = ? AND e.event = 'cleared' ORDER BY e.seq DESC LIMIT 1",
        (project_id, principal_id),
    )
    last: dict[str, tuple[int, bool]] = {}
    for row in reader.query(
        "SELECT r.role, r.from_rev, r.to_rev, b.plan_kind AS began, e.plan_kind AS ended,"
        " b.saved_at, b.operation_id FROM project_roles r JOIN project_access_revisions b"
        " ON b.project_id = r.project_id AND b.revision = r.from_rev"
        " LEFT JOIN project_access_revisions e"
        " ON e.project_id = r.project_id AND e.revision = r.to_rev"
        " WHERE r.project_id = ? AND r.principal_id = ?",
        (project_id, principal_id),
    ):
        role, before = str(row["role"]), (0, False)
        if row["began"] in ("save", "conversion") and (
            lifted is None
            or row["operation_id"] == lifted["operation_id"]
            or row["saved_at"] > lifted["recorded_at"]
        ):
            last[role] = max(last.get(role, before), (int(row["from_rev"]), False))
        if row["ended"] in ("save", "marking"):
            last[role] = max(last.get(role, before), (int(row["to_rev"]), True))
    return lambda role: last[role][1] if role in last else lifted is not None


def _follow_standing(
    tx: Tx, principal_id: str, project_id: str, actor_id: str, action: Approval
) -> None:
    """Bring the stored roles of one account in one project in line with what it is there NOW: end
    each row that no longer counts, give what the mapping gives. Nothing to change writes nothing.
    A person does not get back what somebody took away, nor a second row of a role held by hand.
    A project without a first revision has no roles yet, so nothing is written there either."""
    if not project_access.writes_access_rows(tx) or not tx.query_one(
        "SELECT 1 FROM project_access_revisions WHERE project_id = ?", (project_id,)
    ):
        return
    now = held_roles.here(tx, principal_id, project_id)
    if now is None:
        raise ApiError("conflict", "The project roles of this account are unavailable")
    live = _live_rows(tx, principal_id).get(project_id, [])
    ending = [(role, source) for role, source in live if role not in now.carried[source]]
    granting = sorted(now.mapped - {role for role, source in live if source == now.source})
    if granting and now.source == "standard":  # a person
        away = _kept_away(tx, principal_id, project_id)
        held = {role for role, source in live if role in now.carried[source]}
        granting = [role for role in granting if role not in held and not away(role)]
    if ending or granting:
        _revise(
            tx,
            project_id,
            principal_id,
            new_id("op_"),
            "compat",
            actor_id,
            ending,
            granting,
            now.source,
            action=action,
        )


def roles_settled(
    tx: Tx, principal_id: str, project_id: str, *, actor_id: str, action: Approval
) -> None:
    """BEFORE a change that gives access: end what is left of an earlier one that could not be
    ended. Such a row counts for nothing now, but the new standing would carry it again, a role
    given by hand included. A fault is raised, as in `roles_given`. Mostly there is nothing."""
    _follow_standing(tx, principal_id, project_id, actor_id, action)


def roles_given(
    tx: Tx, principal_id: str, project_id: str, *, actor_id: str, action: Approval
) -> None:
    """After a change that GIVES access (a new lead, a new member), in the same transaction. A fault
    is raised, so the change does not go through without its roles."""
    _follow_standing(tx, principal_id, project_id, actor_id, action)


def roles_taken(
    tx: Tx, principal_id: str, project_id: str, *, actor_id: str, action: Approval
) -> bool:
    """After a change that TAKES access (no longer the lead, an ended membership), in the same
    transaction. A fault never stops the change: then every role of the account here ends
    (`end_roles`), and when even that fails `held_roles` counts none of the rows that are left
    without a reason."""
    try:
        with tx.savepoint():
            _follow_standing(tx, principal_id, project_id, actor_id, action)
        return True
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("The roles of %s in project %s: all of them end", principal_id, project_id)
        return end_roles(tx, principal_id, actor_id=actor_id, project_id=project_id, action=action)


def _where(tx: Tx, project_id: str | None) -> list[str]:
    """That project, or every project (archived ones too) for a standing not bound to one."""
    if project_id is not None:
        return [project_id]
    if not project_access.writes_access_rows(tx):
        return []
    return [str(row["id"]) for row in tx.query("SELECT id FROM projects ORDER BY id")]


def standing_settled(tx: Tx, principal_id: str, *, actor_id: str, action: Approval) -> None:
    """`roles_settled` in every project, before a standing that carries roles given by hand."""
    for found in _where(tx, None):
        roles_settled(tx, principal_id, found, actor_id=actor_id, action=action)


def standing_given(
    tx: Tx,
    principal_id: str,
    *,
    actor_id: str,
    action: Approval,
    project_id: str | None = None,
) -> None:
    """`roles_given` after a change of standing: a new account, an operator, a right to
    administer, a new admin. In every project, or in the one project of the right."""
    for found in _where(tx, project_id):
        roles_given(tx, principal_id, found, actor_id=actor_id, action=action)


def standing_taken(
    tx: Tx,
    principal_id: str,
    *,
    actor_id: str,
    action: Approval,
    project_id: str | None = None,
) -> bool:
    """`roles_taken` after a standing was taken away. No fault stops it: when even the projects
    cannot be read, nothing is written and `held_roles` counts by the standing itself."""
    try:
        where = _where(tx, project_id)
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("The projects of %s could not be read", principal_id)
        return False
    # a list first: each project is tried, also after one that failed
    return all(
        [roles_taken(tx, principal_id, found, actor_id=actor_id, action=action) for found in where]
    )


def _confirmed(preview: dict[str, Any], expected_hash: str) -> None:
    if preview["hash"] != expected_hash:
        raise ApiError("stale", "Something changed since the preview: look at it again", status=409)


def mark(
    db: Database,
    bus: Bus | None,
    principal_id: str,
    *,
    actor_id: str,
    owner_user_id: str | None,
    expected_hash: str,
    after_commit: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Mark the person restricted: one transaction (`BEGIN IMMEDIATE`, so a request already past
    the boundary is judged under the state it reads), the preview recomputed and its hash compared.
    `after_commit` closes the person's open streams."""
    operation_id = new_id("op_")
    fault_record.ends_access()
    with write_tx(db, bus, after_commit=after_commit) as tx:
        tx.assert_not_frozen(actor_id)  # not left to the events: those may fail apart
        preview = preview_marking(tx, principal_id, actor_id, owner_user_id)
        _confirmed(preview, expected_hash)
        seq = write_event(tx, principal_id, "set", operation_id, actor_id, must_tell=False)
        revised = {
            p["slug"]: _revise(
                tx,
                p["projectId"],
                principal_id,
                operation_id,
                "marking",
                actor_id,
                [(e["role"], e["source"]) for e in p["ending"]],
                (),
                action=USERS,
                must_tell=False,
            )
            for p in preview["projects"]
        }
        line = partial(
            audit.record,
            tx,
            actor_id=actor_id,
            action=MARK_AUDIT,
            target_id=principal_id,
            outcome="restricted",
            evidence={
                "operation": operation_id,
                "state": preview["state"],
                "revisions": revised,
                "ended": sum(len(p["ending"]) for p in preview["projects"]),
                "assigned": preview["outstanding"]["assigned"]["count"],
                "waitingOn": preview["outstanding"]["waitingOn"]["count"],
            },
        )
        what = f"{MARK_AUDIT} of {principal_id}"
        taking_away.aside(tx, line, who=actor_id, what=what, needed=False)
    return {
        "principalId": principal_id,
        "seq": seq,
        "operationId": operation_id,
        "revisions": revised,
    }


def convert(
    db: Database,
    bus: Bus | None,
    principal_id: str,
    *,
    actor_id: str,
    owner_user_id: str | None,
    grants: Sequence[Grant],
    expected_hash: str,
) -> dict[str, Any]:
    """Convert the person back to an ordinary person: one transaction, the preview recomputed and
    its hash compared. Only the projects with an Intake row to end or a role to give get a new
    revision (none while unseeded)."""
    operation_id = new_id("op_")
    with write_tx(db, bus) as tx:
        preview = preview_conversion(tx, principal_id, actor_id, owner_user_id, grants)
        _confirmed(preview, expected_hash)
        seq = write_event(tx, principal_id, "cleared", operation_id, actor_id)
        revised = {
            p["slug"]: _revise(
                tx,
                p["projectId"],
                principal_id,
                operation_id,
                "conversion",
                actor_id,
                [(e["role"], e["source"]) for e in p["ending"]],
                p["granting"],
                action=USERS,
            )
            for p in preview["projects"]
            if p["ending"] or p["granting"]
        }
        audit.record(
            tx,
            actor_id=actor_id,
            action=CONVERT_AUDIT,
            target_id=principal_id,
            outcome="converted",
            evidence={
                "operation": operation_id,
                "state": preview["state"],
                "revisions": revised,
                "granted": sum(len(p["granting"]) for p in preview["projects"]),
            },
        )
    return {
        "principalId": principal_id,
        "seq": seq,
        "operationId": operation_id,
        "revisions": revised,
    }
